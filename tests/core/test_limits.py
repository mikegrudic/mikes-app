"""Plan limits: each stretch's time clipped to what the limits allow, at the held level that keeps the target's time."""

import numpy as np
import pytest

from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import Track
from mikes_app.core.pacing import PlanSettings, Searched, Tap, plan

U = 3.0  # m/s
T = 6000.0  # s, 2 m/s over the hilly route
FT_H = 0.3048 / 3600  # 1 ft/h in m/s
TAP = Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.5, surface="segments")


def curve(tilt=0.0, k=0):
    g = np.arange(-30.0, 31.0)
    f = 1.0 + (0.03 + tilt) * g + 0.0012 * g**2
    draws = f * (1 + np.outer(np.random.default_rng(1).normal(0, 0.03, k), g / 30)) if k else None
    return GradeCurve(grade=g, f=f, draws=draws)


def hilly(L=12_000.0, n=1201):
    """Up and down by 120 m every 4.4 km: grades to about 9 %."""
    d = np.linspace(0.0, L, n)
    return Track(lat=42.0 + d / 111_195.0, lon=np.full(n, -74.0), ele=100.0 + 120 * np.sin(d / 700.0),
                 time=np.full(n, np.nan))  # fmt: skip


def mixed():
    """A searched route: road on its first third and last sixth, trail between."""
    t = hilly()
    x = np.linspace(0, 1, len(t.lat))
    return t, Searched(elevation=t.ele, road=(x < 1 / 3) | (x > 5 / 6))


def segs(p, c=None):
    """(length, rise, time, grade factor) per segment; the factor by curve c on the plan's own grades."""
    ds, rise, dt = np.diff(p.profile.distance), np.diff(p.profile.elevation), np.diff(p.elapsed_s)
    f = 0.5 * (p.factor[:-1] + p.factor[1:]) if c is None else c(100 * rise / ds)
    return ds, rise, dt, f


def run(limits=(), track=None, c=None, **kw):
    kw.setdefault("target", ("time", T))
    return plan(track or hilly(), c or curve(), PlanSettings(limits=tuple(limits), **kw))


@pytest.mark.parametrize("kw", [{}, {"hold": "pace"}, {"fatigue_per_h": 0.05, "bias": 0.01}])
def test_slack_limits_change_nothing(kw):
    free = run(**kw)
    p = run([("pace", "fastest", 1 / 50.0), ("pace", "slowest", 100.0), ("vspeed", "max_descent", 10.0),
             ("vspeed", "max_climb", 10.0), ("gap", "slowest", 100.0)], **kw)  # fmt: skip
    assert np.array_equal(p.elapsed_s, free.elapsed_s) and p.time_s == free.time_s
    assert not p.limited.any() and p.initial_held_s_per_m == free.initial_held_s_per_m


def test_descent_cap_holds_and_keeps_the_time():
    free = run()
    cap = 3000 * FT_H
    p = run([("vspeed", "max_descent", cap)])
    ds, rise, dt, f = segs(p)
    assert p.time_s == pytest.approx(free.time_s, rel=1e-9) and p.elapsed_s[-1] == pytest.approx(T, rel=1e-9)
    assert np.all(-rise / dt <= cap * (1 + 1e-9))
    at = p.limited == 1
    assert at.any() and np.all(rise[at] < 0) and np.allclose(-rise[at] / dt[at], cap, rtol=1e-9)
    # the rest at one even GAP, faster than the unlimited plan's
    gap = dt[~at] / (f[~at] * ds[~at])
    assert np.allclose(gap, gap[0], rtol=1e-9) and gap[0] < free.avg_gap_s_per_m
    assert p.initial_held_s_per_m == pytest.approx(gap[0], rel=1e-9)
    assert p.avg_gap_s_per_m == pytest.approx(free.avg_gap_s_per_m, rel=1e-12)  # the average is the target's


