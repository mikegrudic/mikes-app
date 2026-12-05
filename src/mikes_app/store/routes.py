"""Route library: ``profiles/<pid>/routes/<rid>/``.

``route.gpx`` is the file as given; ``meta.json`` holds name, source, created, distance, gain, waypoints and a
free metadata dict; ``track.npz`` caches the per-point profile (lat, lon, dist_m, ele_m) so the GPX is parsed
once, at upload, at the default smoothing. Saved planner settings live in ``plans/<name>.json``. A route a search
found also keeps ``searched.npz``: the points with the elevation the search scored and which are on roads. A route
made from a recorded activity (source "activity") is its GPS track with the recorded times; ``metadata.activity``
holds the activity id.
"""

import functools
import io
import shutil
from pathlib import Path

import numpy as np

from mikes_app.store.fs import (
    NotFound,
    check_id,
    check_name,
    make_unique_dir,
    now_iso,
    read_json,
    routes_dir,
    write_bytes,
    write_json,
)

SOURCES = ("import", "finder", "activity")
SUMMARY_KEYS = ("id", "name", "source", "created", "distance_m", "gain_m")
DEFAULT_SMOOTHING_M = 30.0  # the smoothing of track.npz and meta's gain_m
LAST_PLAN = "last"  # plans/<name>.json holding the planner settings last used for a route


def _route_dir(root: Path, pid: str, rid: str) -> Path:
    d = routes_dir(root, pid) / check_id(rid, "route id")
    if not (d / "meta.json").is_file():
        raise NotFound(f"no route {rid!r}")
    return d


def _meta(d: Path) -> dict:
    return {"id": d.name, **read_json(d / "meta.json")}


def add_route(
    root: Path,
    pid: str,
    gpx: bytes,
    name: str | None = None,
    source: str = "import",
    metadata: dict | None = None,
    fallback_name: str = "Route",
) -> dict:
    """Store a route from GPX bytes and return its meta. The name is ``name``, else the GPX track name, else
    ``fallback_name``. Raises ValueError if the GPX has no usable track. Safe to call from a job worker."""
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}, not {source!r}")
    from mikes_app.core.gpx import read_gpx
    from mikes_app.core.pacing import build_profile, total_gain

    try:
        track, waypoints = read_gpx(gpx)
        profile = build_profile(track)
        gain = float(total_gain(profile))
    except Exception as e:
        raise ValueError(f"could not read GPX: {e}") from e
    if len(profile.distance) < 2:
        raise ValueError("GPX track has fewer than two points")

    parent = routes_dir(root, pid)
    rid, d = make_unique_dir(parent)
    try:
        write_bytes(d / "route.gpx", gpx)
        buf = io.BytesIO()
        np.savez(buf, lat=profile.lat, lon=profile.lon, dist_m=profile.distance, ele_m=profile.elevation)
        write_bytes(d / "track.npz", buf.getvalue())
        meta = {
            "name": (name or "").strip() or (track.name or "").strip() or fallback_name,
            "source": source,
            "created": now_iso(),
            "distance_m": float(profile.distance[-1]),
            "gain_m": gain,
            "waypoints": [{"lat": float(w.lat), "lon": float(w.lon), "name": w.name} for w in waypoints],
            "metadata": metadata or {},
        }
        # meta.json last: a route directory without it is incomplete and invisible
        write_json(d / "meta.json", meta)
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    return {"id": rid, **meta}


@functools.lru_cache(maxsize=512)
def _smoothed(gpx: str, mtime_ns: int, smoothing_m: float) -> tuple[dict, float]:
    """(per-point arrays, gain) of a GPX file at a smoothing other than the default; keyed by mtime."""
    from mikes_app.core.gpx import read_gpx
    from mikes_app.core.pacing import build_profile, total_gain

    prof = build_profile(read_gpx(gpx)[0], smoothing_m=smoothing_m)
    arrays = {"lat": prof.lat, "lon": prof.lon, "dist_m": prof.distance, "ele_m": prof.elevation}
    return arrays, float(total_gain(prof))


def _at(d: Path, smoothing_m: float) -> tuple[dict, float]:
    p = d / "route.gpx"
    return _smoothed(str(p), p.stat().st_mtime_ns, float(smoothing_m))


def list_routes(root: Path, pid: str, smoothing_m: float = DEFAULT_SMOOTHING_M) -> list[dict]:
    """Summaries (SUMMARY_KEYS), newest first, with the gain at ``smoothing_m``."""
    parent = routes_dir(root, pid)
    if not parent.is_dir():
        return []
    out = []
    for d in sorted(parent.iterdir(), reverse=True):
        if (d / "meta.json").is_file():
            m = _meta(d)
            if smoothing_m != DEFAULT_SMOOTHING_M:
                m["gain_m"] = _at(d, smoothing_m)[1]
            out.append({k: m[k] for k in SUMMARY_KEYS})
    return out


def get_route(root: Path, pid: str, rid: str, smoothing_m: float = DEFAULT_SMOOTHING_M) -> dict:
    """Full meta: summary keys plus waypoints and metadata, with the gain at ``smoothing_m``."""
    d = _route_dir(root, pid, rid)
    m = _meta(d)
    if smoothing_m != DEFAULT_SMOOTHING_M:
        m["gain_m"] = _at(d, smoothing_m)[1]
    return m


