"""OpenStreetMap Nominatim: place search for Go to (coordinates are parsed here), and the reverse lookups that name
where activities start (``reverse``, used by the place_lookup job).

Every request, from the server or a job's process, waits its turn in ``_turn``, so together they keep Nominatim's
usage policy of at most one request per second.
"""

import fcntl
import json
import os
import re
import ssl
import tempfile
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from importlib.metadata import version
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fastapi import APIRouter, HTTPException

router = APIRouter()

# MIKES_APP_NOMINATIM points the app at another Nominatim server, such as a self-hosted one or a test's fake.
BASE = os.environ.get("MIKES_APP_NOMINATIM", "https://nominatim.openstreetmap.org").rstrip("/")
NOMINATIM = BASE + "/search"
REVERSE = BASE + "/reverse"
LIMIT = 8
TIMEOUT_S = 8
MIN_INTERVAL_S = 1.0  # Nominatim's usage policy: at most one request per second
CACHE_SIZE = 64
# Address detail of a reverse lookup: 14 (neighbourhood) is the coarsest level whose answer still names a hamlet;
# coarser ones answer with the village, town, city or county around it.
REVERSE_ZOOM = 14
# The time of the latest request by any of this user's processes; None keeps the turn within this process.
STAMP: Path | None = Path(tempfile.gettempdir()) / "mikes-app-nominatim.stamp"

# One coordinate: optional sign, degrees, optional minutes and seconds, and a hemisphere letter before or after.
_NUM = r"\d+(?:\.\d+)?"


def _part(i, letter_first):
    h = rf"(?P<h{i}>[NSEW])?"
    # minutes follow a degree sign or a space, so "42.5'" cannot split into 4° 2.5'; seconds need minutes
    body = (
        rf"(?P<sign{i}>[+-])?\s*(?P<deg{i}>{_NUM})(?:\s*[°º])?\s*"
        rf"(?:(?<=[°º\s])(?P<min{i}>{_NUM})\s*'\s*(?:(?P<sec{i}>{_NUM})\s*(?:\"|'')\s*)?)?"
    )
    return h + r"\s*" + body if letter_first else body + h


# The two coordinates are separated by a comma, semicolon or space, or follow straight on after a letter or symbol.
# Letters go either all before or all after the numbers; mixing them is ambiguous ("N42 W74" vs "42N 74W").
_SEP = r"(?:\s*[,;]\s*|\s+|(?<=[NSEW°º'\"]))"
_COORDS = [re.compile(r"^\s*" + _part(0, f) + _SEP + _part(1, f) + r"\s*$") for f in (False, True)]
_PRIMES = str.maketrans({"′": "'", "’": "'", "‘": "'", "″": '"', "“": '"', "”": '"', "˚": "°"})


def _value(m, i):
    deg, mins, secs = m[f"deg{i}"], m[f"min{i}"], m[f"sec{i}"]
    if (mins or secs) and "." in deg:
        raise ValueError("Give fractional degrees or minutes and seconds, not both.")
    if secs and mins and "." in mins:
        raise ValueError("Give fractional minutes or seconds, not both.")
    for name, v in (("Minutes", mins), ("Seconds", secs)):
        if v is not None and float(v) >= 60:
            raise ValueError(f"{name} must be less than 60 (got {v}).")
    v = float(deg) + float(mins or 0) / 60 + float(secs or 0) / 3600
    hemi, sign = m[f"h{i}"], m[f"sign{i}"]
    if hemi and sign:
        raise ValueError("Give a hemisphere letter or a sign, not both.")
    if sign == "-" or hemi in ("S", "W"):
        v = -v
    return v, ("lat" if hemi in ("N", "S") else "lon" if hemi else None)


def parse_coordinates(text: str) -> tuple[float, float] | None:
    """(lat, lon) in degrees if ``text`` is a coordinate pair, None if it is not one (a place name).

    Accepts decimal degrees and degrees-minutes-seconds, separated by a comma or space, with signs or N/S/E/W.
    Without letters the order is latitude, longitude. Raises ValueError for a pair that is malformed or out of range.
    """
    text = text.translate(_PRIMES).upper()
    m = _COORDS[0].match(text) or _COORDS[1].match(text)
    if not m:
        return None
    (a, axis_a), (b, axis_b) = _value(m, 0), _value(m, 1)
    if axis_a and axis_a == axis_b:
        raise ValueError("Both coordinates have the same kind of hemisphere letter; give one of N/S and one of E/W.")
    if axis_a == "lon" or axis_b == "lat":
        a, b = b, a
    if not -90 <= a <= 90:
        raise ValueError(f"Latitude {a:g} is out of range: it must be between -90 and 90.")
    if not -180 <= b <= 180:
        raise ValueError(f"Longitude {b:g} is out of range: it must be between -180 and 180.")
    return a, b


def _ssl_context():
    # python.org builds for macOS come without a CA store; certifi's, when installed, fills the gap
    try:
        import certifi
    except ImportError:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


def _get(url: str):
    req = Request(url, headers={"User-Agent": f"mikes-app/{version('mikes-app')}"})
    with urlopen(req, timeout=TIMEOUT_S, context=_ssl_context()) as r:
        return json.load(r)


def _fetch(query: str) -> list[dict]:
    """Nominatim's raw jsonv2 results for ``query``."""
    return _get(NOMINATIM + "?" + urlencode({"q": query, "format": "jsonv2", "limit": LIMIT}))


