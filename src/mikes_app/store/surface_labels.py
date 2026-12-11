"""Where trail runs and routes are on road and where on trail, from OpenStreetMap (``store.osm``, ``core.surface``).

A trail run's labels are ``profiles/<pid>/cache/surface/<aid>.json``, a route's ``routes/<rid>/surface.json``::

    {"classifier": VERSION, "file": [size, mtime_ns], "map": [...], "box": [s, w, n, e], "need": [tile keys],
     "stretches": [[start, label], ...], "counted": [[start, label], ...],
     "m": {"road": metres, "trail": ..., "dirt": ..., "off": ..., "uncovered": ...}}

A run's stretches start at seconds from its first record, a route's at indices of its track points (route.gpx as
read), labels being ``core.surface``'s ROAD, TRAIL, DIRT, OFF and UNCOVERED. "stretches" are the map's labels,
"counted" the same with short gaps filled (``core.surface.fill_gaps``): what the fit and the plan use, a gap left in
them taking the run's or route's own surface. "map" is the signature of the map data
in the box (``MapData.signature``): a record whose classifier, file or map data changed is stale, and the labelling
job (``jobs/kinds/surface_labels.py``) labels it again. "need" lists the tiles not yet fetched under its uncovered
stretches. A file that cannot be labelled gets a record with "error" and no stretches.

Only trail runs are labelled (by their surface now, the user's override included): a road run is road throughout.
Routes found by a search are not labelled; they carry the search's own road flags.

The profile's ``profile.json`` records ``map_lookup``: true once the user has agreed to fetching tiles from Overpass,
false if turned off. Labelling from map data already on this machine needs no agreement.
"""

import hashlib
import json
from pathlib import Path

import numpy as np

from mikes_app.core import surface as S
from mikes_app.store import activities as A
from mikes_app.store import osm as O
from mikes_app.store.fs import NotFound, profile_dir, read_json, routes_dir, write_json

MAX_TILES = 150  # a run or route needing more tiles than this (a long-distance trail) is labelled from cache only
STEP_M = 50.0  # longest step between track points counted towards the distances by label


def consent(root: Path, pid: str) -> bool | None:
    """True once the user agreed to fetch map tiles, False if turned off, None if never asked."""
    v = read_json(profile_dir(root, pid) / "profile.json").get("map_lookup")
    return v if isinstance(v, bool) else None


def set_consent(root: Path, pid: str, allow: bool) -> None:
    p = profile_dir(root, pid) / "profile.json"
    d = read_json(p)
    d["map_lookup"] = bool(allow)
    write_json(p, d)


def wanted(row: dict) -> bool:
    """Whether an activity gets labels: a run on trail, outdoors, with a GPS start."""
    return row.get("sport") == "run" and row.get("surface") == "trail" and row.get("start_lat") is not None and not (
        row.get("error"))  # fmt: skip


def should_ask(root: Path, pid: str, new_rows: list[dict]) -> bool:
    """Whether the message reporting these new activities should ask to fetch map tiles: the profile has never
    answered, map data can be used here at all (vertmaxxer), and a new activity is a trail run with GPS."""
    return consent(root, pid) is None and O.cache_dir() is not None and any(wanted(r) for r in new_rows)


# --- records ------------------------------------------------------------------------------------------------------


def run_path(root: Path, pid: str, aid: str) -> Path:
    return A.cache_dir(root, pid) / "surface" / f"{A.check_aid(aid)}.json"


def route_path(root: Path, pid: str, rid: str) -> Path:
    return routes_dir(root, pid) / rid / "surface.json"


