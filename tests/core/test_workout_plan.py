"""A plan held to a workout's schedule: each step's pace over its own stretch, by distance or by time, under each
hold; the bias inside each stretch; draws; a schedule shorter or longer than the route."""

from dataclasses import replace

import numpy as np
import pytest

from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import Track
from mikes_app.core.pacing import HOLDS, PlanSettings, Searched, Tap, build_profile, plan

TAP = Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.5, surface="segments")


def route(L=5000.0, n=501, hills=0.0):
    d = np.linspace(0.0, L, n)
    return Track(lat=42.0 + d / 111_195.0, lon=np.full(n, -74.0), ele=100.0 + hills * np.sin(d / 700.0),
                 time=np.full(n, np.nan))  # fmt: skip


def curve(tilt=0.0, k=0):
    g = np.arange(-30.0, 31.0)
    f = 1.0 + (0.03 + tilt) * g + 0.0012 * g**2
    draws = f * (1 + np.outer(np.random.default_rng(1).normal(0, 0.03, k), g / 30)) if k else None
    return GradeCurve(grade=g, f=f, draws=draws)


def mixed(n=1201):
    """Rolling, searched: road on the first third and last sixth, trail between."""
    t = route(12_000.0, n, hills=40.0)
    x = np.linspace(0, 1, n)
    return t, Searched(elevation=t.ele, road=(x < 1 / 3) | (x > 5 / 6))


PAIR = (curve(), curve(-0.005))


def per_segment(p, f=None):
    """Per segment: held distance (f * ds, or ds) and planned time."""
    ds = np.diff(p.profile.distance)
    return (ds if f is None else f * ds), np.diff(p.elapsed_s)


def searched_factor(p, pair=PAIR):
    ds = np.diff(p.profile.distance)
    grade = 100 * np.diff(p.profile.elevation) / ds
    return np.where(p.profile.road, pair[0](grade), pair[1](grade))


def inside(p, i):
    """Segments wholly inside stretch i."""
    a, b = p.followed.stretches[i][:2]
    d = p.profile.distance
    return (d[:-1] >= a) & (d[1:] <= b)


@pytest.mark.parametrize("hold", HOLDS)
def test_distance_steps_hold_their_paces_on_the_flat(hold):
    track = route()
    d = build_profile(track, smoothing_m=0.0).distance
    paces = (0.3, 0.25, 0.35)
    sched = (
        ("distance", d[100], paces[0]),
        ("distance", d[300] - d[100], paces[1]),
        ("distance", d[-1] - d[300], paces[2]),
    )
    p = plan(track, curve(), PlanSettings(schedule=sched, hold=hold, smoothing_m=0.0), tap=Tap(6.0, 12.0, 12.0, 2.5))
    held, dt = per_segment(p)
    for i, (lo, hi) in enumerate(((0, 100), (100, 300), (300, len(d) - 1))):
        np.testing.assert_allclose(dt[lo:hi] / held[lo:hi], paces[i], rtol=1e-12)
    np.testing.assert_allclose(p.elapsed_s[[100, 300, -1]], np.cumsum([s[1] * s[2] for s in sched]), rtol=1e-12)
    assert p.target_kind == "workout" and p.fatigue_per_h == 0.0
    assert p.followed.carried_m == 0.0 and p.followed.left_steps == 0


@pytest.mark.parametrize("hold", ["gap", "pace"])
def test_time_steps_switch_at_the_right_elapsed_time(hold):
    sched = (("time", 605.0, 0.3), ("time", 600.0, 0.25))
    p = plan(route(), curve(), PlanSettings(schedule=sched, hold=hold, smoothing_m=0.0))
    (a0, b0, t0, t1), (a1, _, t2, _) = p.followed.stretches
    assert (a0, t0) == (0.0, 0.0) and b0 == pytest.approx(605.0 / 0.3, rel=1e-12) and t1 == pytest.approx(605.0)
    assert (a1, t2) == (b0, t1)
    held, dt = per_segment(p)
    for i, pace in enumerate((0.3, 0.25)):
        np.testing.assert_allclose(dt[inside(p, i)] / held[inside(p, i)], pace, rtol=1e-12)