def get_track(root: Path, pid: str, rid: str, smoothing_m: float = DEFAULT_SMOOTHING_M) -> dict[str, np.ndarray]:
    """Per-point arrays: lat, lon, dist_m, ele_m (elevation smoothed over ``smoothing_m``)."""
    d = _route_dir(root, pid, rid)
    if smoothing_m != DEFAULT_SMOOTHING_M:
        return dict(_at(d, smoothing_m)[0])
    with np.load(d / "track.npz") as z:
        return {k: z[k] for k in ("lat", "lon", "dist_m", "ele_m")}


def save_searched(root: Path, pid: str, rid: str, lat, lon, ele_m, road) -> None:
    """The route's points as a search scored them: elevation (m) as smoothed in the search, and road flags."""
    buf = io.BytesIO()
    np.savez(buf, lat=lat, lon=lon, ele_m=ele_m, road=np.asarray(road, bool))
    write_bytes(_route_dir(root, pid, rid) / "searched.npz", buf.getvalue())


def load_searched(root: Path, pid: str, rid: str) -> dict[str, np.ndarray] | None:
    """lat, lon, ele_m, road as save_searched stored them, or None for a route no search found."""
    p = _route_dir(root, pid, rid) / "searched.npz"
    if not p.is_file():
        return None
    with np.load(p) as z:
        return {k: z[k] for k in ("lat", "lon", "ele_m", "road")}


def activity_track(root: Path, pid: str, aid: str):
    """A gpx.Track of a recorded activity, from its cached decode: every record with a GPS fix, its elevation
    (gaps filled along time) and its time. The whole recording, flagged stretches included: those are left out of
    the HR model, not off the ground covered. Raises ValueError for an activity without GPS or elevation."""
    from hrmodel import sessions as S

    from mikes_app.core.gpx import Track
    from mikes_app.store import activities as A

    summary, cols = S.decode_cached(A.raw_path(root, pid, aid), A.session_cache(root, pid))
    lat, lon = cols.get("position_lat"), cols.get("position_long")
    if lat is None or lon is None or summary.get("sub_sport") in A.INDOOR:
        raise ValueError("This activity has no GPS track (indoor or virtual), so it cannot be a route.")
    lat, lon = lat * A.DEG_PER_SEMICIRCLE, lon * A.DEG_PER_SEMICIRCLE
    with np.errstate(invalid="ignore"):
        fix = (np.abs(lat) <= 90) & (np.abs(lon) <= 180) & ((lat != 0) | (lon != 0))  # NaN fails; 0, 0 is no fix
    if fix.sum() < 2:
        raise ValueError("This activity has no GPS track (indoor or virtual), so it cannot be a route.")
    ele = cols.get("enhanced_altitude")
    if ele is None or not np.isfinite(ele[fix]).any():
        ele = cols.get("altitude")
    t = cols["timestamp"][fix]
    ele = None if ele is None else ele[fix]
    if ele is None or not np.isfinite(ele).any():
        raise ValueError("This activity recorded no elevation, so it cannot be planned as a route.")
    ok = np.isfinite(ele)
    ele = np.interp(t, t[ok], ele[ok])
    return Track(lat=lat[fix], lon=lon[fix], ele=ele, time=t)


def find_activity_route(root: Path, pid: str, aid: str) -> dict | None:
    """The route made from activity ``aid``, if there is one."""
    parent = routes_dir(root, pid)
    if parent.is_dir():
        for d in sorted(parent.iterdir()):
            if (d / "meta.json").is_file():
                m = _meta(d)
                if m["source"] == "activity" and m.get("metadata", {}).get("activity") == aid:
                    return m
    return None


def gpx_path(root: Path, pid: str, rid: str) -> Path:
    return _route_dir(root, pid, rid) / "route.gpx"


def rename_route(root: Path, pid: str, rid: str, name: str) -> dict:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name must be a non-empty string")
    d = _route_dir(root, pid, rid)
    meta = read_json(d / "meta.json")
    meta["name"] = name.strip()
    write_json(d / "meta.json", meta)
    return {"id": rid, **meta}


def delete_route(root: Path, pid: str, rid: str) -> None:
    d = _route_dir(root, pid, rid)
    # hide it first so a reader never sees a half-deleted route
    (d / "meta.json").unlink()
    shutil.rmtree(d)


def save_plan(root: Path, pid: str, rid: str, name: str, settings: dict) -> None:
    write_json(_route_dir(root, pid, rid) / "plans" / f"{check_name(name, 'plan name')}.json", settings)


def load_plan(root: Path, pid: str, rid: str, name: str) -> dict:
    p = _route_dir(root, pid, rid) / "plans" / f"{check_name(name, 'plan name')}.json"
    if not p.is_file():
        raise NotFound(f"no plan {name!r}")
    return read_json(p)


def list_plans(root: Path, pid: str, rid: str) -> list[str]:
    d = _route_dir(root, pid, rid) / "plans"
    return sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []
