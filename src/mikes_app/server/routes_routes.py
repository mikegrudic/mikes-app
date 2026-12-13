"""Route library: upload (GPX, FIT or KML), a route from a recorded activity, list, detail with track, rename,
delete, GPX download."""

import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from mikes_app.core import surface as S
from mikes_app.core.gpx import write_gpx
from mikes_app.core.kml import is_kml, read_kml
from mikes_app.core.pacing import UNIT_M, is_aid_station
from mikes_app.server import fmt
from mikes_app.server.display import thin
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.server.routes_activities import date_str, type_str
from mikes_app.server.routes_surfaces import start_labels
from mikes_app.store import activities, dem
from mikes_app.store import routes as store
from mikes_app.store import surface_labels as labels
from mikes_app.store.profiles import get_profile, get_settings

router = APIRouter()


class RoutePatch(BaseModel):
    name: str


class FromActivity(BaseModel):
    aid: str


def summary(route: dict, units: str) -> dict:
    """RouteSummary: stored fields plus display strings in the profile's units."""
    out = {k: route[k] for k in store.SUMMARY_KEYS}
    out["distance_str"] = fmt.distance(route["distance_m"], units)
    out["gain_str"] = fmt.elevation(route["gain_m"], units)
    return out


def _units(request: Request, pid: str) -> str:
    return get_profile(request.app.state.root, pid)["units"]


def _smoothing(request: Request, pid: str) -> float:
    return get_settings(request.app.state.root, pid)["route_smooth_m"]


@router.get("/api/p/{pid}/routes")
def list_routes(pid: str, request: Request):
    units = _units(request, pid)
    routes = store.list_routes(request.app.state.root, pid, _smoothing(request, pid))
    return {"routes": [summary(r, units) for r in routes]}


def _activity_name(summary: dict, track) -> str:
    """Date and type, as a route sent from Data and Modeling is named."""
    row = {"fit_sport": summary["sport"], "sub_sport": summary["sub_sport"],
           "sport": activities.SPORTS.get(summary["sport"])}  # fmt: skip
    start = summary["start_time"] or datetime.fromtimestamp(track.time[0], UTC)
    return f"{date_str(start.isoformat())[:10]} {type_str({**row, 'surface': activities.effective_surface(row)})}"


@router.post("/api/p/{pid}/routes")
def upload_route(pid: str, request: Request, file: UploadFile = File(...), name: str | None = Form(None)):
    """A GPX file, a FIT course or activity, or a KML or KMZ file (stored as GPX)."""
    units = _units(request, pid)
    fallback = Path(file.filename).stem if file.filename else "Route"
    data = file.file.read()
    fit = data[8:12] == b".FIT" or (file.filename or "").lower().endswith(".fit")
    kml = not fit and is_kml(data, file.filename)
    if fit:
        track, waypoints, activity = store.fit_route(data)
        if activity is not None:
            track = replace(track, name=_activity_name(activity, track))
        data = write_gpx(track, waypoints)
    elif kml:
        data = write_gpx(*read_kml(data, elevation=dem.elevation))
    route = store.add_route(
        request.app.state.root,
        pid,
        data,
        name=name,
        source="import",
        metadata={"filename": file.filename},
        fallback_name=fallback or "Route",
        file_format="fit" if fit else "kml" if kml else "gpx",
    )
    start_labels(request.app.state.root, request.app.state.runner, pid, fetch=True)  # where it is on road
    return summary(route, units)


@router.post("/api/p/{pid}/routes/from-activity")
def route_from_activity(pid: str, body: FromActivity, request: Request):
    """The activity's GPS track with its recorded times as a route, named by date, type and place. An activity
    already in the list gives its route (``existing``) instead of a copy."""
    root, units = request.app.state.root, _units(request, pid)
    row = activities.get_activity(root, pid, body.aid)
    route = store.find_activity_route(root, pid, body.aid)
    if route is not None:
        return {**summary(route, units), "existing": True}
    track = store.activity_track(root, pid, body.aid)
    when = date_str(row["start"])
    name = f"{when[:10]} {type_str(row)}" + (f", {row['place']}" if row.get("place") else "")
    info = [{"label": "From activity", "value": f"{when} {type_str(row)}"}]
    route = store.add_route(root, pid, write_gpx(replace(track, name=name)), name=name, source="activity",
                            metadata={"activity": body.aid, "info": info})  # fmt: skip
    start_labels(root, request.app.state.runner, pid, fetch=True)
    return {**summary(route, units), "existing": False}


