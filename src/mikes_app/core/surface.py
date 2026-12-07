"""The surface under each stretch of a GPS track, from OpenStreetMap ways: road, trail or dirt.

Classes of ways (``classify``):

- road: motor roads (not motorways), pedestrian streets, sidewalks and crossings, untagged cycleways, and any way
  tagged with a paved surface (a paved or grade1 track too)
- trail: path, footway and bridleway with a natural or untagged surface
- dirt: tracks, roads tagged unpaved, and paths of graded gravel (gravel, fine_gravel, compacted); dirt counts as
  trail wherever a model or plan reads a surface
- steps: neutral, matching whichever class surrounds them

Matching (``match``): an anchor every ANCHOR_M of recorded distance; at each, the distance to the nearest piece
(ways are cut into pieces of at most PIECE_M) of each class; then the most likely sequence of four states (road,
trail, dirt, off) by Viterbi, each anchor costing (d / SIGMA_M)^2 / 2 for its distance d to that class (capped at
CAP_M), off costing what a way OFF_M away would, and each change of state SWITCH. Anchors outside the map data
are UNCOVERED. Each sample takes the label of the last anchor at or before it.
"""

import numpy as np
from scipy.spatial import cKDTree

VERSION = 2  # of classify, match and fill_gaps together: labels stored under another version are recomputed

ROAD, TRAIL, DIRT, OFF, UNCOVERED = range(5)  # labels
STEPS = 3  # a way class only: steps take their surroundings' label
NAMES = ("road", "trail", "dirt", "off", "uncovered")

PIECE_M = 20.0
ANCHOR_M = 5.0
SIGMA_M = 10.0
CAP_M = 40.0
OFF_M = 25.0
SWITCH = 8.0
FILL_M = 2000.0  # a gap in the labels up to this long between two stretches of one surface counts as that surface
K = 8  # nearest pieces examined per anchor and class
REACH_M = CAP_M + PIECE_M / 2 + 5.0  # a piece nearer than CAP_M has its midpoint within this
EARTH_R = 6371000.0
M_PER_DEG = EARTH_R * np.pi / 180

MOTOR = frozenset({"trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link", "tertiary",
                   "tertiary_link", "unclassified", "residential", "service", "living_street", "road",
                   "pedestrian", "busway"})  # fmt: skip
FOOT = frozenset({"path", "footway", "bridleway", "cycleway"})
PAVED = frozenset({"asphalt", "concrete", "concrete:plates", "concrete:lanes", "paved", "paving_stones", "sett",
                   "bricks", "cobblestone", "metal", "unhewn_cobblestone", "chipseal", "rubber", "tartan",
                   "artificial_turf", "acrylic"})  # fmt: skip
GRADED = frozenset({"gravel", "fine_gravel", "compacted"})
UNPAVED = frozenset({"unpaved", "gravel", "fine_gravel", "compacted", "dirt", "earth", "ground", "grass", "mud",
                     "sand", "pebblestone", "rock", "woodchips", "stone", "roots", "grass_paver", "wood"})  # fmt: skip


def classify(tags: dict) -> int | None:
    """A way's class (ROAD, TRAIL, DIRT or STEPS) from its OSM tags; None for one a run does not use (motorways,
    ways under construction, platforms, ...)."""
    hw = tags.get("highway")
    surface = (tags.get("surface") or "").split(";")[0]
    if hw == "steps":
        return STEPS
    if hw in MOTOR:
        return DIRT if surface in UNPAVED else ROAD
    if hw == "track":
        paved = surface in PAVED or (tags.get("tracktype") == "grade1" and surface not in UNPAVED)
        return ROAD if paved else DIRT
    if hw in FOOT:
        if {tags.get("footway"), tags.get("path")} & {"sidewalk", "crossing"} or surface in PAVED:
            return ROAD
        if surface in GRADED:
            return DIRT
        if surface in UNPAVED:
            return TRAIL
        return ROAD if hw == "cycleway" else TRAIL  # untagged: a footpath, but a cycleway is usually paved
    return None


def pieces_of(elements) -> dict[str, np.ndarray]:
    """The classified ways of an Overpass answer (``out body`` with their nodes, or with ``geometry``) cut into
    pieces of at most PIECE_M: {"lat1", "lon1", "lat2", "lon2", "cls"}."""
    nodes, ways = {}, {}
    for e in elements:
        if e.get("type") == "node" and "lat" in e:
            nodes[e["id"]] = (e["lat"], e["lon"])
        elif e.get("type") == "way":
            ways[e["id"]] = e  # ways repeated in an answer are the same way
    a, b, c = [], [], []
    for w in ways.values():
        cls = classify(w.get("tags") or {})
        if cls is None:
            continue
        if w.get("geometry"):
            pts = [(g["lat"], g["lon"]) for g in w["geometry"] if g]
        else:
            pts = [nodes[n] for n in w.get("nodes", ()) if n in nodes]
        if len(pts) < 2:
            continue
        p = np.asarray(pts, float)
        a.append(p[:-1])
        b.append(p[1:])
        c.append(np.full(len(p) - 1, cls, np.int8))
    if not a:
        return empty_pieces()
    return cut(np.concatenate(a), np.concatenate(b), np.concatenate(c))