@pytest.mark.parametrize("hold", ["gap", "pace"])
def test_pace_bounds(hold):
    free = run(hold=hold)
    fast, slow = 0.9 * free.avg_pace_s_per_m, 1.1 * free.avg_pace_s_per_m
    p = run([("pace", "fastest", fast), ("pace", "slowest", slow)], hold=hold)
    ds, _, dt, _ = segs(p)
    pace = dt / ds
    assert np.all(pace >= fast * (1 - 1e-9)) and np.all(pace <= slow * (1 + 1e-9))
    assert np.allclose(pace[p.limited == 1], fast) and np.allclose(pace[p.limited == -1], slow)
    assert (p.limited == 1).any() == (hold == "gap") and p.time_s == pytest.approx(T, rel=1e-9)


def test_gap_bounds_convert_through_the_grade_factor():
    """The factor is the grade model's with technical sections and without the bias, as every GAP figure."""
    tech = ((3000.0, 5000.0, 0.2),)
    free = run(bias=0.02, technical=tech)
    lo, hi = 0.95 * free.avg_gap_s_per_m, 1.05 * free.avg_gap_s_per_m
    p = run([("gap", "fastest", lo), ("gap", "slowest", hi)], bias=0.02, technical=tech)
    ds, _, dt, f = segs(p)
    gap = dt / (f * ds)
    assert np.all(gap >= lo * (1 - 1e-9)) and np.all(gap <= hi * (1 + 1e-9))
    assert (p.limited == 1).any() and (p.limited == -1).any()
    assert np.allclose(gap[p.limited == 1], lo) and np.allclose(gap[p.limited == -1], hi)
    assert p.time_s == pytest.approx(T, rel=1e-9)


def test_tap_bounds_convert_on_trail_and_road():
    track, searched = mixed()
    c = (curve(), curve(-0.005))
    kw = {"target": ("tap", 1 / U), "hold": "pace"}  # an even pace runs the climbs at a fast TAP
    free = plan(track, c, PlanSettings(**kw), searched=searched, tap=TAP)
    bound = 1 / (1.1 * U)
    p = plan(track, c, PlanSettings(limits=(("tap", "fastest", bound),), **kw), searched=searched, tap=TAP)
    road = p.profile.road
    ds, rise, dt, _ = segs(p)
    f = np.where(road, c[0](100 * rise / ds), c[1](100 * rise / ds))
    gap_speed = f * ds / dt
    tap_speed = np.where(road, gap_speed, TAP.tap_speed(gap_speed))
    assert np.all(tap_speed <= 1 / bound * (1 + 1e-9))
    at = p.limited == 1
    assert (at & road).any() and (at & ~road).any()
    assert np.allclose(tap_speed[at], 1 / bound, rtol=1e-9)
    assert np.allclose(gap_speed[at & ~road], TAP.trail_speed(1 / bound), rtol=1e-9)  # trail runs slower by delta
    assert p.time_s == pytest.approx(free.time_s, rel=1e-9)
    assert p.avg_tap_s_per_m == pytest.approx(1 / U, rel=1e-9)  # the target's: the even TAP of the same time


def test_vertical_bounds_bind_only_on_their_sign():
    cap, floor = 2000 * FT_H, 600 * FT_H
    p = run([("vspeed", "max_climb", cap), ("vspeed", "min_climb", floor)])
    _, rise, dt, _ = segs(p)
    up = rise > 0
    v = rise / dt
    assert np.all(v[up] <= cap * (1 + 1e-9)) and np.all(v[up] >= floor * (1 - 1e-9))
    assert not p.limited[~up].any() and (p.limited[up] != 0).any()
    q = run([("vspeed", "max_descent", 1e-3)], target=("time", 1e6))  # nothing descends that slowly in the time
    assert q.limited[np.diff(q.profile.elevation) > 0].sum() == 0