def display_track(track: dict, units: str) -> dict:
    """Adds dist_disp / ele_disp in the given units (mi and ft, or km and m) to the stored per-point arrays."""
    imperial = units == "imperial"
    unit = "mi" if imperial else "km"
    out = {
        **track,
        "dist_disp": track["dist_m"] / UNIT_M[unit],
        "ele_disp": track["ele_m"] / fmt.M_PER_FT if imperial else track["ele_m"],
        "dist_unit": unit,
        "ele_unit": "ft" if imperial else "m",
        "x_format": fmt.hint("num", unit, 2),
        "y_format": fmt.hint("num", "ft" if imperial else "m", 0),
    }
    return thin(out, len(track["dist_m"]))


def surface_out(root, pid: str, rid: str, units: str) -> list[list] | None:
    """[[from, to, "road" | "trail" | "dirt", assumed], ...] in display distance: where the route's map labels put
    it, gaps in the map as a plan counts them (``core.surface.band``); None for a route a search found, or one not
    labelled yet."""
    lab = labels.route_labels(root, pid, rid)
    if lab is None or not (lab < S.OFF).any():
        return None
    lat, lon = labels.route_track(root, pid, rid)
    m = labels.track_distance(lat, lon)
    cnt = labels.route_labels(root, pid, rid, n=len(lat), counted=True)
    return S.band(lab, cnt, m / UNIT_M["mi" if units == "imperial" else "km"], S.own_of(lab, m))


def surface_str(stretches) -> str | None:
    """``trail 77 %, road 23 %``: the shares of a route's distance the map labels."""
    stretches = [s for s in stretches or () if not s[3]]
    if not stretches:
        return None
    by = {}
    for a, b, k, _ in stretches:
        k = "trail" if k == "dirt" else k
        by[k] = by.get(k, 0.0) + b - a
    total = sum(by.values())
    return ", ".join(f"{k} {100 * v / total:.0f} %" for k, v in sorted(by.items(), key=lambda kv: -kv[1]))


@router.get("/api/p/{pid}/routes/{rid}")
def route_detail(pid: str, rid: str, request: Request):
    root, units = request.app.state.root, _units(request, pid)
    smoothing = _smoothing(request, pid)
    route = store.get_route(root, pid, rid, smoothing)
    return NumpyJSONResponse({
        **summary(route, units),
        "track": display_track(store.get_track(root, pid, rid, smoothing), units),
        "waypoints": [{**w, "aid": is_aid_station(w["name"])} for w in route["waypoints"]],
        "info": route.get("metadata", {}).get("info", []),
        "surface": (surface := surface_out(root, pid, rid, units)),
        "surface_str": surface_str(surface) or unknown_str(root, pid, rid),
    })  # fmt: skip


def unknown_str(root, pid: str, rid: str) -> str | None:
    """``not known: ...``, why an imported route has no road and trail; None for a route a search found."""
    if store.load_searched(root, pid, rid) is not None:
        return None
    why = labels.route_unknown(root, pid, rid)
    return f"not known: {why}" if why else None


@router.get("/api/p/{pid}/routes/{rid}/gpx")
def route_gpx(pid: str, rid: str, request: Request):
    root = request.app.state.root
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", store.get_route(root, pid, rid)["name"]).strip() or "route"
    return FileResponse(store.gpx_path(root, pid, rid), media_type="application/gpx+xml", filename=f"{name}.gpx")


@router.patch("/api/p/{pid}/routes/{rid}")
def rename_route(pid: str, rid: str, body: RoutePatch, request: Request):
    return summary(store.rename_route(request.app.state.root, pid, rid, body.name), _units(request, pid))


@router.delete("/api/p/{pid}/routes/{rid}")
def delete_route(pid: str, rid: str, request: Request):
    store.delete_route(request.app.state.root, pid, rid)
    return {"ok": True}
