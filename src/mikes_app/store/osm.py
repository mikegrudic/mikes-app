"""OpenStreetMap ways for surface labels: the Overpass answers vertmaxxer has cached, and tiles fetched for labels.

The map data lives in vertmaxxer's cache (``vertmaxxer.core.CACHE_DIR``: ~/.cache/vertmaxxer, or VERTMAXXER_CACHE),
in its format: ``osm_<key>.json`` an Overpass answer, ``osm_<key>.meta.json`` what it covers. Only answers that
include roads count. vertmaxxer's own cover circles, {"points", "radius", "roads", "way_ids"}; a tile fetched here
adds "bbox" [s, w, n, e] and "tile" [z, x, y], its "points" and "radius" being the tile's inscribed circle, which is
what vertmaxxer reads of it. Without vertmaxxer there is no map data, and nothing is labelled.

Tiles are the slippy-map tiles of zoom TILE_ZOOM, about 3.7 km square at 41° N: a request names a tile, not a
route, and every run in it reuses the answer. A tile with no ways is remembered in the profile's
``cache/surface-map/empty.json`` instead (vertmaxxer keeps no empty answers), and asked again after EMPTY_RETRY_DAYS.

Each answer's ways, classified and cut into pieces (``core.surface``), are kept in the profile's
``cache/surface-map/<name>.npz``, valid while the answer's size and mtime and the classifier's version are unchanged.
"""

import importlib.util
import io
import json
import os
import sys
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from mikes_app.core import surface as S
from mikes_app.store.fs import NotFound, read_json, write_bytes, write_json

TILE_ZOOM = 13
COVER_MARGIN_M = S.REACH_M + 5.0  # a point is covered when the map data reaches this far around it
EMPTY_RETRY_DAYS = 90
MAX_LOADED = 20_000_000  # pieces kept in memory across answers, about 700 MB
# What a tile asks for: vertmaxxer's trails and roads (its query with roads), and the motor ways it leaves out.
HIGHWAYS = ("path", "footway", "track", "bridleway", "steps", "cycleway", "residential", "unclassified", "tertiary",
            "secondary", "service", "living_street", "road", "primary", "primary_link", "trunk", "trunk_link",
            "pedestrian", "secondary_link", "tertiary_link")  # fmt: skip
OVERPASS_ENV = "MIKES_APP_OVERPASS"  # an Overpass interpreter URL in place of vertmaxxer's servers (tests)


class MapError(Exception):
    """Overpass could not be reached or refused a request."""


def cache_dir() -> Path | None:
    """vertmaxxer's cache directory; None without vertmaxxer (the finder extra). Where vertmaxxer.core is not
    loaded (the server, which leaves its solver to job processes), by its own rule."""
    core = sys.modules.get("vertmaxxer.core")
    if core is not None:
        return Path(core.CACHE_DIR)
    if importlib.util.find_spec("vertmaxxer") is None:
        return None
    return Path(os.environ.get("VERTMAXXER_CACHE", Path.home() / ".cache" / "vertmaxxer"))


def work_dir(root: Path, pid: str) -> Path:
    from mikes_app.store.activities import cache_dir as profile_cache

    return profile_cache(root, pid) / "surface-map"


# --- tiles --------------------------------------------------------------------------------------------------------


def tile_xy(lat, lon, z=TILE_ZOOM):
    """(x, y) arrays of the tiles holding the points."""
    n = 2**z
    lat = np.clip(np.asarray(lat, float), -85.05, 85.05)
    x = np.floor((np.asarray(lon, float) + 180.0) / 360.0 * n).astype(int)
    la = np.radians(lat)
    y = np.floor((1.0 - np.log(np.tan(la) + 1.0 / np.cos(la)) / np.pi) / 2.0 * n).astype(int)
    return np.clip(x, 0, n - 1), np.clip(y, 0, n - 1)


