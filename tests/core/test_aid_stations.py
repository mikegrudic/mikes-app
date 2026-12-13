"""Aid stations: waypoints named as one, a stop at each passing, and how the stops enter the plan's time."""

import numpy as np
import pytest

from mikes_app.core import predict
from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import Track, Waypoint
from mikes_app.core.pacing import PlanSettings, Tap, is_aid_station, plan

STOP = 300.0
M_PER_DEG = 111_195.0


@pytest.mark.parametrize("name", ["Aid Station 3", "aid station", "AID 1 5:00 - Mink Hollow",
                                  "AID 2/4 7:30/19:00 - Notch Lake", "Aid 2", "AS3", "AS 3", "AS-3", "Hyde Park AS",
                                  "(AS) Summit", "aid2"])  # fmt: skip
def test_names_that_are_aid_stations(name):
    assert is_aid_station(name)


@pytest.mark.parametrize("name", ["Pass", "Glass", "PASS", "GLASS", "Bass Lake", "as 3", "As 3", "Said Peak",
                                  "Aide", "Raid", "Laid Back", "BASIN", "", None])  # fmt: skip
def test_names_that_are_not(name):
    assert not is_aid_station(name)


def curve(k=0):
    g = np.arange(-30.0, 31.0)
    f = 1.0 + 0.03 * g + 0.0012 * g**2
    draws = f * (1 + np.outer(np.random.default_rng(1).normal(0, 0.03, k), g / 30)) if k else None
    return GradeCurve(grade=g, f=f, draws=draws)


def out_and_back(L=6000.0, n=601):
    """Out L metres north over a hill and back the same way."""
    d = np.linspace(0.0, L, n)
    lat = 42.0 + np.r_[d, d[-2::-1]] / M_PER_DEG
    ele = 100.0 + 50 * np.sin(np.pi * lat_m(lat) / L)
    return Track(lat=lat, lon=np.full(len(lat), -74.0), ele=ele, time=np.full(len(lat), np.nan))


def lat_m(lat):
    return (lat - 42.0) * M_PER_DEG


WAYPOINTS = [
    Waypoint(42.0 + 2000.0 / M_PER_DEG, -74.0, "AID 1/2 Hilltop"),  # passed out and back
    Waypoint(42.0 + 4000.0 / M_PER_DEG, -74.0, "Glass Pass"),  # not a station
    Waypoint(42.0, -74.0, "Start AS"),  # the start and finish: no stop
]


def run(aid_stop_s=STOP, c=None, tap=None, **kw):
    kw.setdefault("target", ("time", 6000.0))
    return plan(out_and_back(), c or curve(), PlanSettings(aid_stop_s=aid_stop_s, **kw), WAYPOINTS, tap=tap)


def test_a_stop_at_each_passing_not_at_the_ends():
    p = run()
    assert [(st.name, round(st.distance_m)) for st in p.stops] == [
        ("AID 1/2 Hilltop", 2000),
        ("AID 1/2 Hilltop", 10000),
    ]
    first, second = p.stops
    assert first.depart_s - first.arrive_s == STOP and second.depart_s - second.arrive_s == STOP
    assert second.arrive_s > first.depart_s
    # each point's elapsed time counts the stops before it: a station's point is the arrival there
    i = int(np.searchsorted(p.profile.distance, first.distance_m))
    assert p.elapsed_s[i] == pytest.approx(first.arrive_s) and p.elapsed_s[i + 1] > first.depart_s


def test_a_time_target_is_elapsed_and_the_moving_plan_shrinks():
    p, free = run(), run(0.0, target=("time", 6000.0 - 2 * STOP))
    assert p.time_s == pytest.approx(6000.0) and p.elapsed_s[-1] == pytest.approx(6000.0)
    assert p.moving_s == pytest.approx(6000.0 - 2 * STOP)
    assert np.allclose(p.moving_elapsed_s, free.elapsed_s, rtol=1e-12)
    assert p.avg_pace_s_per_m == pytest.approx(p.moving_s / p.distance_m)  # averages are over the moving time
    assert np.array_equal(p.pace_s_per_m, free.pace_s_per_m)


@pytest.mark.parametrize("target", [("pace", 0.5), ("gap", 0.45), ("tap", 0.45)])
def test_pace_gap_and_tap_targets_set_the_moving_plan(target):
    tap = Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.5, surface="trail")
    p, free = run(target=target, tap=tap), run(0.0, target=target, tap=tap)
    assert np.array_equal(p.moving_elapsed_s, free.elapsed_s) and p.moving_s == free.time_s
    assert p.time_s == pytest.approx(free.time_s + 2 * STOP)
    assert p.avg_pace_s_per_m == free.avg_pace_s_per_m and p.avg_gap_s_per_m == free.avg_gap_s_per_m
    assert p.avg_tap_s_per_m == pytest.approx(free.avg_tap_s_per_m, rel=1e-12)


