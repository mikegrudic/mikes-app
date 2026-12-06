"""Planning a route as a vertmaxxer search scored it: the plan's flat-equivalent distance and time must agree with
``Route.flat_mi`` and the search's budget. Curves are as the app hands them to the search and to the as-searched plan
(``for_search``)."""

import numpy as np
import pytest

from mikes_app.core.curves import GradeCurve, for_search
from mikes_app.core.gpx import Track
from mikes_app.core.pacing import M_TO_MI, PlanSettings, Searched, plan

vm = pytest.importorskip("vertmaxxer")
from vertmaxxer import core

RTOL = 1e-3  # the acceptance tolerance; the agreement reached is far tighter (asserted separately below)
GAP_MIN_PER_MI = 11.5
PACE_MIN_PER_MI = 13.0


def wobbly(k, seed):
    """A curve on -30..30 % with k draws (none for k = 0)."""
    g = np.arange(-30.0, 31.0)
    f = 1.0 + 0.03 * g + 0.0012 * g**2
    rng = np.random.default_rng(seed)
    draws = f * (1.0 + np.outer(rng.normal(0, 0.04, k), g / 30.0) + rng.normal(0, 0.01, (k, 1))) if k else None
    return for_search(GradeCurve(grade=g, f=f, draws=draws, name=f"wobbly{k}"))


def rough_loop(n=1500, seed=1, road=None):
    """A ~9 km loop whose elevation is a rough random walk (grades well past ±30 %), with a road stretch and a
    repeated point."""
    rng = np.random.default_rng(seed)
    th = np.linspace(0, 2 * np.pi, n)
    lat = 42.0 + 0.012 * np.sin(th) + 1e-5 * rng.normal(size=n)
    lon = -74.0 + 0.016 * (np.cos(th) - 1) + 1e-5 * rng.normal(size=n)
    lat[-1], lon[-1] = lat[0], lon[0]
    z = 500 + 150 * np.sin(2 * th) + np.cumsum(rng.normal(0, 1.5, n))
    lat[700], lon[700], z[700] = lat[699], lon[699], z[699]  # a repeat, as at a junction
    if road is None:
        road = (th > 1.0) & (th < 2.5) | (th > 4.0) & (th < 4.4)
    return lat, lon, z, np.asarray(road, bool)


def route_and_plan_inputs(tmp_path, road_curve, trail_curve, road=None):
    lat, lon, z, street = rough_loop(road=road)
    tables = []
    for name, c in (("road", road_curve), ("trail", trail_curve)):
        p = tmp_path / f"{name}.dat"
        c.save(p)
        tables.append(core.gap_table(str(p)))
    dist = np.r_[0, np.cumsum(core._haversine(lat[:-1], lon[:-1], lat[1:], lon[1:]))]
    r = vm.Route(lat=lat, lon=lon, z=z, z_raw=z, dist=dist, legs=[], shape="loop", details="", proven=True,
                 street=street, gap_tables=tuple(tables))  # fmt: skip
    track = Track(lat=lat, lon=lon, ele=z + 7.0, time=np.full(len(lat), np.nan))  # the GPX's own elevation differs
    return r, track, Searched(elevation=z, road=street)


def rel(a, b):
    return abs(a - b) / abs(b)


@pytest.mark.parametrize("reverse", [False, True])
def test_gap_target_reproduces_flat_mi_and_the_budget(tmp_path, reverse):
    road, trail = GradeCurve.load("strava"), wobbly(0, 0)
    r, track, searched = route_and_plan_inputs(tmp_path, road, trail)
    gap_s_per_m = GAP_MIN_PER_MI * 60 * M_TO_MI
    p = plan(track, (road, trail), PlanSettings(target=("gap", gap_s_per_m), reverse=reverse), searched=searched)
    flat_mi = r.flat_mi(reverse)
    assert rel(p.flat_m * M_TO_MI, flat_mi) < RTOL
    assert rel(p.time_s, flat_mi * GAP_MIN_PER_MI * 60) < RTOL
    # the agreement is to rounding, not just within the acceptance tolerance
    assert rel(p.flat_m * M_TO_MI, flat_mi) < 1e-9 and rel(p.time_s, flat_mi * GAP_MIN_PER_MI * 60) < 1e-9
    assert p.elapsed_s[-1] == pytest.approx(p.time_s, rel=1e-12)
    assert len(p.profile.distance) == len(track.lat) - 1  # the repeated point is dropped


def test_elevation_is_the_searchs_unsmoothed(tmp_path):
    road, trail = GradeCurve.load("strava"), wobbly(0, 0)
    _, track, searched = route_and_plan_inputs(tmp_path, road, trail)
    keep = np.r_[True, (np.diff(track.lat) != 0) | (np.diff(track.lon) != 0)]
    p = plan(track, (road, trail), PlanSettings(smoothing_m=500.0), searched=searched)
    assert np.array_equal(p.profile.elevation, searched.elevation[keep])
    p = plan(track, (road, trail), PlanSettings(smoothing_m=500.0, reverse=True), searched=searched)
    assert np.array_equal(p.profile.elevation, searched.elevation[::-1][keep[::-1]])


