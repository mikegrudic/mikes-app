"""TAP (terrain-adjusted pace): the conversion of the trail offset to a trail GAP speed, and plans with an Average TAP
target, all trail, all road and mixed."""

import numpy as np
import pytest

from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import Track
from mikes_app.core.pacing import PlanSettings, Searched, Tap, plan

# Hand calculation: steady HR = h + k P + d tau_w max(0, P - p_d), k = 12, d tau_w = 0.02 * 600 = 12, p_d = 2.5.
# Above p_d on both surfaces k_ss = 24, so a 6 bpm offset is delta = 6 / 24 = 0.25 m/s; below it k_ss = 12 and
# delta = 0.5; from 2.6 m/s, rise 12 * 2.6 + 12 * 0.1 = 32.4, less 6 is 26.4 <= 12 * 2.5, so trail runs at
# 26.4 / 12 = 2.2 m/s and delta = 0.4.
TAP = Tap(offset=6.0, k=12.0, slow=0.02 * 600, p_d=2.5)
U = 3.0  # m/s, about 8:56 /mi


@pytest.mark.parametrize("u, delta", [(3.0, 0.25), (2.0, 0.5), (2.6, 0.4)])
def test_conversion_by_hand(u, delta):
    assert TAP.delta(u) == pytest.approx(delta, abs=1e-12)

    # the defining property: flat road at u and trail at u - delta have the same steady heart rate
    def rise(v):
        return 12.0 * v + 12.0 * max(0.0, v - 2.5)

    assert rise(u) == pytest.approx(rise(u - delta) + 6.0)


def test_with_p_d_at_zero_delta_is_one_number():
    """p_d = 0, as a run fit holds it unless it fits it: k_ss = k + d tau_w = 24 at every pace, so delta = 6 / 24,
    and a fatigued Average TAP plan on trail is the GAP plan at TAP - delta."""
    tap = Tap(offset=6.0, k=12.0, slow=12.0, p_d=0.0, surface="trail")
    for u in (1.0, 2.0, 2.6, 3.0, 4.5):
        assert tap.delta(u) == pytest.approx(0.25, abs=1e-12)
    track, c = rolling_route(), curve()
    p = plan(track, c, PlanSettings(target=("tap", 1 / U), fatigue_per_h=0.03), tap=tap)
    g = plan(track, c, PlanSettings(target=("gap", 1 / (U - 0.25)), fatigue_per_h=0.03))
    assert p.time_s == pytest.approx(g.time_s, rel=1e-12) and p.tap_delta == pytest.approx(0.25)


def test_conversion_with_trail_effort_scale_and_draws():
    t = Tap(
        offset=6.0,
        k=12.0,
        slow=12.0,
        p_d=2.5,
        s_t=1.1,
        draws=np.array([[6.0, 12.0, 12.0, 2.5, 1.0], [3.0, 12.0, 0.0, 2.5, 1.0]]),
    )
    assert t.trail_speed(U) == pytest.approx((U - 0.25) / 1.1)  # trail effort is s_t times its GAP speed
    assert t.delta(U, 0) == pytest.approx(0.25) and t.delta(U, 1) == pytest.approx(0.25)  # 3 / 12
    assert Tap(offset=40.0, k=12.0, slow=12.0, p_d=2.5).trail_speed(1.0) == 0.0  # the offset alone is more


def flat_route(L=12_000.0, n=601, grade=0.0):
    d = np.linspace(0.0, L, n)
    return Track(lat=42.0 + d / 111_195.0, lon=np.full(n, -74.0), ele=100.0 + d * grade / 100,
                 time=np.full(n, np.nan))  # fmt: skip


def rolling_route(L=12_000.0, n=1201):
    d = np.linspace(0.0, L, n)
    return Track(lat=42.0 + d / 111_195.0, lon=np.full(n, -74.0), ele=100.0 + 40 * np.sin(d / 700.0),
                 time=np.full(n, np.nan))  # fmt: skip


def curve(tilt=0.0, k=0):
    g = np.arange(-30.0, 31.0)
    f = 1.0 + (0.03 + tilt) * g + 0.0012 * g**2
    draws = f * (1 + np.outer(np.random.default_rng(1).normal(0, 0.03, k), g / 30)) if k else None
    return GradeCurve(grade=g, f=f, draws=draws)