def empty_pieces() -> dict[str, np.ndarray]:
    z = np.zeros(0)
    return {"lat1": z, "lon1": z, "lat2": z, "lon2": z, "cls": np.zeros(0, np.int8)}


def cut(a, b, cls) -> dict[str, np.ndarray]:
    """Segments from points a to b ((n, 2) lat, lon) cut into equal pieces of at most PIECE_M."""
    length = np.hypot((b[:, 0] - a[:, 0]) * M_PER_DEG, (b[:, 1] - a[:, 1]) * M_PER_DEG * np.cos(np.radians(a[:, 0])))
    n = np.maximum(1, np.ceil(length / PIECE_M).astype(int))
    rep = np.repeat(np.arange(len(a)), n)
    k = np.arange(len(rep)) - np.repeat(np.cumsum(n) - n, n)
    f0, f1 = (k / n[rep])[:, None], ((k + 1) / n[rep])[:, None]
    p, q = a[rep] + (b[rep] - a[rep]) * f0, a[rep] + (b[rep] - a[rep]) * f1
    return {"lat1": p[:, 0], "lon1": p[:, 1], "lat2": q[:, 0], "lon2": q[:, 1], "cls": np.asarray(cls, np.int8)[rep]}


def _xyz(lat, lon):
    la, lo = np.radians(lat), np.radians(lon)
    return np.c_[EARTH_R * np.cos(la) * np.cos(lo), EARTH_R * np.cos(la) * np.sin(lo), EARTH_R * np.sin(la)]


class Index:
    """Pieces by class, for the distance from points to the nearest piece of each."""

    def __init__(self, pieces: dict[str, np.ndarray]):
        self.a = np.c_[pieces["lat1"], pieces["lon1"]]
        self.b = np.c_[pieces["lat2"], pieces["lon2"]]
        mid = _xyz((self.a[:, 0] + self.b[:, 0]) / 2, (self.a[:, 1] + self.b[:, 1]) / 2)
        self.by_class = {}
        for c in (ROAD, TRAIL, DIRT, STEPS):
            ix = np.flatnonzero(pieces["cls"] == c)
            self.by_class[c] = (ix, cKDTree(mid[ix]) if len(ix) else None)

    def distance(self, lat, lon, cls) -> np.ndarray:
        """Distance (m) from each point to the nearest piece of class ``cls``; inf beyond about REACH_M."""
        ix, tree = self.by_class[cls]
        if tree is None:
            return np.full(len(lat), np.inf)
        dd, ii = tree.query(_xyz(lat, lon), k=min(K, len(ix)), distance_upper_bound=REACH_M)
        dd, ii = dd.reshape(len(lat), -1), ii.reshape(len(lat), -1)
        ok = np.isfinite(dd)
        j = ix[np.where(ok, ii, 0)]
        A, B = self.a[j], self.b[j]  # (n, k, 2)
        kx = M_PER_DEG * np.cos(np.radians(lat))[:, None]
        ax, ay = (A[..., 1] - lon[:, None]) * kx, (A[..., 0] - lat[:, None]) * M_PER_DEG
        dx, dy = (B[..., 1] - A[..., 1]) * kx, (B[..., 0] - A[..., 0]) * M_PER_DEG
        L2 = dx * dx + dy * dy
        t = np.clip(-(ax * dx + ay * dy) / np.where(L2 > 0, L2, 1.0), 0.0, 1.0)
        d = np.where(ok, np.hypot(ax + t * dx, ay + t * dy), np.inf)
        return d.min(axis=1)


def anchors(lat, lon, dist) -> np.ndarray:
    """Indices of the samples with a position, one every ANCHOR_M of recorded distance (``dist``, m, cumulative;
    NaN where missing)."""
    with np.errstate(invalid="ignore"):
        ok = np.flatnonzero(np.isfinite(lat) & np.isfinite(lon) & ((lat != 0) | (lon != 0)))
    if not len(ok):
        return ok
    d = np.maximum.accumulate(np.nan_to_num(np.asarray(dist, float)[ok], nan=0.0))
    keep = np.r_[True, np.diff(np.floor(d / ANCHOR_M)) > 0]
    return ok[keep]


