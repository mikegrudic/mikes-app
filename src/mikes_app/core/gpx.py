"""GPX read and write: one track (all segments joined) and named waypoints."""

import datetime
import io
import os
from dataclasses import dataclass
from xml.etree import ElementTree

import numpy as np

GPX_NS = "http://www.topografix.com/GPX/1/1"


@dataclass(eq=False)
class Track:
    """Track points in file order. ``time`` is unix seconds, NaN where a point has none."""

    lat: np.ndarray
    lon: np.ndarray
    ele: np.ndarray
    time: np.ndarray
    name: str | None = None


@dataclass(frozen=True)
class Waypoint:
    lat: float
    lon: float
    name: str


def _parse_time(text):
    try:
        t = datetime.datetime.fromisoformat(text.strip())
    except ValueError:
        return np.nan
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.UTC)
    return t.timestamp()


def read_gpx(source: str | os.PathLike | bytes):
    """(Track, [Waypoint]) from a GPX file path or its bytes.

    Track points without ``<ele>`` are skipped; waypoints without a name are skipped."""
    root = ElementTree.parse(io.BytesIO(source) if isinstance(source, bytes) else source).getroot()
    ns_uri = root.tag[1 : root.tag.find("}")] if root.tag.startswith("{") else ""
    ns = {"gpx": ns_uri} if ns_uri else {}
    p = "gpx:" if ns else ""

    lats, lons, eles, times = [], [], [], []
    n_points = 0
    for pt in root.iterfind(f".//{p}trkpt", ns):
        n_points += 1
        ele_el = pt.find(f"{p}ele", ns)
        if ele_el is None or ele_el.text is None:
            continue
        lats.append(float(pt.attrib["lat"]))
        lons.append(float(pt.attrib["lon"]))
        eles.append(float(ele_el.text))
        time_el = pt.find(f"{p}time", ns)
        times.append(_parse_time(time_el.text) if time_el is not None and time_el.text is not None else np.nan)
    if n_points == 0:
        raise ValueError("the GPX file has no track points")
    if not eles:
        raise ValueError(
            "the GPX file has no elevation data; export the route with elevation included "
            "(e.g. from CalTopo: Actions > Export > GPX with elevation)"
        )

    name = None
    for path in (f"{p}trk/{p}name", f"{p}metadata/{p}name"):
        el = root.find(path, ns)
        if el is not None and el.text and el.text.strip():
            name = el.text.strip()
            break

    waypoints = []
    for wpt in root.iterfind(f".//{p}wpt", ns):
        name_el = wpt.find(f"{p}name", ns)
        if name_el is None or name_el.text is None or not name_el.text.strip():
            continue
        waypoints.append(Waypoint(float(wpt.attrib["lat"]), float(wpt.attrib["lon"]), name_el.text.strip()))

    track = Track(lat=np.array(lats), lon=np.array(lons), ele=np.array(eles), time=np.array(times), name=name)
    return track, waypoints


def _iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.UTC).isoformat().replace("+00:00", "Z")


def write_gpx(track, waypoints=()):
    """GPX 1.1 bytes; coordinates are written in full precision so ``read_gpx`` recovers them exactly."""
    E = ElementTree.Element
    S = ElementTree.SubElement
    root = E("gpx", {"xmlns": GPX_NS, "version": "1.1", "creator": "mikes-app"})
    if track.name:
        S(S(root, "metadata"), "name").text = track.name
    for wp in waypoints:
        S(S(root, "wpt", {"lat": repr(float(wp.lat)), "lon": repr(float(wp.lon))}), "name").text = wp.name
    trk = S(root, "trk")
    if track.name:
        S(trk, "name").text = track.name
    seg = S(trk, "trkseg")
    time = track.time if track.time is not None else np.full(len(track.lat), np.nan)
    for lat, lon, ele, t in zip(track.lat, track.lon, track.ele, time):
        pt = S(seg, "trkpt", {"lat": repr(float(lat)), "lon": repr(float(lon))})
        S(pt, "ele").text = repr(float(ele))
        if np.isfinite(t):
            S(pt, "time").text = _iso(float(t))
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
