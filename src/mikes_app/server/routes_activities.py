"""Activity library: list, upload, annotate, one activity's records; the profile's Garmin key."""

import importlib.util
from datetime import datetime
from typing import Literal

import numpy as np
from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from pydantic import BaseModel

from mikes_app.server import fmt
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.server.routes_places import start_lookup
from mikes_app.server.routes_surfaces import start_labels
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store import places as P
from mikes_app.store import surface_labels as L
from mikes_app.store.profiles import get_profile

router = APIRouter()


class ActivityPatch(BaseModel):
    exclude: bool | None = None
    reason: str | None = None
    surface: str | None = "unset"  # "road" | "trail" | null (from the FIT file); absent leaves it
    bad: list[dict] | None = None  # [{"from", "to" (s from the first record), "reason"}]: replaces the list


class GarminKey(BaseModel):
    key: str


class LocalKey(BaseModel):
    source: Literal["environment", "file"]


def _units(request: Request, pid: str) -> str:
    return get_profile(request.app.state.root, pid)["units"]


def date_str(iso: str | None) -> str:
    """Local date and time, ``2026-12-03 07:06``."""
    return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d %H:%M") if iso else fmt.MISSING


def type_str(row: dict) -> str:
    if row.get("sport") == "run":
        return f"Run ({row['surface']})" if row.get("surface") else "Run"
    if row.get("sport") == "ride":
        return "Ride (virtual)" if row.get("sub_sport") == "virtual_activity" else "Ride"
    return (row.get("fit_sport") or "unknown").replace("_", " ").capitalize()


def hr_str(v) -> str:
    return fmt.MISSING if v is None or not np.isfinite(v) else f"{v:.0f} bpm"


def bad_out(bad: list[dict]) -> list[dict]:
    """Flagged stretches, and detected ones (``auto``), with their times in minutes (the session plots' x) and as
    text, in order."""
    return [
        {**r, "auto": bool(r.get("auto")), "from_min": r["from"] / 60, "to_min": r["to"] / 60,
         "range_str": f"{fmt.duration(r['from'])}–{fmt.duration(r['to'])}",
         "length_str": fmt.duration(r["to"] - r["from"])}
        for r in sorted(bad or [], key=lambda r: (r["from"], r["to"]))
    ]  # fmt: skip


def stretch_reason(r: dict) -> str:
    return f"automatic: {r['reason']}" if r.get("auto") else r["reason"]


def bad_str(bad: list[dict]) -> str:
    """``2 stretches flagged as bad data: 12:30–14:05 (strap), 40:00–41:10``, or empty."""
    if not bad:
        return ""
    items = ", ".join(r["range_str"] + (f" ({stretch_reason(r)})" if r["reason"] else "") for r in bad_out(bad))
    return f"{len(bad)} {'stretch' if len(bad) == 1 else 'stretches'} flagged as bad data: {items}"


def hr_source_tip(row: dict) -> str:
    """The heart-rate source's tooltip: ``chest strap on 96 % of heart-rate records``."""
    frac = row.get("strap_frac")
    if row.get("sport") != "run":
        return "Heart-rate source: not used for rides."
    if frac is None:
        return "Heart-rate source not recorded in the file."
    return f"Chest strap on {100 * frac:.0f} % of heart-rate records."


PLACE_TIP = {
    "none": "No place: the file has no GPS position at the start (indoor and virtual activities never do).",
    "pending": "Place not looked up yet: Garmin > Look up places…",
    "empty": "OpenStreetMap has no named place near the start.",
    "failed": "The place lookup failed; the next lookup tries again.",
}


def place_tip(row: dict) -> str:
    """The full name of the place where the activity starts, or why there is none."""
    return row.get("place_name") or PLACE_TIP.get(row.get("place_state"), "")


def activity_out(row: dict, units: str) -> dict:
    """Activity: the stored row plus display strings."""
    return {
        **row,
        "hr_source_str": row.get("hr_source") or fmt.MISSING,
        "hr_source_tip": hr_source_tip(row),
        "place_str": row.get("place") or "",
        "place_tip": place_tip(row),
        "bad_str": bad_str(row.get("bad")),
        "date_str": date_str(row.get("start")),
        "type_str": type_str(row),
        "duration_str": fmt.duration(row.get("timer_s")),
        "distance_str": fmt.distance(row.get("distance_m"), units),
        "avg_hr_str": hr_str(row.get("avg_hr")),
        "avg_hr_num_str": hr_str(row.get("avg_hr")).removesuffix(" bpm"),
        "flags_str": ", ".join(row.get("flags", [])),
    }


@router.get("/api/p/{pid}/activities")
def list_activities(pid: str, request: Request, sport: str | None = None):
    units = _units(request, pid)
    rows = A.list_activities(request.app.state.root, pid, sport=sport)
    return NumpyJSONResponse({"activities": [activity_out(r, units) for r in rows]})


def forecast_out(rec: dict) -> dict:
    return {
        **rec,
        "date_str": date_str(rec["date"]),
        "rms_forecast_str": f"{rec['rms_forecast']:.2f} bpm",
        "mean_forecast_str": f"{rec['mean_forecast']:+.2f} bpm",
        "rms_fitted_str": f"{rec['rms_fitted_baseline']:.2f} bpm",
        "z_str": "" if rec.get("z") is None else f"{rec['z']:+.2f}",
        "baseline_str": f"{rec['baseline']:.1f} bpm",
        "baseline_forecast_str": (f"{rec['baseline_forecast']:.1f} ± {rec['baseline_sd']:.1f} bpm"
                                  if rec.get("baseline_sd") is not None and np.isfinite(rec["baseline_sd"])
                                  else f"{rec['baseline_forecast']:.1f} bpm")
        + (f" ({rec['surface']} trend)" if rec.get("surface") else ""),
    }  # fmt: skip