def test_time_steps_on_hills_last_their_time_at_their_gap():
    """Holding GAP, each time step's stretch is as far as its GAP covers in its time, flat-equivalent."""
    track = route(12_000.0, 1201, hills=40.0)
    sched = (("time", 900.0, 0.32), ("time", 1200.0, 0.27), ("time", 600.0, 0.36))
    p = plan(track, curve(), PlanSettings(schedule=sched, smoothing_m=0.0))
    flat_at = np.r_[0.0, np.cumsum(0.5 * (p.factor[:-1] + p.factor[1:]) * np.diff(p.profile.distance))]
    assert p.followed.carried_m > 0  # 2700 s at about 0.3 s/m is well short of 12 km plus the climbs
    for i, ((a, b, t0, t1), (_, amount, pace)) in enumerate(zip(p.followed.stretches, sched)):
        last = i == len(sched) - 1
        assert t1 - t0 > amount if last else t1 - t0 == pytest.approx(amount, rel=1e-12)
        flat = np.interp(b, p.profile.distance, flat_at) - np.interp(a, p.profile.distance, flat_at)
        assert (t1 - t0) / flat == pytest.approx(pace, rel=1e-12)


def test_a_short_workout_carries_its_last_step_to_the_finish():
    sched = (("distance", 1000.0, 0.3), ("time", 300.0, 0.25))
    p = plan(route(), curve(), PlanSettings(schedule=sched, smoothing_m=0.0))
    D = p.distance_m
    _, (a, b, t2, t3) = p.followed.stretches
    assert b == D and p.followed.carried_m == pytest.approx(D - 1000.0 - 300.0 / 0.25, rel=1e-12)
    assert t3 - t2 == pytest.approx(0.25 * (D - a), rel=1e-12) and p.time_s == t3
    assert p.followed.left_steps == 0 and p.followed.left_m == 0.0


def test_a_long_workout_stops_at_the_finish():
    sched = (("distance", 3000.0, 0.3), ("time", 600.0, 0.25), ("distance", 400.0, 0.3), ("time", 60.0, 0.4))
    p = plan(route(), curve(), PlanSettings(schedule=sched, smoothing_m=0.0))
    f, D = p.followed, p.distance_m
    assert len(f.stretches) == 2 and f.stretches[-1][1] == D and f.carried_m == 0.0
    assert f.left_steps == 2
    past = 600.0 / 0.25 - (D - 3000.0)  # of the time step, in metres at its pace
    assert f.left_m == pytest.approx(past + 400.0 + 60.0 / 0.4, rel=1e-12)
    assert f.left_s == pytest.approx(0.25 * past + 0.3 * 400.0 + 60.0, rel=1e-12)
    assert p.time_s == pytest.approx(900.0 + 0.25 * (D - 3000.0), rel=1e-12)


@pytest.mark.parametrize("bias", [0.0, 0.01])
def test_tap_steps_slow_trail_by_their_own_ratio(bias):
    """Holding TAP, road runs at each step's TAP speed u and trail at w(u), the GAP speed of the same heart rate;
    with a bias, the factor allocates as for any hold."""
    track, searched = mixed()
    sched = (("distance", 5000.0, 1 / 3.0), ("distance", 7000.0, 1 / 2.4))
    s = PlanSettings(schedule=sched, hold="tap", bias=bias)
    p = plan(track, PAIR, s, searched=searched, tap=TAP)
    f = searched_factor(p)
    held, dt = per_segment(p, f)
    trail = ~p.profile.road
    for i, (_, _, pace) in enumerate(sched):
        u = 1 / pace
        on = inside(p, i)
        a, b, t0, t1 = p.followed.stretches[i]
        if not bias:
            np.testing.assert_allclose((held / dt)[on & ~trail], u, rtol=1e-9)
            np.testing.assert_allclose((held / dt)[on & trail], TAP.trail_speed(u), rtol=1e-9)
        # the stretch's time is its TAP-equivalent distance at its TAP, the bias or not
        cum = np.r_[0.0, np.cumsum(held * np.where(trail, u / TAP.trail_speed(u), 1.0))]
        tap_m = np.interp(b, p.profile.distance, cum) - np.interp(a, p.profile.distance, cum)
        assert t1 - t0 == pytest.approx(pace * tap_m, rel=1e-12)
    assert p.trail_m > 0 and p.avg_tap_s_per_m is not None


