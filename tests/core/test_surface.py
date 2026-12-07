"""Road and trail from OpenStreetMap ways: the classification of tags, and the matcher on made-up ways."""

import numpy as np
import pytest

from mikes_app.core import surface as S

LAT0, LON0 = 44.0, -110.0
M_LAT = 1 / S.M_PER_DEG  # degrees per metre north
M_LON = M_LAT / np.cos(np.radians(LAT0))


def at(x, y):
    """(lat, lon) of a point x m east and y m north of the origin."""
    return LAT0 + y * M_LAT, LON0 + x * M_LON


@pytest.mark.parametrize(
    "tags, cls",
    [
        ({"highway": "residential"}, S.ROAD),
        ({"highway": "secondary", "surface": "asphalt"}, S.ROAD),
        ({"highway": "service", "surface": "gravel"}, S.DIRT),  # an unpaved road
        ({"highway": "unclassified", "surface": "dirt"}, S.DIRT),
        ({"highway": "track"}, S.DIRT),
        ({"highway": "track", "tracktype": "grade1"}, S.ROAD),
        ({"highway": "track", "tracktype": "grade1", "surface": "dirt"}, S.DIRT),
        ({"highway": "track", "surface": "concrete"}, S.ROAD),
        ({"highway": "path"}, S.TRAIL),
        ({"highway": "path", "surface": "ground"}, S.TRAIL),
        ({"highway": "footway", "surface": "dirt;grass"}, S.TRAIL),  # the first of several values
        ({"highway": "bridleway"}, S.TRAIL),
        ({"highway": "path", "surface": "fine_gravel"}, S.DIRT),
        ({"highway": "footway", "surface": "compacted"}, S.DIRT),
        ({"highway": "path", "surface": "asphalt"}, S.ROAD),
        ({"highway": "footway", "surface": "paving_stones"}, S.ROAD),
        ({"highway": "footway", "footway": "sidewalk"}, S.ROAD),
        ({"highway": "footway", "footway": "crossing", "surface": "ground"}, S.ROAD),
        ({"highway": "path", "path": "sidewalk"}, S.ROAD),
        ({"highway": "cycleway"}, S.ROAD),  # untagged cycleways are mostly paved
        ({"highway": "cycleway", "surface": "dirt"}, S.TRAIL),
        ({"highway": "pedestrian"}, S.ROAD),
        ({"highway": "steps"}, S.STEPS),
        ({"highway": "motorway"}, None),
        ({"highway": "construction"}, None),
        ({"highway": "platform"}, None),
        ({"building": "yes"}, None),
    ],
)
def test_classify(tags, cls):
    assert S.classify(tags) == cls


def ways(*specs):
    """An Overpass answer (out body with nodes) of ways given as (tags, [(x, y), ...]) in metres."""
    elements, nid = [], 0
    for wid, (tags, pts) in enumerate(specs):
        ids = []
        for x, y in pts:
            nid += 1
            la, lo = at(x, y)
            elements.append({"type": "node", "id": nid, "lat": la, "lon": lo})
            ids.append(nid)
        elements.append({"type": "way", "id": 1000 + wid, "nodes": ids, "tags": tags})
    return elements


def track(*legs, step=3.0, wobble=3.0, seed=0):
    """A recorded track along straight legs [(x0, y0), (x1, y1), ...] in metres, a sample every ``step`` m with GPS
    noise of sd ``wobble``: (lat, lon, distance)."""
    rng = np.random.default_rng(seed)
    pts = np.asarray(legs, float)
    seg = np.hypot(*np.diff(pts, axis=0).T)
    d = np.arange(0, seg.sum(), step)
    x = np.interp(d, np.r_[0, np.cumsum(seg)], pts[:, 0]) + rng.normal(0, wobble, len(d))
    y = np.interp(d, np.r_[0, np.cumsum(seg)], pts[:, 1]) + rng.normal(0, wobble, len(d))
    la, lo = at(x, y)
    return la, lo, d


def everywhere(lat, lon):
    return np.ones(len(lat), bool)


# A road west to east through the origin, a trail north from the junction there, steps further on, then a track.
MAP = ways(({"highway": "residential"}, [(-800, 0), (0, 0), (800, 0)]),
           ({"highway": "path"}, [(0, 0), (0, 600)]),
           ({"highway": "steps"}, [(0, 600), (0, 640)]),
           ({"highway": "path", "surface": "dirt"}, [(0, 640), (0, 900)]),
           ({"highway": "track"}, [(0, 900), (0, 1500)]))  # fmt: skip


def switches(lab, d):
    i = np.flatnonzero(lab[1:] != lab[:-1]) + 1
    return [(round(float(d[k])), int(lab[k - 1]), int(lab[k])) for k in i]


def test_pieces_are_classified_and_short():
    p = S.pieces_of(MAP)
    assert set(np.unique(p["cls"])) == {S.ROAD, S.TRAIL, S.STEPS, S.DIRT}
    L = np.hypot(
        (p["lat2"] - p["lat1"]) * S.M_PER_DEG, (p["lon2"] - p["lon1"]) * S.M_PER_DEG * np.cos(np.radians(LAT0))
    )
    assert L.max() <= S.PIECE_M + 1e-6
    assert L[p["cls"] == S.ROAD].sum() == pytest.approx(1600, rel=1e-3)
    unused = S.pieces_of(ways(({"highway": "motorway"}, [(0, 0), (100, 0)])))
    assert len(unused["cls"]) == 0