def test_all_trail_tap_plan_is_the_gap_plan_at_tap_minus_delta():
    track, c = rolling_route(), curve()
    tap = Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.5, surface="trail")
    p = plan(track, c, PlanSettings(target=("tap", 1 / U), fatigue_per_h=0.03, bias=0.01), tap=tap)
    g = plan(track, c, PlanSettings(target=("gap", 1 / (U - 0.25)), fatigue_per_h=0.03, bias=0.01))
    assert p.time_s == pytest.approx(g.time_s, rel=1e-12)
    assert np.allclose(p.elapsed_s, g.elapsed_s, rtol=1e-12)
    assert p.avg_tap_s_per_m == pytest.approx(1 / U) and p.tap_delta == pytest.approx(0.25)
    assert p.avg_gap_s_per_m == pytest.approx(1 / (U - 0.25)) and p.trail_m == pytest.approx(p.distance_m)
    # on road the same target is GAP: no trail, no delta applied
    r = plan(track, c, PlanSettings(target=("tap", 1 / U)), tap=Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.5))
    assert r.time_s == pytest.approx(plan(track, c, PlanSettings(target=("gap", 1 / U))).time_s, rel=1e-12)


def mixed(n=1201, L=12_000.0):
    """A searched route: rolling, road on its first third and last sixth, trail between."""
    t = rolling_route(L, n)
    x = np.linspace(0, 1, n)
    return t, Searched(elevation=t.ele, road=(x < 1 / 3) | (x > 5 / 6))


def test_mixed_route_slows_only_the_trail():
    track, searched = mixed()
    road_c, trail_c = curve(), curve(-0.005)
    tap = Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.5, surface="segments")
    p = plan(track, (road_c, trail_c), PlanSettings(target=("tap", 1 / U)), searched=searched, tap=tap)
    g = plan(track, (road_c, trail_c), PlanSettings(target=("gap", 1 / U)), searched=searched)
    road = p.profile.road
    ds = np.diff(p.profile.distance)
    seg_f = np.where(
        road, road_c(np.diff(p.profile.elevation) / ds * 100), trail_c(np.diff(p.profile.elevation) / ds * 100)
    )
    dt = np.diff(p.elapsed_s)
    # every segment at its surface's speed: road at the TAP, trail at TAP - delta (flat-equivalent)
    assert np.allclose((seg_f * ds / dt)[road], U, rtol=1e-9)
    assert np.allclose((seg_f * ds / dt)[~road], U - 0.25, rtol=1e-9)
    assert np.allclose(np.diff(g.elapsed_s)[road], dt[road], rtol=1e-9)  # road as in the GAP plan
    flat_road, flat_trail = (seg_f * ds)[road].sum(), (seg_f * ds)[~road].sum()
    assert p.time_s == pytest.approx(flat_road / U + flat_trail / (U - 0.25), rel=1e-12)
    assert p.trail_m == pytest.approx(ds[~road].sum())


@pytest.mark.parametrize("target", [("time", 4800.0), ("gap", 1 / 2.9), ("pace", 0.4)])
def test_other_targets_report_the_tap_with_the_same_time(target):
    """Typed back as the target, the reported Average TAP gives a plan of the same total time."""
    track, searched = mixed()
    pair = (curve(), curve(-0.005))
    tap = Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.5, surface="segments")
    p = plan(track, pair, PlanSettings(target=target), searched=searched, tap=tap)
    assert p.avg_tap_s_per_m < p.avg_gap_s_per_m  # trail counts as faster running than its GAP
    back = plan(track, pair, PlanSettings(target=("tap", p.avg_tap_s_per_m)), searched=searched, tap=tap)
    assert back.time_s == pytest.approx(p.time_s, rel=1e-9)


def test_delta_interval_and_the_time_interval():
    track = rolling_route()
    rng = np.random.default_rng(0)
    K = 80
    draws = np.column_stack([rng.normal(6, 1.5, K), rng.normal(12, 1, K), rng.normal(12, 2, K), np.full(K, 2.5),
                             np.ones(K)])  # fmt: skip
    tap = Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.5, draws=draws, surface="trail")
    p = plan(track, curve(), PlanSettings(target=("tap", 1 / U)), tap=tap)
    lo, hi = p.tap_delta_ci
    assert lo < 0.25 < hi and p.n_draws == K  # the curve has no draws: the Tap's alone
    assert p.time_ci[0] < p.time_s < p.time_ci[1]
    # with curve draws, the two pair by index, up to the fewer
    p2 = plan(track, curve(k=50), PlanSettings(target=("tap", 1 / U)), tap=tap)
    assert p2.n_draws == 50 and p2.time_ci[1] - p2.time_ci[0] > 0
    # any other target keeps the curve's draws alone, and still gives delta its interval
    p3 = plan(track, curve(), PlanSettings(target=("time", 4800.0)), tap=tap)
    assert p3.n_draws == 0 and p3.time_ci is None and p3.tap_delta_ci is not None


def test_too_slow_a_tap_and_a_tap_without_a_fit():
    track = flat_route()
    with pytest.raises(ValueError, match="too slow to match on trail"):
        plan(track, curve(), PlanSettings(target=("tap", 1 / 0.4)), tap=Tap(6.0, 12.0, 12.0, 2.5, surface="trail"))
    with pytest.raises(ValueError, match="needs the trail offset"):
        plan(track, curve(), PlanSettings(target=("tap", 1 / U)))