def test_mixed_surfaces_use_each_curve(tmp_path):
    """Road and trail curves that differ a lot: getting the surface of any segment wrong shows."""
    road = for_search(GradeCurve(grade=np.array([-30.0, 0.0, 30.0]), f=np.array([1.6, 1.0, 2.2])))
    trail = for_search(GradeCurve(grade=np.array([-30.0, 0.0, 30.0]), f=np.array([1.2, 1.4, 3.0])))
    r, track, searched = route_and_plan_inputs(tmp_path, road, trail)
    assert 0.2 < searched.road.mean() < 0.6
    for reverse in (False, True):
        p = plan(track, (road, trail), PlanSettings(reverse=reverse), searched=searched)
        assert rel(p.flat_m * M_TO_MI, r.flat_mi(reverse)) < 1e-9
    # one curve for both surfaces is the same as a pair of the same curve
    p1 = plan(track, road, PlanSettings(), searched=searched)
    p2 = plan(track, (road, road), PlanSettings(), searched=searched)
    assert p1.flat_m == p2.flat_m


def test_pace_target(tmp_path):
    road, trail = GradeCurve.load("strava"), wobbly(0, 0)
    r, track, searched = route_and_plan_inputs(tmp_path, road, trail)
    pace = PACE_MIN_PER_MI * 60 * M_TO_MI
    p = plan(track, (road, trail), PlanSettings(target=("pace", pace)), searched=searched)
    assert rel(p.time_s, r.distance_mi * PACE_MIN_PER_MI * 60) < 1e-9
    assert rel(p.distance_m, float(r.dist[-1])) < 1e-12


def test_planned_gap_pace_is_flat_without_fatigue(tmp_path):
    road, trail = GradeCurve.load("strava"), wobbly(0, 0)
    _, track, searched = route_and_plan_inputs(tmp_path, road, trail)
    p = plan(track, (road, trail), PlanSettings(target=("time", 3 * 3600.0)), searched=searched)
    np.testing.assert_allclose(p.gap_pace_s_per_m, p.avg_gap_s_per_m, rtol=1e-9)


def manual_flats(r, road_f, trail_f):
    """Flat-equivalent metres by vertmaxxer's formula, for factor functions of grade."""
    ds = core._haversine(r.lat[:-1], r.lon[:-1], r.lat[1:], r.lon[1:])
    g = 100 * np.diff(r.z) / np.maximum(ds, 1e-6)
    return float(np.sum(ds * np.where(r.street[:-1], road_f(g), trail_f(g))))


def table(c, f):
    return GradeCurve(grade=c.grade, f=f, past_ends="linear")


def test_intervals_pair_the_draws_by_index(tmp_path):
    road, trail = wobbly(40, 1), wobbly(60, 2)
    r, track, searched = route_and_plan_inputs(tmp_path, road, trail)
    p = plan(track, (road, trail), PlanSettings(target=("gap", 600 * M_TO_MI)), searched=searched)
    assert p.n_draws == 40  # the shorter set
    flats = np.array([manual_flats(r, table(road, road.draws[k]), table(trail, trail.draws[k])) for k in range(40)])
    lo, hi = np.quantile(flats, [0.16, 0.84])
    assert p.flat_ci == pytest.approx((lo, hi), rel=1e-9)
    assert p.time_ci == pytest.approx((lo * 600 * M_TO_MI, hi * 600 * M_TO_MI), rel=1e-9)
    assert p.elapsed_lo is not None and p.elapsed_lo[-1] < p.time_s < p.elapsed_hi[-1]


def test_a_curve_without_draws_adds_no_spread(tmp_path):
    road, trail = wobbly(0, 0), wobbly(60, 2)
    # all road: the trail draws have nothing to act on
    _, track, searched = route_and_plan_inputs(tmp_path, road, trail, road=np.ones(1500, bool))
    p = plan(track, (road, trail), PlanSettings(target=("gap", 600 * M_TO_MI)), searched=searched)
    assert p.n_draws == 60
    assert p.flat_ci[0] == pytest.approx(p.flat_ci[1], rel=1e-12) == pytest.approx(p.flat_m, rel=1e-12)
    # mixed: only the trail segments spread
    r, track, searched = route_and_plan_inputs(tmp_path, road, trail)
    p = plan(track, (road, trail), PlanSettings(target=("gap", 600 * M_TO_MI)), searched=searched)
    flats = np.array([manual_flats(r, road, table(trail, trail.draws[k])) for k in range(60)])
    assert p.flat_ci == pytest.approx(tuple(np.quantile(flats, [0.16, 0.84])), rel=1e-9)


def test_no_draws_no_intervals(tmp_path):
    road, trail = wobbly(0, 0), GradeCurve.load("strava")
    _, track, searched = route_and_plan_inputs(tmp_path, road, trail)
    p = plan(track, (road, trail), PlanSettings(), searched=searched)
    assert p.n_draws == 0 and p.time_ci is None and p.elapsed_lo is None


def test_a_pair_needs_the_surfaces(tmp_path):
    road, trail = wobbly(0, 0), GradeCurve.load("strava")
    _, track, _ = route_and_plan_inputs(tmp_path, road, trail)
    with pytest.raises(ValueError, match="surfaces"):
        plan(track, (road, trail), PlanSettings())