def test_the_catskill_reference_algorithm():
    """Even TAP with descents capped, as the standalone reference does it: each descent's time floored at the cap,
    then one even TAP speed u on the rest that keeps the unlimited plan's total, by bisection."""
    track, searched = mixed()
    c = (curve(), curve(-0.005))
    cap = 3000 * FT_H
    kw = {"target": ("tap", 1 / 2.6), "hold": "tap"}
    free = plan(track, c, PlanSettings(**kw), searched=searched, tap=TAP)
    p = plan(track, c, PlanSettings(limits=(("vspeed", "max_descent", cap),), **kw), searched=searched, tap=TAP)
    road = p.profile.road
    ds, rise, _, _ = segs(p)
    f = np.where(road, c[0](100 * rise / ds), c[1](100 * rise / ds))

    def times(u):
        return np.maximum(ds * f / np.where(road, u, TAP.trail_speed(u)), np.where(rise < 0, -rise / cap, 0.0))

    total = free.time_s
    lo, hi = 2.6, 3 * 2.6
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if times(mid).sum() > total else (lo, mid)
    assert np.allclose(np.diff(p.elapsed_s), times(0.5 * (lo + hi)), rtol=1e-8)
    assert 1 / p.initial_held_s_per_m == pytest.approx(0.5 * (lo + hi), rel=1e-9)
    assert p.limited.any() and p.time_s == pytest.approx(total, rel=1e-9)


def test_fatigue_shapes_the_held_plan_before_it_is_clipped():
    cap = 3000 * FT_H
    p = run([("vspeed", "max_descent", cap)], split_pct=10.0)
    ds, rise, dt, f = segs(p)
    assert p.time_s == pytest.approx(T, rel=1e-9) and np.all(-rise / dt <= cap * (1 + 1e-9))
    assert p.final_held_s_per_m / p.initial_held_s_per_m == pytest.approx(1.1, rel=1e-9)
    free = p.limited == 0
    gap = dt[free] / (f[free] * ds[free])
    assert gap[-1] > gap[0] * 1.05  # still slowing


def test_draws_go_through_the_same_limits():
    cap = 3000 * FT_H
    p = run([("vspeed", "max_descent", cap)], c=curve(k=40))
    _, rise, _, _ = segs(p)
    dt = np.diff(p.elapsed_draws, axis=1)
    assert np.allclose(p.elapsed_draws[:, -1], T, rtol=1e-9)  # a time target: all draws finish together
    assert np.all(-rise / dt <= cap * (1 + 1e-9))
    assert p.time_ci == pytest.approx((T, T)) and p.avg_gap_ci[0] < p.avg_gap_ci[1]


def test_several_limits_intersect():
    cap = 3000 * FT_H
    free = run()
    fastest = 0.85 * free.avg_pace_s_per_m
    p = run([("vspeed", "max_descent", cap), ("pace", "fastest", fastest)])
    ds, rise, dt, _ = segs(p)
    assert np.all(-rise / dt <= cap * (1 + 1e-9)) and np.all(dt / ds >= fastest * (1 - 1e-9))
    assert (p.limited == 1)[rise > 0].any()  # the climbs, sped up to make up the descents, reach the fastest pace
    assert p.time_s == pytest.approx(T, rel=1e-9)


@pytest.mark.parametrize("limits, why", [
    ([("pace", "fastest", 1.0)], "at the fastest they allow it takes"),  # 1 s/m: more than T over 12 km
    ([("pace", "slowest", 0.1)], "at the slowest they allow it takes"),
    ([("pace", "fastest", 0.5), ("pace", "slowest", 0.4)], "contradict each other from 0.00 mi"),
    ([("vspeed", "max_descent", 1e-4)], "at the fastest they allow"),
])  # fmt: skip
def test_infeasible_limits_say_why(limits, why):
    with pytest.raises(ValueError, match=why):
        run(limits)


def test_bad_limits_are_refused():
    with pytest.raises(ValueError, match="a limit must be"):
        run([("vspeed", "fastest", 1.0)])
    with pytest.raises(ValueError, match="a limit must be"):
        run([("pace", "fastest", -1.0)])
    with pytest.raises(ValueError, match="TAP limit needs"):
        run([("tap", "fastest", 0.3)])


def test_a_workout_does_not_use_limits():
    sched = (("distance", 6000.0, 0.35), ("distance", 6000.0, 0.3))
    a = run(schedule=sched)
    b = run([("pace", "fastest", 0.34)], schedule=sched)
    assert np.array_equal(a.elapsed_s, b.elapsed_s) and b.limited is None


def test_reverse_limits_the_direction_of_travel():
    cap = 3000 * FT_H
    p = run([("vspeed", "max_descent", cap)], reverse=True)
    _, rise, dt, _ = segs(p)
    assert np.all(-rise / dt <= cap * (1 + 1e-9)) and np.all(rise[p.limited == 1] < 0)
