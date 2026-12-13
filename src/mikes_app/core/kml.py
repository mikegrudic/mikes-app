"""KML and KMZ read: one track (all lines joined in document order) and named points as waypoints.

Elements are matched by local name, so KML 2.0 to 2.3 and the gx extension (Google Earth, My Maps, CalTopo, Gaia)
read alike. Most KML has no usable altitude: then the track's elevation comes from ``elevation`` (a DEM sampler)
along the line resampled to ``FILL_STEP_M``.
"""

import io
import re
import zipfile
from xml.etree import ElementTree

import numpy as np

from mikes_app.core.gpx import Track, Waypoint, _parse_time
from mikes_app.core.pacing import haversine

ZIP_MAGIC = b"PK\x03\x04"
FILL_STEP_M = 10.0  # the most a DEM-filled track goes between points; vertmaxxer resamples its ways the same
RELATIVE_MODES = frozenset({"relativeToGround", "relativeToSeaFloor", "clampToSeaFloor"})  # not elevations


def is_kml(data: bytes, filename: str | None = None) -> bool:
    """A KMZ (a zip) or KML by content, else by the file's extension."""
    return (data[:4] == ZIP_MAGIC or b"<kml" in data[:4096]
            or (filename or "").lower().endswith((".kml", ".kmz")))  # fmt: skip


def _kml_bytes(data: bytes) -> bytes:
    if data[:4] != ZIP_MAGIC:
        return data
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".kml")]
            if not names:
                raise ValueError("This zip file has no KML file in it, so it cannot be a route.")
            return z.read("doc.kml" if "doc.kml" in names else names[0])
    except zipfile.BadZipFile as e:
        raise ValueError(f"This is not a readable KMZ file ({e}).") from None


def _local(el) -> str:
    return el.tag.rpartition("}")[2] if isinstance(el.tag, str) else ""


def _child(el, name):
    return next((c for c in el if _local(c) == name), None)


def _text(el, name) -> str:
    c = _child(el, name)
    return (c.text or "").strip() if c is not None else ""


def _line_string(geom):
    """(lon, lat, alt) rows from ``coordinates``: tuples ``lon,lat[,alt]`` apart by whitespace; alt NaN if none."""
    text = re.sub(r"\s*,\s*", ",", _text(geom, "coordinates"))
    rows = []
    for tup in text.split():
        v = tup.split(",")
        rows.append((float(v[0]), float(v[1]), float(v[2]) if len(v) > 2 and v[2] else np.nan))
    return rows


def _gx_track(geom):
    """(lon, lat, alt) rows and times from ``gx:coord`` ("lon lat alt") and ``when``, paired in order."""
    rows = []
    for c in geom:
        if _local(c) == "coord":
            v = (c.text or "").split()
            rows.append((float(v[0]), float(v[1]), float(v[2]) if len(v) > 2 else np.nan))
    whens = [_parse_time(c.text or "") for c in geom if _local(c) == "when"]
    times = whens if len(whens) == len(rows) else [np.nan] * len(rows)
    return rows, times


def read_kml(source: bytes, elevation=None):
    """(Track, [Waypoint]) from KML or KMZ bytes.

    Each LineString and gx:Track (also inside MultiGeometry and gx:MultiTrack) is a piece of the track, in document
    order. The file's altitudes are the elevation when every point has one, not all are zero and none is relative
    to the ground; otherwise the track is resampled to ``FILL_STEP_M`` and ``elevation(lat, lon)`` gives it.
    Placemarks with a Point and a name are waypoints. The track is named by its line placemark when there is one,
    else by the Document. Raises ValueError for a file without a line."""
    try:
        root = ElementTree.parse(io.BytesIO(_kml_bytes(source))).getroot()
    except ElementTree.ParseError as e:
        raise ValueError(f"This is not a readable KML file ({e}).") from None

    rows, times, waypoints, line_names = [], [], [], []
    relative = False
    try:
        for pm in root.iter():
            if _local(pm) != "Placemark":
                continue
            name = _text(pm, "name")
            has_line = False
            for geom in pm.iter():
                kind = _local(geom)
                if kind == "LineString":
                    r, t = _line_string(geom), None
                elif kind == "Track":
                    r, t = _gx_track(geom)
                elif kind == "Point" and name:
                    lon, lat = _line_string(geom)[0][:2]
                    waypoints.append(Waypoint(lat, lon, name))
                    continue
                else:
                    continue
                rows += r
                times += t or [np.nan] * len(r)
                relative |= _text(geom, "altitudeMode") in RELATIVE_MODES
                has_line = True
            if has_line:
                line_names.append(name)
    except (ValueError, IndexError) as e:
        raise ValueError(f"This KML file has a coordinate that cannot be read ({e}).") from None
    if len(rows) < 2:
        raise ValueError("This KML file has no line (a path or a track), so it cannot be a route.")

    doc = next((el for el in root.iter() if _local(el) == "Document"), None)
    doc_name = _text(doc, "name") if doc is not None else ""
    name = (line_names[0] if len(line_names) == 1 else "") or doc_name or next((n for n in line_names if n), "")
    lon, lat, alt = np.array(rows, dtype=float).T
    track = Track(lat=lat, lon=lon, ele=alt, time=np.array(times, dtype=float), name=name or None)
    if np.isfinite(alt).all() and (alt != 0).any() and not relative:
        return track, waypoints
    if elevation is None:
        raise ValueError("This KML file has no elevation.")
    track = densify(track, FILL_STEP_M)
    track.ele = np.asarray(elevation(track.lat, track.lon), dtype=float)
    return track, waypoints


def densify(track, step_m):
    """The track with points added along each segment longer than ``step_m``, evenly, so none is; positions and
    times interpolated linearly. Elevation is NaN throughout."""
    seg = haversine(track.lat[:-1], track.lon[:-1], track.lat[1:], track.lon[1:])
    n = np.maximum(1, np.ceil(seg / step_m).astype(int))  # pieces per segment
    at = np.concatenate([i + np.arange(k) / k for i, k in enumerate(n)] + [[len(seg)]])  # fractional point index
    lo = at.astype(int)
    hi = np.minimum(lo + 1, len(seg))
    f = at - lo

    def interp(x):
        x = np.asarray(x, dtype=float)
        return np.where(f == 0, x[lo], x[lo] + f * (x[hi] - x[lo]))  # a point's own value even beside a NaN

    lat, lon, time = interp(track.lat), interp(track.lon), interp(track.time)
    return Track(lat=lat, lon=lon, ele=np.full(len(at), np.nan), time=time, name=track.name)