def tile_bbox(x: int, y: int, z=TILE_ZOOM) -> tuple[float, float, float, float]:
    """(south, west, north, east) in degrees."""
    n = 2**z

    def lat(yy):
        return float(np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * yy / n)))))

    return lat(y + 1), x / n * 360.0 - 180.0, lat(y), (x + 1) / n * 360.0 - 180.0


def tile_key(x, y) -> str:
    return f"{TILE_ZOOM}/{int(x)}/{int(y)}"


def _margin_deg(lat, m):
    dlat = m / S.M_PER_DEG
    return dlat, dlat / np.maximum(np.cos(np.radians(lat)), 0.01)


def tiles_around(lat, lon, margin_m=COVER_MARGIN_M) -> np.ndarray:
    """(n, 4) tile keys as integers x * 2^z + y: the tiles under the corners of each point's square of +-margin_m,
    which together hold everything within margin_m of it."""
    dlat, dlon = _margin_deg(lat, margin_m)
    out = []
    for sa, so in ((-1, -1), (-1, 1), (1, -1), (1, 1)):
        x, y = tile_xy(lat + sa * dlat, lon + so * dlon)
        out.append(x.astype(np.int64) * 2**TILE_ZOOM + y)
    return np.column_stack(out)


def _unpack(k) -> tuple[int, int]:
    return int(k) // 2**TILE_ZOOM, int(k) % 2**TILE_ZOOM


def tile_query(x: int, y: int) -> str:
    s, w, n, e = tile_bbox(x, y)
    return (f'[out:json][timeout:300];way["highway"~"^({"|".join(HIGHWAYS)})$"]({s:.7f},{w:.7f},{n:.7f},{e:.7f});'
            "(._;>;);out body;")  # fmt: skip


def overpass(query: str) -> dict:
    """An Overpass answer through vertmaxxer (its servers, retries and cache); MapError on failure."""
    from vertmaxxer import core

    urls = core.OVERPASS_URLS
    if os.environ.get(OVERPASS_ENV):
        core.OVERPASS_URLS = [os.environ[OVERPASS_ENV]]
    try:
        return core._overpass(query, "osm")
    except core.VertmaxxerError as e:
        raise MapError(str(e)) from None
    finally:
        core.OVERPASS_URLS = urls


def _hav(la1, lo1, la2, lo2):
    la1, lo1, la2, lo2 = (np.radians(v) for v in (la1, lo1, la2, lo2))
    h = np.sin((la2 - la1) / 2) ** 2 + np.cos(la1) * np.cos(la2) * np.sin((lo2 - lo1) / 2) ** 2
    return 2 * S.EARTH_R * np.arcsin(np.sqrt(np.minimum(h, 1.0)))


# --- sources ------------------------------------------------------------------------------------------------------


@dataclass(eq=False)
class Source:
    """One cached Overpass answer that includes roads: its cover circles (lat, lon, radius m), or a tile's box."""

    name: str  # osm_<key>
    size: int
    mtime_ns: int
    circles: np.ndarray | None = None  # (k, 3)
    tile: int | None = None  # x * 2^z + y

    @property
    def box(self) -> tuple[float, float, float, float]:
        if self.tile is not None:
            return tile_bbox(*_unpack(self.tile))
        c = self.circles
        dlat, dlon = _margin_deg(c[:, 0], c[:, 2])
        return (float((c[:, 0] - dlat).min()), float((c[:, 1] - dlon).min()), float((c[:, 0] + dlat).max()),
                float((c[:, 1] + dlon).max()))  # fmt: skip

    def sig(self) -> list:
        return [self.name, self.size, self.mtime_ns]


def _overlaps(a, b) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _grown(box, m=COVER_MARGIN_M):
    dlat, dlon = _margin_deg((box[0] + box[2]) / 2, m)
    return box[0] - dlat, box[1] - dlon, box[2] + dlat, box[3] + dlon


