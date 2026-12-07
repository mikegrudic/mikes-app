"""What a plan holds even (pace, GAP or TAP) sets the shape of the plan; the target only sets its level."""

from dataclasses import replace

import numpy as np
import pytest

from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import Track
from mikes_app.core.pacing import HOLDS, PlanSettings, Searched, Tap, plan

U = 3.0  # m/s
TAP = Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.5, surface="segments")
TARGETS = [("time", 4800.0), ("pace", 0.4), ("gap", 1 / 2.9), ("tap", 1 / U)]


def rolling_route(L=12_000.0, n=1201):
    d = np.linspace(0.0, L, n)
    return Track(lat=42.0 + d / 111_195.0, lon=np.full(n, -74.0), ele=100.0 + 40 * np.sin(d / 700.0),
                 time=np.full(n, np.nan))  # fmt: skip


def curve(tilt=0.0, k=0):
    g = np.arange(-30.0, 31.0)
    f = 1.0 + (0.03 + tilt) * g + 0.0012 * g**2
    draws = f * (1 + np.outer(np.random.default_rng(1).normal(0, 0.03, k), g / 30)) if k else None
    return GradeCurve(grade=g, f=f, draws=draws)


def mixed(n=1201):
    """A searched route: rolling, road on its first third and last sixth, trail between."""
    t = rolling_route(n=n)
    x = np.linspace(0, 1, n)
    return t, Searched(elevation=t.ele, road=(x < 1 / 3) | (x > 5 / 6))


PAIR = (curve(), curve(-0.005))  # road, trail


def run(settings, pair=PAIR, tap=TAP):
    track, searched = mixed()
    return plan(track, pair, settings, searched=searched, tap=tap)


def seg_factors(p, pair=PAIR):
    """Per segment: the grade factor by surface, the length and the planned time."""
    ds = np.diff(p.profile.distance)
    grade = 100 * np.diff(p.profile.elevation) / ds
    f = np.where(p.profile.road, pair[0](grade), pair[1](grade))
    return f, ds, np.diff(p.elapsed_s)


@pytest.mark.parametrize("hold", HOLDS)
@pytest.mark.parametrize("target", TARGETS)
def test_each_hold_under_each_target(hold, target):
    p = run(PlanSettings(target=target, hold=hold))
    kind, value = target
    f, ds, dt = seg_factors(p)
    trail = ~p.profile.road
    # the level: what the target says
    if kind == "time":
        assert p.time_s == value
    elif kind == "pace":
        assert p.time_s == pytest.approx(value * p.distance_m, rel=1e-12)
    elif kind == "gap":
        assert p.avg_gap_s_per_m == pytest.approx(value, rel=1e-12)
    else:  # the time of an even TAP at it: road at u, trail at the GAP speed with flat road's heart rate
        assert p.avg_tap_s_per_m == pytest.approx(value, rel=1e-12)
        w = TAP.trail_speed(U)
        assert p.time_s == pytest.approx(np.sum((f * ds)[~trail]) / U + np.sum((f * ds)[trail]) / w, rel=1e-12)
    # the shape: what the hold keeps even
    if hold == "pace":
        assert np.allclose(ds / dt, p.distance_m / p.time_s, rtol=1e-9)
    elif hold == "gap":
        assert np.allclose(f * ds / dt, p.flat_m / p.time_s, rtol=1e-9)
    else:
        u = 1 / p.avg_tap_s_per_m
        assert np.allclose((f * ds / dt)[~trail], u, rtol=1e-9)
        assert np.allclose((f * ds / dt)[trail], TAP.trail_speed(u), rtol=1e-9)
    # the same plan as its own total time typed as the target
    same = run(PlanSettings(target=("time", p.time_s), hold=hold))
    assert np.allclose(same.elapsed_s, p.elapsed_s, rtol=1e-9, atol=1e-9)


def test_hold_pace_is_an_even_pace():
    p = run(PlanSettings(target=("time", 5000.0), hold="pace", bias=0.03))  # the bias has nothing to act on
    assert np.allclose(p.pace_s_per_m, 5000.0 / p.distance_m, rtol=1e-12)
    assert np.array_equal(p.elapsed_s, run(PlanSettings(target=("time", 5000.0), hold="pace")).elapsed_s)
    assert np.all(p.alloc_factor == 1.0) and p.held_m == p.distance_m
    assert p.initial_held_s_per_m == p.final_held_s_per_m == pytest.approx(p.avg_pace_s_per_m, rel=1e-12)
    # GAP figures are still the grade model's
    g = run(PlanSettings(target=("time", 5000.0)))
    assert p.flat_m == g.flat_m and p.avg_gap_s_per_m == g.avg_gap_s_per_m
    assert not np.allclose(p.gap_pace_s_per_m, p.avg_gap_s_per_m, rtol=1e-3)