def reverse_url(cell: str) -> str:
    """The reverse lookup of a start cell, ``"41.420,-73.955"`` (``store.places.cell``)."""
    lat, lon = cell.split(",")
    # What leaves the machine: the start rounded to 3 decimals (about 100 m) and fixed parameters, nothing else (no
    # activity id, name, time or profile detail).
    params = {"lat": f"{float(lat):.3f}", "lon": f"{float(lon):.3f}", "format": "jsonv2", "zoom": REVERSE_ZOOM,
              "accept-language": "en"}  # fmt: skip
    return REVERSE + "?" + urlencode(params)


def _fetch_reverse(cell: str) -> dict:
    """Nominatim's raw jsonv2 answer for a start cell."""
    return _get(reverse_url(cell))


_lock = threading.RLock()
_last = 0.0  # time.monotonic() when this process's last request finished
_cache: OrderedDict[str, list[dict]] = OrderedDict()


def _stamp_file():
    try:
        return open(STAMP, "a+") if STAMP else nullcontext()
    except OSError:
        return nullcontext()  # an unwritable temp folder: this process keeps its own turn


@contextmanager
def _turn():
    """Hold the one request a second: wait until MIN_INTERVAL_S after the last request by this process or, through
    STAMP, another of the app's (a job's), and stamp the time once this one is done."""
    global _last
    with _lock, _stamp_file() as f:
        other = 0.0
        if f:
            fcntl.flock(f, fcntl.LOCK_EX)  # released when the file closes
            f.seek(0)
            try:
                other = float(f.read().strip() or 0)  # time.monotonic(), which is machine-wide
            except ValueError:
                pass
        # never more than one interval: a stamp from before a reboot is ahead of the clock
        wait = min(MIN_INTERVAL_S, max(_last, other) + MIN_INTERVAL_S - time.monotonic())
        if wait > 0:
            time.sleep(wait)
        try:
            yield
        finally:
            _last = time.monotonic()
            if f:
                f.seek(0)
                f.truncate()
                f.write(repr(_last))
                f.flush()


def _place(r: dict) -> dict:
    bb = r.get("boundingbox")  # Nominatim's order: south, north, west, east
    bbox = [float(bb[0]), float(bb[2]), float(bb[1]), float(bb[3])] if bb and len(bb) == 4 else None
    return {
        "name": r.get("display_name") or r.get("name") or "",
        "lat": float(r["lat"]),
        "lon": float(r["lon"]),
        "bbox": bbox,
        "kind": "place",
    }


def search_places(query: str) -> list[dict]:
    key = " ".join(query.split()).casefold()
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
        try:
            with _turn():
                raw = _fetch(query)
            places = [_place(r) for r in raw]
        except HTTPError as e:
            why = "it is limiting requests; try again in a minute" if e.code == 429 else f"it answered {e.code}"
            raise HTTPException(502, f"Place search failed: {why}.") from None
        except (URLError, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise HTTPException(
                502,
                f"Place search failed: could not reach OpenStreetMap Nominatim ({reason}). "
                "Coordinates still work offline.",
            ) from None
        except (ValueError, KeyError, TypeError):
            raise HTTPException(502, "Place search failed: Nominatim sent an answer this app could not read.") from None
        _cache[key] = places
        if len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
        return places


# --- naming where activities start -----------------------------------------------------------------------------

SETTLEMENTS = ("hamlet", "village", "town", "city", "municipality")  # smallest first
LOCALITIES = ("suburb", "neighbourhood")  # only where no settlement is named
_US_PREFIX = re.compile(r"^(?:Town|Village|City|Township|Borough) of ")  # "Town of Shandaken"


def place_label(address: dict) -> str | None:
    """A town-level label from a Nominatim address: the smallest settlement named, else a suburb or neighbourhood,
    else the county; then the state's code in the US ("Cold Spring, NY"), the country elsewhere ("Chamonix-Mont-Blanc,
    France"). None when the address names none of these."""
    name = next((address[k] for k in (*SETTLEMENTS, *LOCALITIES, "county") if address.get(k)), None)
    if not name:
        return None
    if address.get("country_code") == "us":
        name = _US_PREFIX.sub("", name)
        code = address.get("ISO3166-2-lvl4") or ""
        region = code[3:] if code.startswith("US-") else None
    else:
        region = address.get("country")
    return f"{name}, {region}" if region and region != name else name


def reverse(cell: str) -> dict | None:
    """{"label", "name"} (short label, Nominatim's full name) for a start cell, None when there is no place there.
    Waits its turn. Raises HTTPError or another OSError when the request fails, ValueError, KeyError or TypeError when
    the answer cannot be read."""
    with _turn():
        raw = _fetch_reverse(cell)
    if not isinstance(raw, dict):
        raise TypeError("the answer is not an object")
    if raw.get("error"):  # "Unable to geocode": nothing there, such as open sea
        return None
    label = place_label(raw.get("address") or {})
    return {"label": label, "name": raw.get("display_name") or label} if label else None


@router.get("/api/geocode")
def geocode(q: str = ""):
    if not q.strip():
        raise ValueError("Type coordinates or a place name.")
    ll = parse_coordinates(q)
    if ll is not None:
        lat, lon = ll
        return {
            "results": [{"name": f"{lat:.5f}, {lon:.5f}", "lat": lat, "lon": lon, "bbox": None, "kind": "coordinates"}]
        }
    return {"results": search_places(q.strip())}