def test_too_little_time_for_the_stops():
    with pytest.raises(ValueError, match="take all of the total time"):
        run(target=("time", 2 * STOP))


def test_distance_splits_pass_the_stations():
    p = run(split_unit="km")
    rows = [sp for sp in p.splits if sp.kind == "distance"]
    stations = [sp for sp in p.splits if sp.kind == "passing"]  # aid stations only, the start's too
    assert [round(sp.distance_m) for sp in stations] == [0, 2000, 10000, 12000] and all(sp.aid for sp in stations)
    assert [sp.depart_s is not None for sp in stations] == [False, True, True, False]
    assert all(sp.depart_s == pytest.approx(sp.elapsed_s + STOP) for sp in stations[1:3])
    assert sum(sp.duration_s for sp in rows) == pytest.approx(p.time_s)
    assert sum(sp.moving_s for sp in rows) == pytest.approx(p.moving_s)
    # the stops fall inside the km that holds the station: two of them, one each
    assert sorted(sp.stop_s for sp in rows)[-3:] == [0.0, STOP, STOP]
    lengths = np.diff([0.0] + [sp.distance_m for sp in rows])
    assert [sp.pace_s_per_m for sp in rows] == pytest.approx([sp.moving_s for sp in rows] / lengths)


def test_waypoint_splits_arrive_and_leave():
    p = run(split_mode="waypoints")
    rows = [sp for sp in p.splits if sp.kind != "passing"]
    assert [(sp.name, sp.aid) for sp in rows] == [("Start AS", True), ("AID 1/2 Hilltop", True), ("Glass Pass", False),
                                                    ("Glass Pass", False), ("AID 1/2 Hilltop", True),
                                                    ("Start AS", True)]  # fmt: skip
    assert [sp.depart_s is not None for sp in rows] == [False, True, False, False, True, False]
    # a split runs from leaving its start to arriving at its end
    assert rows[2].duration_s == pytest.approx(rows[2].elapsed_s - rows[1].depart_s)
    assert rows[2].duration_s == pytest.approx(rows[2].moving_s) and rows[2].stop_s == 0.0
    left = [sp.depart_s or sp.elapsed_s for sp in rows]
    assert sum(sp.duration_s for sp in rows) + 2 * STOP == pytest.approx(p.time_s) == pytest.approx(left[-1])


def test_the_planned_session_stands_still_at_each_stop():
    p = run()
    s, _ = predict.plan_from_route(p)
    assert s.t[-1] == pytest.approx(p.time_s)
    v = s.channels["v"]
    for st in p.stops:
        inside = (s.t > st.arrive_s + 1) & (s.t <= st.depart_s)
        assert inside.sum() >= STOP - 2 and np.all(v[inside] == 0.0)
    moving = np.ones(len(s.t), bool)
    for st in p.stops:
        moving &= ~((s.t > st.arrive_s + 1) & (s.t <= st.depart_s))
    assert np.all(v[moving][1:] > 0)
    assert np.sum(v[1:] * np.diff(s.t)) == pytest.approx(p.distance_m, rel=1e-9)
    t, _ = p.clock()
    assert np.all(np.diff(t) > 0) and len(t) == len(p.elapsed_s) + 2


def test_draws_keep_a_time_target_with_stops():
    p = run(c=curve(k=40))
    assert np.allclose(p.elapsed_draws[:, -1], 6000.0) and p.time_ci == pytest.approx((6000.0, 6000.0))
    for sp in p.splits:
        assert sp.elapsed_lo <= sp.elapsed_s + 1e-6 and sp.elapsed_hi >= sp.elapsed_s - 1e-6


def test_limits_apply_to_the_moving_plan():
    cap = 0.05  # m/s of descent
    p = run(limits=(("vspeed", "max_descent", cap),))
    rise, dt = np.diff(p.profile.elevation), np.diff(p.moving_elapsed_s)
    assert np.all(-rise / dt <= cap * (1 + 1e-9)) and p.limited.any()
    assert p.time_s == pytest.approx(6000.0) and p.moving_s == pytest.approx(6000.0 - 2 * STOP)


def test_no_stop_length_no_stop():
    p, q = run(0.0), plan(out_and_back(), curve(), PlanSettings(target=("time", 6000.0)), WAYPOINTS)
    assert np.array_equal(p.elapsed_s, q.elapsed_s) and len(p.stops) == 2 and p.time_s == 6000.0
    assert all(sp.depart_s is None for sp in p.splits)