@pytest.mark.parametrize("hold", ["gap", "tap"])
def test_the_bias_keeps_each_steps_stretch_and_time(hold):
    track, searched = mixed()
    sched = (("time", 1200.0, 0.33), ("distance", 3000.0, 0.3), ("time", 900.0, 0.36), ("distance", 2000.0, 0.31))
    plain, biased = (plan(track, PAIR, PlanSettings(schedule=sched, hold=hold, bias=b), searched=searched, tap=TAP)
                     for b in (0.0, 0.02))  # fmt: skip
    assert biased.followed.stretches == plain.followed.stretches
    assert biased.time_s == plain.time_s
    assert not np.allclose(biased.elapsed_s, plain.elapsed_s, rtol=1e-6)  # moved within the stretches
    # within a stretch, time goes by the biased factor
    ds = np.diff(biased.profile.distance)
    grade = 100 * np.diff(biased.profile.elevation) / ds
    alloc = np.maximum(0.01, searched_factor(biased) + 0.02 * grade) * ds
    trail = ~biased.profile.road
    for i, (_, _, pace) in enumerate(sched):
        on = inside(biased, i)
        r = 1 / (pace * TAP.trail_speed(1 / pace)) if hold == "tap" else 1.0
        rate = np.diff(biased.elapsed_s)[on] / (alloc * np.where(trail, r, 1.0))[on]
        np.testing.assert_allclose(rate, rate[0], rtol=1e-9)


@pytest.mark.parametrize("hold", HOLDS)
def test_draws_give_intervals(hold):
    track, searched = mixed()
    sched = (("distance", 4000.0, 0.3), ("time", 1500.0, 0.27), ("distance", 3000.0, 0.33))
    rng = np.random.default_rng(0)
    K = 40
    draws = np.column_stack([rng.normal(6, 1.5, K), rng.normal(12, 1, K), rng.normal(12, 2, K), np.full(K, 2.5)])
    tap = replace(TAP, draws=draws)
    p = plan(track, (curve(k=30), curve(-0.005, k=30)), PlanSettings(schedule=sched, hold=hold), searched=searched,
             tap=tap)  # fmt: skip
    assert p.n_draws == 30
    lo, hi = p.time_ci
    if hold == "pace":  # by distance alone, as with a target: the grade model has nothing to vary
        assert hi - lo < 1e-6 * p.time_s
        return
    assert lo < p.time_s < hi
    assert np.all(p.elapsed_lo <= p.elapsed_hi) and np.any(p.elapsed_hi - p.elapsed_lo > 1.0)
    assert all(sp.duration_lo < sp.duration_hi for sp in p.splits if sp.kind == "distance")


@pytest.mark.parametrize("hold", HOLDS)
def test_one_step_over_the_whole_route_is_the_even_plan_at_its_pace(hold):
    """With the bias and technical sections too. Holding pace, the held pace counts technical sections at their
    extra effort (as Initial pace does), where an Average pace target does not."""
    track, searched = mixed()
    common = {"hold": hold, "bias": 0.01, "technical": ((2000.0, 3000.0, 0.2),)}

    def at(target):
        return plan(track, PAIR, PlanSettings(target=target, **common), searched=searched, tap=TAP)

    even = at(("time", 0.31 * at(None).held_m)) if hold == "pace" else at((hold, 0.31))
    one = plan(track, PAIR, PlanSettings(schedule=(("distance", 20_000.0, 0.31),), **common), searched=searched,
               tap=TAP)  # fmt: skip
    np.testing.assert_allclose(one.elapsed_s, even.elapsed_s, rtol=1e-12, atol=1e-9)
    assert one.time_s == pytest.approx(even.time_s, rel=1e-12)
    assert one.avg_tap_s_per_m == pytest.approx(even.avg_tap_s_per_m, rel=1e-12)
    assert one.followed.left_steps == 0 and one.followed.left_m == pytest.approx(20_000.0 - one.distance_m)


def test_the_target_fatigue_and_split_are_not_used():
    track = route(hills=30.0)
    sched = (("distance", 2000.0, 0.3), ("time", 600.0, 0.25))
    base = plan(track, curve(), PlanSettings(schedule=sched))
    other = plan(track, curve(), PlanSettings(schedule=sched, target=("time", 60.0), fatigue_per_h=0.1, split_pct=5.0))
    assert np.array_equal(base.elapsed_s, other.elapsed_s) and other.fatigue_per_h == 0.0


def test_without_a_schedule_nothing_follows():
    p = plan(route(), curve(), PlanSettings(target=("time", 1500.0)))
    assert p.followed is None and p.target_kind == "time"


@pytest.mark.parametrize("step", [("lap", 100.0, 0.3), ("time", 0.0, 0.3), ("distance", 100.0, 0.0),
                                  ("time", 60.0, float("inf"))])  # fmt: skip
def test_bad_steps_are_refused(step):
    with pytest.raises(ValueError, match="schedule step"):
        plan(route(), curve(), PlanSettings(schedule=(step,)))