def test_switches_at_the_junctions_and_steps_take_their_neighbours_label():
    lat, lon, d = track((-500, 0), (0, 0), (0, 1400))
    lab = S.match(lat, lon, d, S.Index(S.pieces_of(MAP)), everywhere)
    sw = switches(lab, d)
    # road to trail at the junction 500 m in, trail to dirt where the track starts 900 m further: the steps between
    # the two paths change nothing
    assert [(a, b) for _, a, b in sw] == [(S.ROAD, S.TRAIL), (S.TRAIL, S.DIRT)]
    assert sw[0][0] == pytest.approx(500, abs=25) and sw[1][0] == pytest.approx(500 + 900, abs=25)
    on_steps = (d > 500 + 605) & (d < 500 + 635)
    assert np.all(lab[on_steps] == S.TRAIL)


def test_a_switch_needs_more_than_a_brief_pass_near_another_way():
    """Running along the road past the junction: the trail starting there pulls no anchor off the road."""
    lat, lon, d = track((-500, 0), (500, 0))
    lab = S.match(lat, lon, d, S.Index(S.pieces_of(MAP)), everywhere)
    assert np.all(lab == S.ROAD)


def test_off_every_way_and_outside_the_map():
    """Across country, 150 m from any way, is off; where the map data does not reach, uncovered."""
    lat, lon, d = track((-500, 0), (-500, 150), (-500, 600), (-500, 150), (-500, 0), (0, 0))
    lab = S.match(lat, lon, d, S.Index(S.pieces_of(MAP)), everywhere)
    far = (d > 250) & (d < 1100)
    assert np.all(lab[far] == S.OFF) and np.all(lab[d < 10] == S.ROAD) and np.all(lab[d > 1220] == S.ROAD)
    assert switches(lab, d)[0][0] == pytest.approx(S.OFF_M, abs=10)  # leaves the road about OFF_M from it

    def south_only(la, lo):
        return la < LAT0 + 300 * M_LAT

    lab = S.match(lat, lon, d, S.Index(S.pieces_of(MAP)), south_only)
    north = (d > 320) & (d < 880)  # more than 300 m north
    assert np.all(lab[north] == S.UNCOVERED) and np.all(lab[d < 10] == S.ROAD) and np.all(lab[d > 1220] == S.ROAD)


def test_no_positions_and_no_ways():
    nan = np.full(10, np.nan)
    assert S.match(nan, nan, np.arange(10.0), S.Index(S.pieces_of(MAP)), everywhere) is None
    lat, lon, d = track((0, 0), (0, 300))
    assert np.all(S.match(lat, lon, d, S.Index(S.empty_pieces()), everywhere) == S.OFF)


def test_anchors_every_few_metres_of_distance():
    lat, lon, d = track((0, 0), (0, 300), step=1.0)
    lat[:7] = np.nan  # no fix yet
    an = S.anchors(lat, lon, d)
    assert an[0] == 7 and np.all(np.diff(d[an])[1:] == S.ANCHOR_M)  # on the 5 m marks after the first fix


def test_stretches_round_trip():
    t = np.arange(0, 100.0, 2)
    lab = np.where(t < 30, S.ROAD, np.where(t < 70, S.TRAIL, S.ROAD)).astype(np.int8)
    st = S.runs_of(lab, t)
    assert st == [[0.0, S.ROAD], [30.0, S.TRAIL], [70.0, S.ROAD]]
    assert np.array_equal(S.expand(st, t), lab)
    assert np.array_equal(S.expand(st, [-5.0, 31.0, 500.0]), [S.ROAD, S.TRAIL, S.ROAD])


def test_viterbi_is_the_cheapest_path():
    rng = np.random.default_rng(1)
    E = rng.uniform(0, 3, (7, 3))
    best = S.viterbi(E, 2.0)

    def cost(p):
        return E[np.arange(len(p)), p].sum() + 2.0 * np.count_nonzero(np.diff(p))

    import itertools

    brute = min(itertools.product(range(3), repeat=7), key=lambda p: cost(np.array(p)))
    assert cost(best) == pytest.approx(cost(np.array(brute)))


def test_a_short_gap_between_two_stretches_of_one_surface_takes_it():
    R, T, D, O, U = S.ROAD, S.TRAIL, S.DIRT, S.OFF, S.UNCOVERED
    lab = np.array([R, R, O, U, R, T, O, D, D, R, O, T, O, O], np.int8)
    d = np.arange(len(lab)) * 100.0
    assert S.fill_gaps(lab, d).tolist() == [R, R, R, R, R, T, T, D, D, R, O, T, O, O]  # road-trail and the end stay
    far = np.arange(len(lab)) * 1100.0  # the same gaps, each longer than FILL_M
    assert S.fill_gaps(lab, far).tolist() == lab.tolist()


def test_the_band_shows_gaps_as_they_count():
    R, T, O = S.ROAD, S.TRAIL, S.OFF
    lab = np.array([R, R, O, R, T, O, O, T, O], np.int8)
    d = np.arange(len(lab)) * 100.0
    cnt = S.fill_gaps(lab, d)
    assert S.own_of(lab, d) == R  # three road steps, two trail
    assert S.band(lab, cnt, d, T) == [
        [0.0, 200.0, "road", False], [200.0, 300.0, "road", True], [300.0, 400.0, "road", False],
        [400.0, 500.0, "trail", False], [500.0, 700.0, "trail", True], [700.0, 800.0, "trail", False],
    ]  # the last sample, a gap at the end, counts as own (trail) but spans no distance
    assert S.band(lab, cnt, d, R)[-1] == [700.0, 800.0, "trail", False]