def viterbi(E: np.ndarray, switch: float) -> np.ndarray:
    """The state per row minimizing the summed costs E (n, m) plus ``switch`` per change of state."""
    n, m = E.shape
    if not n:
        return np.zeros(0, np.int8)
    rows = E.tolist()
    cost = list(rows[0])
    states = range(m)
    back = []
    for i in range(1, n):
        best = min(states, key=cost.__getitem__)
        move = cost[best] + switch
        e = rows[i]
        new, bk = [0.0] * m, [0] * m
        for s in states:
            if cost[s] <= move:
                new[s], bk[s] = cost[s] + e[s], s
            else:
                new[s], bk[s] = move + e[s], best
        cost = new
        back.append(bk)
    path = np.empty(n, np.int8)
    s = min(states, key=cost.__getitem__)
    path[-1] = s
    for i in range(n - 1, 0, -1):
        s = back[i - 1][s]
        path[i - 1] = s
    return path


def match(lat, lon, dist, index: Index, covered) -> np.ndarray | None:
    """Label per sample (ROAD, TRAIL, DIRT, OFF or UNCOVERED) of a track: positions in degrees (NaN where none),
    ``dist`` its cumulative distance (m); ``covered(lat, lon)`` says which points the map data covers. None for a
    track without positions."""
    lat, lon = np.asarray(lat, float), np.asarray(lon, float)
    an = anchors(lat, lon, dist)
    if not len(an):
        return None
    la, lo = lat[an], lon[an]
    D = np.column_stack([index.distance(la, lo, c) for c in (ROAD, TRAIL, DIRT, STEPS)])
    near = np.minimum(D[:, :3], D[:, 3:4])  # steps count as any class
    E = 0.5 * (np.minimum(near, CAP_M) / SIGMA_M) ** 2
    E = np.c_[E, np.full(len(an), 0.5 * (OFF_M / SIGMA_M) ** 2)]
    cov = np.asarray(covered(la, lo), bool)
    E[~cov] = 0.0
    path = viterbi(E, SWITCH)
    path[~cov] = UNCOVERED
    k = np.clip(np.searchsorted(an, np.arange(len(lat)), "right") - 1, 0, len(an) - 1)
    return path[k]


def fill_gaps(labels, dist) -> np.ndarray:
    """``labels`` with each gap (OFF or UNCOVERED samples in a row) at most FILL_M long, between two stretches of
    one surface, given that surface: ROAD between roads, TRAIL between trail or dirt. A road mapped a little off its
    line, or a tile not yet downloaded, then does not break a stretch. Other gaps are left for the caller's own
    surface."""
    labels = np.asarray(labels, np.int8)
    dist = np.asarray(dist, float)
    out = labels.copy()
    gap = np.r_[False, labels >= OFF, False]
    starts, ends = np.flatnonzero(np.diff(gap.astype(int)) == 1), np.flatnonzero(np.diff(gap.astype(int)) == -1)
    for i0, i1 in zip(starts, ends):  # samples i0 .. i1 - 1
        if i0 == 0 or i1 == len(labels) or dist[i1] - dist[i0 - 1] > FILL_M:
            continue
        a, b = labels[i0 - 1], labels[i1]
        if a == ROAD and b == ROAD:
            out[i0:i1] = ROAD
        elif a in (TRAIL, DIRT) and b in (TRAIL, DIRT):
            out[i0:i1] = TRAIL
    return out


def own_of(labels, dist) -> int:
    """ROAD or TRAIL: the surface of most of the labelled distance (dirt counting as trail), road on a tie."""
    labels, seg = np.asarray(labels)[:-1], np.diff(np.asarray(dist, float))
    known = labels < OFF
    return ROAD if seg[known & (labels == ROAD)].sum() >= seg[known].sum() / 2 else TRAIL


def band(labels, counted, at, own) -> list[list]:
    """[[from, to, "road" | "trail" | "dirt", assumed], ...] at positions ``at`` (ascending): the map's labels
    where it has them, and each gap as it counts, ``counted``'s filled surface or else ``own``, with assumed true."""
    labels, counted, at = np.asarray(labels), np.asarray(counted), np.asarray(at, float)
    if not len(at):
        return []
    shown = np.where(counted < OFF, counted, own).astype(int)
    runs = runs_of(shown * 2 + (labels >= OFF), at)
    ends = [r[0] for r in runs[1:]] + [float(at[-1])]
    return [[a, b, NAMES[k // 2], bool(k % 2)] for (a, k), b in zip(runs, ends) if b > a]


def runs_of(values, at) -> list[list]:
    """[[at, value], ...] where ``values`` (per sample, at positions ``at``) changes, the first sample included."""
    values = np.asarray(values)
    if not len(values):
        return []
    i = np.flatnonzero(np.r_[True, values[1:] != values[:-1]])
    return [[float(at[j]), int(values[j])] for j in i]


def expand(stretches, at) -> np.ndarray:
    """Per position ``at``, the value of the last stretch ([[start, value], ...], as ``runs_of`` gives) starting at
    or before it; positions before the first take the first's."""
    starts = np.array([s for s, _ in stretches], float)
    vals = np.array([v for _, v in stretches], np.int8)
    k = np.clip(np.searchsorted(starts, np.asarray(at, float), "right") - 1, 0, len(vals) - 1)
    return vals[k]