@router.post("/api/p/{pid}/activities")
def upload(pid: str, request: Request, files: list[UploadFile] = File(...)):
    """FIT files (or zips of them). New sessions of a sport with a current fit get their forecast error
    recorded; ``refit`` offers the fit request that would absorb them, and ``grow`` names the fit it adds them to
    when that fit was made from ticked sessions (``F.on_arrival``). Their places are looked up when the user
    has agreed to that (``places_job``); ``ask_places`` says whether to ask, when the profile was never asked. New
    trail runs are labelled road or trail (``surfaces_job``), with map tiles downloaded when the user has agreed to
    that; ``ask_surfaces`` says whether to ask."""
    root, units = request.app.state.root, _units(request, pid)
    runner = request.app.state.runner
    out = A.add_files(root, pid, [(f.filename or "upload.fit", f.file.read()) for f in files])
    arr = F.on_arrival(root, pid, [r["id"] for r in out["added"]]) if out["added"] else F.NO_ARRIVAL
    places_job = start_lookup(root, runner, pid, auto=True) if out["added"] else None
    trail = [r for r in out["added"] if L.wanted(r)]
    surfaces_job = start_labels(root, runner, pid, fetch=True) if trail else None
    return NumpyJSONResponse({
        "added": [activity_out(r, units) for r in out["added"]],
        "skipped": out["skipped"],
        "forecasts": [forecast_out(r) for r in arr["forecasts"]],
        "refit": arr["refit"],
        "grow": arr["grow"],
        "places_job": places_job,
        "ask_places": P.should_ask(root, pid, out["added"]),
        "surfaces_job": surfaces_job,
        "ask_surfaces": L.should_ask(root, pid, out["added"]),
    })  # fmt: skip


@router.patch("/api/p/{pid}/activities/{aid}")
def annotate(pid: str, aid: str, body: ActivityPatch, request: Request):
    kw = {}
    if body.exclude is not None:
        kw["exclude"] = body.exclude
    if body.reason is not None:
        kw["reason"] = body.reason
    if body.surface != "unset":
        kw["surface"] = body.surface
    if body.bad is not None:
        kw["bad"] = body.bad
    root = request.app.state.root
    row = A.annotate(root, pid, aid, **kw)
    if "surface" in kw and L.wanted(row):  # a run now on trail gets its labels
        start_labels(root, request.app.state.runner, pid, fetch=True)
    return NumpyJSONResponse(activity_out(row, _units(request, pid)))


def speed_disp(v, units):
    return (np.asarray(v) * (3600 / fmt.M_PER_MI if units == "imperial" else 3.6)), (
        "mph" if units == "imperial" else "km/h"
    )


@router.get("/api/p/{pid}/activities/{aid}/series")
def series(pid: str, aid: str, request: Request):
    """The cleaned session's records: minutes, HR, and the model inputs in display units."""
    root, units = request.app.state.root, _units(request, pid)
    s = A.load_session(root, pid, A.check_aid(aid))
    out = {"id": aid, "t_min": s.t / 60, "hr": s.hr}
    if "v" in s.channels:
        out["speed"], out["speed_unit"] = speed_disp(s.channels["v"], units)
        out["grade"] = s.channels["g"]
    if "w" in s.channels:
        out["power"], out["cadence"] = s.channels["w"], s.channels["cad"]
    return NumpyJSONResponse(out)


# --- Garmin key: written, never read back ------------------------------------------------------------------


def client_installed() -> bool:
    return importlib.util.find_spec("garmin_personal_api") is not None


NO_CLIENT = (
    "Garmin sync needs Garmin's client library: install the app again with the garmin extra, as in "
    'uv tool install "mikes-app[finder,garmin] @ git+https://github.com/mikegrudic/mikes-app", then restart it.'
)


def sync_blocker(root, pid: str) -> str | None:
    """Why a Garmin sync of this profile could only fail, or None."""
    if not client_installed():
        return NO_CLIENT
    return None if A.has_garmin_key(root, pid) else A.NO_KEY


def garmin_out(request: Request, pid: str) -> dict:
    """The sync dialog's state: whether a key is stored and where this machine's own key is, never a key.
    ``unavailable`` says why syncing cannot work here at all."""
    root = request.app.state.root
    get_profile(root, pid)
    return {
        "has_key": A.has_garmin_key(root, pid),
        "local_key": A.local_garmin_key() if request.app.state.local_mode else None,
        "unavailable": None if client_installed() else NO_CLIENT,
        "key_page": A.GARMIN_KEY_PAGE,
    }


@router.get("/api/p/{pid}/garmin")
def garmin(pid: str, request: Request):
    return garmin_out(request, pid)


@router.put("/api/p/{pid}/garmin/key")
def set_key(pid: str, body: GarminKey, request: Request):
    get_profile(request.app.state.root, pid)
    A.set_garmin_key(request.app.state.root, pid, body.key)
    return garmin_out(request, pid)


@router.delete("/api/p/{pid}/garmin/key")
def delete_key(pid: str, request: Request):
    get_profile(request.app.state.root, pid)
    A.set_garmin_key(request.app.state.root, pid, None)
    return garmin_out(request, pid)


@router.post("/api/p/{pid}/garmin/key/local")
def adopt_local_key(pid: str, body: LocalKey, request: Request):
    """Copy this machine's own Garmin key into the profile; only for a server running on the user's machine."""
    if not request.app.state.local_mode:
        raise HTTPException(403, "Only a local server can use this machine's Garmin key.")
    get_profile(request.app.state.root, pid)
    A.adopt_local_garmin_key(request.app.state.root, pid, body.source)
    return garmin_out(request, pid)