def test_hold_pace_keeps_technical_sections():
    tech = ((3000.0, 5000.0, 0.25),)
    p = run(PlanSettings(target=("time", 5000.0), hold="pace", technical=tech))
    d = p.profile.distance
    seg_pace = np.diff(p.elapsed_s) / np.diff(d)
    inside = (d[:-1] >= 3000.0) & (d[1:] <= 5000.0)
    outside = (d[1:] < 3000.0) | (d[:-1] > 5000.0)
    assert np.allclose(seg_pace[inside], 1.25 * seg_pace[outside][0], rtol=1e-9)
    assert np.allclose(seg_pace[outside], seg_pace[outside][0], rtol=1e-9)
    assert p.held_m == pytest.approx(p.distance_m + 0.25 * 2000.0, rel=1e-3)


@pytest.mark.parametrize("hold", HOLDS)
def test_fatigue_slows_the_held_pace(hold):
    """With a split, the held pace at the finish is (1 + split) times the pace at the start."""
    p = run(PlanSettings(target=("time", 5000.0), hold=hold, split_pct=10.0))
    f, ds, dt = seg_factors(p)
    u = 1 / p.avg_tap_s_per_m  # trail is slowed by delta at the average TAP
    held = {"pace": ds, "gap": f * ds, "tap": f * ds * np.where(p.profile.road, 1.0, u / TAP.trail_speed(u))}[hold]
    held_pace = dt / held
    assert held.sum() == pytest.approx(p.held_m, rel=1e-12)
    assert held_pace[-1] / held_pace[0] == pytest.approx(1.10, rel=2e-3)
    assert p.final_held_s_per_m / p.initial_held_s_per_m == pytest.approx(1.10, rel=1e-12)
    assert held_pace[0] == pytest.approx(p.initial_held_s_per_m, rel=2e-3)
    assert np.all(np.diff(held_pace) > 0)  # slowing all the way, across road and trail


@pytest.mark.parametrize("target", [("time", 4800.0), ("gap", 1 / 2.9), ("pace", 0.4)])
def test_hold_tap_from_any_target_is_the_plan_at_its_tap(target):
    """Holding TAP, a time, GAP or pace target gives the plan that its own Average TAP, typed back, gives."""
    s = PlanSettings(target=target, hold="tap", fatigue_per_h=0.03, bias=0.01, technical=((2000.0, 3000.0, 0.3),))
    p = run(s)
    back = run(replace(s, target=("tap", p.avg_tap_s_per_m)))
    assert back.time_s == pytest.approx(p.time_s, rel=1e-9)
    assert np.allclose(back.elapsed_s, p.elapsed_s, rtol=1e-9, atol=1e-9)
    assert back.avg_tap_s_per_m == pytest.approx(p.avg_tap_s_per_m, rel=1e-12)
    assert [x.elapsed_s for x in back.splits] == pytest.approx([x.elapsed_s for x in p.splits], rel=1e-9)


def test_hold_tap_needs_a_tap():
    track = rolling_route()
    with pytest.raises(ValueError, match="an even TAP needs the trail offset"):
        plan(track, curve(), PlanSettings(target=("time", 4800.0), hold="tap"))
    with pytest.raises(ValueError, match="hold must be one of"):
        PlanSettings(hold="hr").validate()


def test_the_taps_draws_join_whenever_the_tap_shapes_or_sets_the_plan():
    rng = np.random.default_rng(0)
    K = 40
    draws = np.column_stack([rng.normal(6, 1.5, K), rng.normal(12, 1, K), rng.normal(12, 2, K), np.full(K, 2.5)])
    tap = replace(TAP, draws=draws)
    shaped = run(PlanSettings(target=("time", 4800.0), hold="tap"), tap=tap)
    assert shaped.n_draws == K and shaped.time_ci[0] == shaped.time_ci[1] == 4800.0  # a time target: all finish
    assert np.ptp(shaped.elapsed_draws[:, len(shaped.elapsed_s) // 2]) > 0  # but share it differently
    levelled = run(PlanSettings(target=("tap", 1 / U), hold="pace"), tap=tap)
    assert levelled.n_draws == K and levelled.time_ci[1] > levelled.time_ci[0]
    assert run(PlanSettings(target=("time", 4800.0), hold="pace"), tap=tap).n_draws == 0
    assert run(PlanSettings(target=("time", 4800.0)), tap=tap).n_draws == 0


def test_hold_pace_with_a_gap_target_takes_each_draws_flat_distance():
    p = run(PlanSettings(target=("gap", 1 / 2.9), hold="pace"), pair=(curve(k=30), curve(-0.005, k=30)))
    assert p.n_draws == 30 and p.time_ci[1] > p.time_ci[0] and p.avg_gap_ci[0] == pytest.approx(1 / 2.9)
    # each draw at an even pace, all its own
    paces = np.diff(p.elapsed_draws, axis=1) / np.diff(p.profile.distance)
    assert np.allclose(paces, paces[:, :1], rtol=1e-9)