def _read(p: Path) -> dict | None:
    try:
        rec = read_json(p)
    except (NotFound, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def file_key(p: Path) -> list[int]:
    st = p.stat()
    return [st.st_size, st.st_mtime_ns]


def current(rec: dict | None, key: list[int]) -> bool:
    """Whether a record holds labels of this file under this classifier (whatever map data they came from)."""
    return bool(rec) and rec.get("classifier") == S.VERSION and rec.get("file") == key and "stretches" in rec


def stale(rec: dict | None, key: list[int], maps: O.MapData) -> bool:
    """Whether a record must be labelled again: missing, of another classifier or file, or of other map data."""
    if not rec or rec.get("classifier") != S.VERSION or rec.get("file") != key:
        return True
    return "box" in rec and rec.get("map") != maps.signature(rec["box"])


# --- labelling ----------------------------------------------------------------------------------------------------


def track_distance(lat, lon) -> np.ndarray:
    """Cumulative distance (m) along points, NaN positions adding nothing."""
    from mikes_app.core.pacing import haversine

    ok = np.flatnonzero(np.isfinite(lat) & np.isfinite(lon))
    d = np.zeros(len(lat))
    if len(ok) > 1:
        d[ok[1:]] = np.cumsum(haversine(lat[ok[:-1]], lon[ok[:-1]], lat[ok[1:]], lon[ok[1:]]))
        d = np.maximum.accumulate(d)
    return d


def _densify(lat, lon, dist):
    """Points every ANCHOR_M along a sparse track, and for each the index of the track segment it lies on."""
    total = float(dist[-1])
    at = np.arange(0.0, total + S.ANCHOR_M, S.ANCHOR_M)
    at[-1] = min(at[-1], total)
    return np.interp(at, dist, lat), np.interp(at, dist, lon), at


def label_track(maps: O.MapData, lat, lon, dist, dense: bool = False) -> dict:
    """A record's map-dependent part for a track: labels per point and the bookkeeping. ``dense``: a sparse track
    (a route) is matched every ANCHOR_M along it, each point taking the label most of its segment has."""
    lat, lon, dist = (np.asarray(x, float) for x in (lat, lon, dist))
    with np.errstate(invalid="ignore"):
        ok = np.isfinite(lat) & np.isfinite(lon) & ((lat != 0) | (lon != 0))
    if not ok.any():
        raise ValueError("no GPS positions")
    box = [float(lat[ok].min()), float(lon[ok].min()), float(lat[ok].max()), float(lon[ok].max())]
    if dense:
        mlat, mlon, mdist = _densify(lat, lon, dist)
    else:
        mlat, mlon, mdist = lat, lon, dist
    an = S.anchors(mlat, mlon, mdist)
    labels = S.match(mlat, mlon, mdist, maps.index(box), maps.covered)
    need = maps.needed(mlat[an], mlon[an])
    if dense:
        seg = np.clip(np.searchsorted(dist, mdist, "right") - 1, 0, len(dist) - 1)
        counts = np.zeros((len(dist), len(S.NAMES)), int)
        np.add.at(counts, (seg, labels), 1)
        nearest = labels[np.clip(np.searchsorted(mdist, dist), 0, len(mdist) - 1)]
        labels = np.where(counts.sum(1) > 0, counts.argmax(1), nearest).astype(np.int8)
    step = np.clip(np.diff(dist, prepend=dist[0]), 0, STEP_M)
    metres = {n: float(step[labels == k].sum()) for k, n in enumerate(S.NAMES)}
    return {"classifier": S.VERSION, "map": maps.signature(box), "box": box, "need": need, "labels": labels,
            "counted": S.fill_gaps(labels, dist), "m": metres}  # fmt: skip


def activity_track(root: Path, pid: str, aid: str):
    """(t s from the first record, lat, lon in degrees with NaN where no fix, cumulative distance m) of an
    activity's records."""
    from hrmodel import sessions as HS

    summary, cols = HS.decode_cached(A.raw_path(root, pid, aid), A.session_cache(root, pid))
    t = cols["timestamp"] - cols["timestamp"][0]
    la, lo = cols.get("position_lat"), cols.get("position_long")
    if la is None or lo is None or summary.get("sub_sport") in A.INDOOR:
        raise ValueError("no GPS positions")
    lat, lon = la * A.DEG_PER_SEMICIRCLE, lo * A.DEG_PER_SEMICIRCLE
    with np.errstate(invalid="ignore"):
        bad = ~((np.abs(lat) <= 90) & (np.abs(lon) <= 180) & ((lat != 0) | (lon != 0)))
    lat, lon = np.where(bad, np.nan, lat), np.where(bad, np.nan, lon)
    d = cols.get("distance")
    if d is None or not np.isfinite(d).any():
        d = track_distance(lat, lon)
    return t, lat, lon, d


def label_run(root: Path, pid: str, aid: str, maps: O.MapData) -> dict:
    """Label one activity and store its record."""
    key = file_key(A.raw_path(root, pid, aid))
    try:
        t, lat, lon, d = activity_track(root, pid, aid)
        rec = label_track(maps, lat, lon, d)
    except (ValueError, KeyError, OSError) as e:  # no positions, or a file the decoder cannot read
        rec = {"classifier": S.VERSION, "error": str(e)}
    else:
        rec["stretches"] = S.runs_of(rec.pop("labels"), t)
        rec["counted"] = S.runs_of(rec.pop("counted"), t)
    rec["file"] = key
    write_json(run_path(root, pid, aid), rec)
    return rec


def route_track(root: Path, pid: str, rid: str):
    """(lat, lon) of a route's track points as the planner reads route.gpx."""
    from mikes_app.core.gpx import read_gpx
    from mikes_app.store import routes as R

    track, _ = read_gpx(R.gpx_path(root, pid, rid).read_bytes())
    return np.asarray(track.lat, float), np.asarray(track.lon, float)


def label_route(root: Path, pid: str, rid: str, maps: O.MapData) -> dict:
    from mikes_app.store import routes as R

    key = file_key(R.gpx_path(root, pid, rid))
    try:
        lat, lon = route_track(root, pid, rid)
        d = track_distance(lat, lon)
        rec = label_track(maps, lat, lon, d, dense=True)
    except (ValueError, OSError) as e:
        rec = {"classifier": S.VERSION, "error": str(e)}
    else:
        rec["stretches"] = S.runs_of(rec.pop("labels"), np.arange(len(lat)))
        rec["counted"] = S.runs_of(rec.pop("counted"), np.arange(len(lat)))
    rec["file"] = key
    write_json(route_path(root, pid, rid), rec)
    return rec


# --- what to do ---------------------------------------------------------------------------------------------------


def labelled_routes(root: Path, pid: str) -> list[str]:
    """Ids of the routes that get labels: every route but those a search found."""
    from mikes_app.store import routes as R

    d = routes_dir(root, pid)
    out = []
    for sub in sorted(d.iterdir()) if d.is_dir() else []:
        if (sub / "meta.json").is_file() and not (sub / "searched.npz").is_file():
            out.append(sub.name)
    return [r for r in out if R.gpx_path(root, pid, r).is_file()]


def pending_runs(root: Path, pid: str, maps: O.MapData, rows=None) -> list[str]:
    rows = A.list_activities(root, pid, sport="run") if rows is None else rows
    out = []
    for r in rows:
        if wanted(r):
            try:
                key = file_key(A.raw_path(root, pid, r["id"]))
            except NotFound:
                continue
            if stale(_read(run_path(root, pid, r["id"])), key, maps):
                out.append(r["id"])
    return out


def pending_routes(root: Path, pid: str, maps: O.MapData) -> list[str]:
    from mikes_app.store import routes as R

    return [rid for rid in labelled_routes(root, pid)
            if stale(_read(route_path(root, pid, rid)), file_key(R.gpx_path(root, pid, rid)), maps)]  # fmt: skip


def needed(root: Path, pid: str, maps: O.MapData, rows=None, routes_only=False) -> list[str]:
    """Tiles not fetched yet that the uncovered stretches of the current routes and (unless ``routes_only``) trail
    runs need, each item's at most MAX_TILES; routes' first, then in the order the items list them."""
    recs = [_read(route_path(root, pid, rid)) for rid in labelled_routes(root, pid)]
    if not routes_only:
        rows = A.list_activities(root, pid, sport="run") if rows is None else rows
        recs += [_read(run_path(root, pid, r["id"])) for r in rows if wanted(r)]
    out = {}
    for rec in recs:
        need = (rec or {}).get("need") or []
        if len(need) <= MAX_TILES:
            out.update(dict.fromkeys(need))
    fetched = {O.tile_key(k // 2**O.TILE_ZOOM, k % 2**O.TILE_ZOOM) for k in maps.tiles}
    return [k for k in out if k not in fetched]


# --- reading labels -----------------------------------------------------------------------------------------------


def run_labels(root: Path, pid: str, aid: str) -> dict | None:
    """The record of an activity whose labels are of its file as it is and of this classifier; else None."""
    try:
        key = file_key(A.raw_path(root, pid, aid))
    except NotFound:
        return None
    rec = _read(run_path(root, pid, aid))
    return rec if current(rec, key) else None


def trail_channel(rec: dict, t) -> np.ndarray:
    """A trail run's "trail" channel at times ``t`` from its record's counted labels: 0 on road, 1 on trail and
    dirt, and in a gap the map leaves (off every way, or outside the map data) 1, the run's own surface."""
    return (S.expand(rec["counted"], t) != S.ROAD).astype(float)


def digest(rec: dict | None) -> str | None:
    """A short fingerprint of a record's labels, for caches of what depends on them."""
    if not rec or "stretches" not in rec:
        return None
    return hashlib.sha256(json.dumps([rec["stretches"], rec.get("counted")]).encode()).hexdigest()[:16]


def route_unknown(root: Path, pid: str, rid: str) -> str | None:
    """Why a route's map labels give it no road or trail, as a clause ("the map tiles along it are not downloaded
    yet"); None when they mark some of it."""
    from mikes_app.store import routes as R

    try:
        key = file_key(R.gpx_path(root, pid, rid))
    except (NotFound, OSError):
        return "its GPX cannot be read"
    rec = _read(route_path(root, pid, rid))
    if rec and rec.get("file") == key and rec.get("error"):
        return f"it could not be labelled ({rec['error']})"
    if not current(rec, key):
        return "it is not labelled yet" if O.cache_dir() is not None else "map data cannot be used here"
    known = [lab for _, lab in rec["stretches"] if lab < S.OFF]
    if known:
        return None
    need = rec.get("need") or []
    if not need:
        return "OpenStreetMap shows no road or path along it"
    if len(need) > MAX_TILES:
        return f"it needs {len(need)} map tiles, more than are downloaded for one route ({MAX_TILES})"
    if consent(root, pid) is not True:
        return "the map tiles along it are not downloaded: Garmin > Look up trail maps… downloads them"
    return "the map tiles along it are not downloaded yet"


def route_labels(root: Path, pid: str, rid: str, n: int | None = None, counted=False) -> np.ndarray | None:
    """Label per track point of a route whose record is of its file as it is and of this classifier, the map's or
    (``counted``) with short gaps filled; else None. ``n``: the number of track points, when the caller has read
    them."""
    from mikes_app.store import routes as R

    try:
        key = file_key(R.gpx_path(root, pid, rid))
    except (NotFound, OSError):
        return None
    rec = _read(route_path(root, pid, rid))
    if not current(rec, key):
        return None
    if n is None:
        n = len(route_track(root, pid, rid)[0])
    return S.expand(rec["counted" if counted else "stretches"], np.arange(n))