def scan(cache: Path | None) -> list[Source]:
    """The answers in vertmaxxer's cache that include roads, with what each covers."""
    out = []
    for meta in sorted(cache.glob("osm_*.meta.json")) if cache and cache.is_dir() else []:
        name = meta.name.removesuffix(".meta.json")
        try:
            m = json.loads(meta.read_text())
            st = (cache / f"{name}.json").stat()
            if not m.get("roads"):
                continue
            tile = m.get("tile")
            if tile and int(tile[0]) == TILE_ZOOM:
                out.append(Source(name, st.st_size, st.st_mtime_ns, tile=int(tile[1]) * 2**TILE_ZOOM + int(tile[2])))
                continue
            pts = np.asarray(m["points"], float).reshape(-1, 2)
            r = float(m["radius"])
            out.append(Source(name, st.st_size, st.st_mtime_ns, circles=np.c_[pts, np.full(len(pts), r)]))
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            continue
    return out


class MapData:
    """The map data on this machine for one profile's labels: what covers where, and the classified pieces."""

    def __init__(self, cache: Path | None, work: Path):
        self.cache, self.work = cache, Path(work)
        self._pieces: OrderedDict[str, dict] = OrderedDict()
        self.rescan()

    @classmethod
    def for_profile(cls, root: Path, pid: str) -> "MapData | None":
        """None without vertmaxxer."""
        cache = cache_dir()
        return None if cache is None else cls(cache, work_dir(root, pid))

    def rescan(self) -> None:
        self.sources = scan(self.cache)
        self.boxes = [s.box for s in self.sources]
        circ = [s.circles for s in self.sources if s.circles is not None]
        self.circles = np.concatenate(circ) if circ else np.zeros((0, 3))
        self.empty = self._read_empty()
        self.tiles = {s.tile for s in self.sources if s.tile is not None} | set(self.empty)

    # empty tiles

    def _empty_path(self) -> Path:
        return self.work / "empty.json"

    def _read_empty(self) -> dict[int, str]:
        try:
            d = read_json(self._empty_path())
        except (NotFound, ValueError):
            return {}
        today = date.today()
        out = {}
        for k, when in d.items() if isinstance(d, dict) else ():
            try:
                if (today - date.fromisoformat(when)).days < EMPTY_RETRY_DAYS:
                    out[int(k)] = when
            except (TypeError, ValueError):
                continue
        return out

    def _save_empty(self, tile: int) -> None:
        self.empty[tile] = date.today().isoformat()
        write_json(self._empty_path(), {str(k): v for k, v in self.empty.items()})

    # coverage

    def relevant(self, box) -> list[Source]:
        """The sources whose cover reaches within COVER_MARGIN_M of ``box`` (s, w, n, e): those that can hold a way
        near a point in it."""
        box = _grown(box)
        return [s for s, b in zip(self.sources, self.boxes) if _overlaps(b, box)]

    def signature(self, box) -> list:
        """What the map data around ``box`` is made of: changes whenever an answer covering it does."""
        near = _grown(box)
        tiles = sorted(tile_key(*_unpack(k)) for k in self.empty if _overlaps(tile_bbox(*_unpack(k)), near))
        return sorted(s.sig() for s in self.relevant(box)) + [["empty", t] for t in tiles]

    def covered(self, lat, lon) -> np.ndarray:
        """Which points the map data covers: inside a cover circle by at least COVER_MARGIN_M, or with every tile
        within COVER_MARGIN_M of them fetched."""
        lat, lon = np.asarray(lat, float), np.asarray(lon, float)
        out = np.zeros(len(lat), bool)
        c = self.circles
        if len(c) and len(lat):
            box = (lat.min(), lon.min(), lat.max(), lon.max())
            dlat, dlon = _margin_deg(c[:, 0], c[:, 2])
            near = (c[:, 0] + dlat >= box[0]) & (c[:, 0] - dlat <= box[2]) & (c[:, 1] + dlon >= box[1]) & (
                c[:, 1] - dlon <= box[3])  # fmt: skip
            for la, lo, r in c[near]:
                out |= _hav(la, lo, lat, lon) <= r - COVER_MARGIN_M
        if self.tiles and not out.all():
            k = tiles_around(lat[~out], lon[~out])
            got = np.isin(k, np.fromiter(self.tiles, np.int64, len(self.tiles)))
            out[~out] = got.all(axis=1)
        return out

    def needed(self, lat, lon) -> list[str]:
        """Keys of the tiles not fetched yet under the points the map data does not cover."""
        lat, lon = np.asarray(lat, float), np.asarray(lon, float)
        miss = ~self.covered(lat, lon)
        if not miss.any():
            return []
        k = np.unique(tiles_around(lat[miss], lon[miss]))
        return [tile_key(*_unpack(t)) for t in k if int(t) not in self.tiles]

    # pieces

    def _load(self, src: Source) -> dict:
        if src.name in self._pieces:
            self._pieces.move_to_end(src.name)
            return self._pieces[src.name]
        p = self.work / f"{src.name}.npz"
        key = np.array([src.size, src.mtime_ns, S.VERSION], np.int64)
        pcs = None
        try:
            with np.load(p) as z:
                if np.array_equal(z["_key"], key):
                    pcs = {k: z[k] for k in z.files if k != "_key"}
        except (OSError, KeyError, ValueError):
            pass
        if pcs is None:
            try:
                data = json.loads((self.cache / f"{src.name}.json").read_text())
                pcs = S.pieces_of(data.get("elements", ()))
            except (OSError, ValueError, AttributeError):
                pcs = S.empty_pieces()
            buf = io.BytesIO()
            np.savez(buf, _key=key, **pcs)
            write_bytes(p, buf.getvalue())
        self._pieces[src.name] = pcs
        while sum(len(v["cls"]) for v in self._pieces.values()) > MAX_LOADED and len(self._pieces) > 1:
            self._pieces.popitem(last=False)
        return pcs

    def index(self, box) -> S.Index:
        """The classified pieces of every source reaching into ``box``, those near it only."""
        dlat, dlon = _margin_deg((box[0] + box[2]) / 2, S.REACH_M + S.PIECE_M)
        lo_la, lo_lo, hi_la, hi_lo = box[0] - dlat, box[1] - dlon, box[2] + dlat, box[3] + dlon
        parts = []
        for src in self.relevant(box):
            p = self._load(src)
            mla, mlo = (p["lat1"] + p["lat2"]) / 2, (p["lon1"] + p["lon2"]) / 2
            k = (mla >= lo_la) & (mla <= hi_la) & (mlo >= lo_lo) & (mlo <= hi_lo)
            parts.append({n: v[k] for n, v in p.items()})
        if not parts:
            return S.Index(S.empty_pieces())
        return S.Index({n: np.concatenate([q[n] for q in parts]) for n in parts[0]})

    # fetching

    def fetch(self, key: str) -> int:
        """Download one tile (``tile_key``) from Overpass into vertmaxxer's cache: the number of ways in it. MapError
        when Overpass cannot answer."""
        z, x, y = (int(v) for v in key.split("/"))
        if z != TILE_ZOOM:
            raise ValueError(f"tile {key} is not of zoom {TILE_ZOOM}")
        from vertmaxxer import core

        q = tile_query(x, y)
        data = overpass(q)
        ways = sum(e.get("type") == "way" for e in data.get("elements", ()))
        packed = x * 2**TILE_ZOOM + y
        if not ways:
            self._save_empty(packed)
        else:
            s, w, n, e = tile_bbox(x, y)
            la, lo = (s + n) / 2, (w + e) / 2
            r = 0.999 * min(_hav(s, lo, n, lo), _hav(la, w, la, e)) / 2
            meta = {"points": [[la, lo]], "radius": float(r), "roads": True, "way_ids": [], "bbox": [s, w, n, e],
                    "tile": [z, x, y]}  # fmt: skip
            write_json(self.cache / f"osm_{core._key(q)}.meta.json", meta)
        self.rescan()
        return ways
