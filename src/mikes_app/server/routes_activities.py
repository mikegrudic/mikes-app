"""Activity library: list, upload, annotate, one activity's records; the profile's Garmin key."""

from datetime import datetime

import numpy as np
from fastapi import APIRouter, File, Request, UploadFile
from pydantic import BaseModel

from mikes_app.server import fmt
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.profiles import get_profile

router = APIRouter()


class ActivityPatch(BaseModel):
    exclude: bool | None = None
    reason: str | None = None
    surface: str | None = "unset"  # "road" | "trail" | null (from the FIT file); absent leaves it


class GarminKey(BaseModel):
    key: str


class GarminSettings(BaseModel):
    use_default_key: bool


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


def activity_out(row: dict, units: str) -> dict:
    """Activity: the stored row plus display strings."""
    return {
        **row,
        "date_str": date_str(row.get("start")),
        "type_str": type_str(row),
        "duration_str": fmt.duration(row.get("timer_s")),
        "distance_str": fmt.distance(row.get("distance_m"), units),
        "avg_hr_str": hr_str(row.get("avg_hr")),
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
        "baseline_forecast_str": f"{rec['baseline_forecast']:.1f} ± {rec['baseline_sd']:.1f} bpm"
        if rec.get("baseline_sd") is not None and np.isfinite(rec["baseline_sd"])
        else f"{rec['baseline_forecast']:.1f} bpm",
    }


@router.post("/api/p/{pid}/activities")
def upload(pid: str, request: Request, files: list[UploadFile] = File(...)):
    """FIT files (or zips of them). New sessions of a sport with a current fit get their forecast error
    recorded; ``refit`` offers the fit request that would absorb them."""
    root, units = request.app.state.root, _units(request, pid)
    out = A.add_files(root, pid, [(f.filename or "upload.fit", f.file.read()) for f in files])
    arr = F.on_arrival(root, pid, [r["id"] for r in out["added"]]) if out["added"] else {"forecasts": [], "refit": None}
    return NumpyJSONResponse({
        "added": [activity_out(r, units) for r in out["added"]],
        "skipped": out["skipped"],
        "forecasts": [forecast_out(r) for r in arr["forecasts"]],
        "refit": arr["refit"],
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
    row = A.annotate(request.app.state.root, pid, aid, **kw)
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


@router.get("/api/p/{pid}/garmin")
def garmin(pid: str, request: Request):
    return A.garmin_settings(request.app.state.root, pid)


@router.put("/api/p/{pid}/garmin/key")
def set_key(pid: str, body: GarminKey, request: Request):
    return A.set_garmin_key(request.app.state.root, pid, body.key)


@router.delete("/api/p/{pid}/garmin/key")
def delete_key(pid: str, request: Request):
    return A.set_garmin_key(request.app.state.root, pid, None)


@router.put("/api/p/{pid}/garmin")
def set_garmin(pid: str, body: GarminSettings, request: Request):
    return A.set_garmin_default(request.app.state.root, pid, body.use_default_key)
