"""A recording's own figures (pacing.Recorded): elapsed and moving time, and over each the average pace, GAP and TAP,
on a synthetic recording with known stops, road and trail."""

import numpy as np
import pytest

from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import Track
from mikes_app.core.pacing import EARTH_RADIUS_M, STOPPED_M_PER_S, PlanSettings, Tap, plan

M_PER_DEG = EARTH_RADIUS_M * np.pi / 180  # along a meridian, haversine gives back these metres
V = 2.5  # m/s: a point every 10 m and 4 s, so the times are exact
STAND_S = 300  # at 2 km: standing, one point a second at the same place
CREEP = 24  # at 6 km: points 5 s apart, 0.25 m on each (0.05 m/s)
STOPPED_S = STAND_S + 10 / V + CREEP * 5.0  # the 10 m after standing take its time too
ELAPSED_S = 8000 / V + STAND_S + CREEP * 5.0
TRAIL_MOVING_S = 4000 / V  # 3 to 7 km; at 6 km the creep replaces 6 m of the 10, and the last 4 m take 10 / V
FLAT = GradeCurve(grade=np.array([-30.0, 0.0, 30.0]), f=np.array([2.0, 1.0, 2.5]))  # on the flat, GAP is pace


def recording(ele=None):
    """8 km due north at 2.5 m/s, a point every 10 m, standing at 2 km and creeping at 6 km; road to 3 km and from
    7 km, trail between. (Track, road flags per point)"""
    s = np.arange(0.0, 8001.0, 10.0)
    t = s / V + np.where(s > 2000, STAND_S, 0.0) + np.where(s > 6000, CREEP * 5.0, 0.0)
    i = int(np.searchsorted(s, 2000.0)) + 1
    s, t = np.r_[s[:i], np.full(STAND_S, 2000.0), s[i:]], np.r_[t[:i], t[i - 1] + np.arange(1, STAND_S + 1), t[i:]]
    i = int(np.searchsorted(s, 6000.0, "right"))
    k = np.arange(1, CREEP + 1)
    s, t = np.r_[s[:i], 6000 + 0.25 * k, s[i:]], np.r_[t[:i], t[i - 1] + 5.0 * k, t[i:]]
    ele = np.full(len(s), 100.0) if ele is None else ele(s)
    track = Track(lat=42.0 + s / M_PER_DEG, lon=np.full(len(s), -74.0), ele=ele, time=1.7e9 + t)
    return track, (s < 3000) | (s >= 7000)


def test_moving_time_and_tap_with_p_d_at_zero():
    """With p_d = 0, delta is one number and TAP = time / (moving flat-equivalent distance + delta T_trail,moving)."""
    track, road = recording()
    tap = Tap(offset=6.0, k=12.0, slow=12.0, p_d=0.0, surface="segments")
    delta = 6.0 / 24.0
    p = plan(track, FLAT, PlanSettings(split_unit="km"), tap=tap, road=road)
    r = p.overlay.recorded
    assert r.elapsed_s == pytest.approx(ELAPSED_S, abs=1e-9) and p.default_time_s == r.elapsed_s
    assert r.moving_s == pytest.approx(ELAPSED_S - STOPPED_S, abs=1e-9)
    assert r.distance_m == pytest.approx(8000.0, rel=1e-12) and r.flat_m == r.distance_m
    moving_m = 8000.0 - 10.0 - 6.0
    assert r.moving_m == pytest.approx(moving_m, rel=1e-12) and r.moving_flat_m == r.moving_m
    assert r.tap_m == pytest.approx(moving_m + delta * TRAIL_MOVING_S, rel=1e-12)
    pace, gap, tap_pace = r.averages()
    assert pace == gap == pytest.approx(ELAPSED_S / 8000.0, rel=1e-12)
    assert tap_pace == pytest.approx(ELAPSED_S / (moving_m + delta * TRAIL_MOVING_S), rel=1e-12)
    pace, gap, tap_pace = r.averages(moving=True)
    assert pace == gap == pytest.approx((ELAPSED_S - STOPPED_S) / moving_m, rel=1e-12)
    assert tap_pace == pytest.approx((ELAPSED_S - STOPPED_S) / (moving_m + delta * TRAIL_MOVING_S), rel=1e-12)

    # per km: time over the TAP-equivalent distance; road with the stand, trail, and trail with the creep
    step = p.overlay.step_tap_pace_s_per_m
    assert step[2] == pytest.approx((1000 / V + STAND_S) / 990.0, rel=1e-12)
    assert step[4] == pytest.approx(1 / (V + delta), rel=1e-12)
    assert step[6] == pytest.approx((1000 / V + CREEP * 5.0) / (994.0 + delta * 1000 / V), rel=1e-12)
    assert p.overlay.tap_m[-1] == pytest.approx(r.tap_m, rel=1e-12) and np.all(np.diff(p.overlay.tap_m) >= 0)


def test_tap_with_p_d_solves_each_segment():
    """With p_d, delta depends on the speed: at 2.5 m/s on trail, above p_d = 2, it is 6 / 24; the 4 m after the
    creep, at 1 m/s, match a TAP of 1.5 m/s, below p_d, so delta is 6 / 12 there."""
    track, road = recording()
    tap = Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.0, surface="segments")
    r = plan(track, FLAT, PlanSettings(), tap=tap, road=road).overlay.recorded
    moving_m = 8000.0 - 10.0 - 6.0
    expected = moving_m + 0.25 * (TRAIL_MOVING_S - 10 / V) + 0.5 * 10 / V
    assert r.tap_m == pytest.approx(expected, rel=1e-12)
    w = np.linspace(0.3, 6.0, 40)
    assert np.allclose([tap.trail_speed(u) for u in tap.tap_speed(w)], w, rtol=1e-12)  # trail_speed's inverse


def test_the_grade_adjustment_and_technical_sections_but_nothing_else_of_the_plan():
    """GAP is by the plan's unbiased factor with technical sections; the target, hold, fatigue and bias change none
    of it, and the stops are where the speed says."""
    track, road = recording(lambda s: 100.0 + 40.0 * np.sin(s / 500.0))
    g = np.arange(-30.0, 31.0)
    curve = GradeCurve(grade=g, f=1.0 + 0.03 * g + 0.0012 * g**2)
    tech = ((4000.0, 5000.0, 0.3),)
    tap = Tap(offset=6.0, k=12.0, slow=12.0, p_d=0.0, surface="segments")
    base = plan(track, curve, PlanSettings(technical=tech), tap=tap, road=road)
    r = base.overlay.recorded
    assert r.flat_m == base.flat_m  # the plan's flat-equivalent distance, technical sections included
    seg_f = 0.5 * (base.factor[:-1] + base.factor[1:])
    dist, t = base.profile.distance, base.profile.time_s
    moving = np.diff(dist) / np.diff(t) >= STOPPED_M_PER_S
    assert r.moving_flat_m == pytest.approx(np.sum((seg_f * np.diff(dist))[moving]), rel=1e-12)
    assert r.moving_s == pytest.approx(ELAPSED_S - STOPPED_S, abs=1e-9)
    for s in (PlanSettings(technical=tech, target=("time", 1000.0), hold="tap", fatigue_per_h=0.05, bias=0.02),
              PlanSettings(technical=tech, target=("tap", 0.4), hold="pace", split_pct=5.0)):  # fmt: skip
        other = plan(track, curve, s, tap=tap, road=road).overlay
        assert vars(other.recorded) == vars(r)
        assert np.array_equal(other.tap_m, base.overlay.tap_m)
    untouched = plan(track, curve, PlanSettings(), tap=tap, road=road).overlay.recorded
    assert untouched.flat_m < r.flat_m and untouched.elapsed_s == r.elapsed_s


def test_without_a_tap_no_tap_and_without_times_nothing():
    track, road = recording()
    ov = plan(track, FLAT, PlanSettings()).overlay
    assert ov.recorded.tap_m is None and ov.recorded.averages()[2] is None and ov.recorded.averages(True)[2] is None
    assert ov.tap_m is None and ov.step_tap_pace_s_per_m is None
    assert ov.recorded.moving_s == pytest.approx(ELAPSED_S - STOPPED_S, abs=1e-9)
    untimed = Track(lat=track.lat, lon=track.lon, ele=track.ele, time=np.full(len(track.lat), np.nan))
    tap = Tap(offset=6.0, k=12.0, slow=12.0, p_d=0.0, surface="segments")
    p = plan(untimed, FLAT, PlanSettings(), tap=tap, road=road)
    assert not p.timed and p.overlay is None
    assert plan(track, FLAT, PlanSettings(reverse=True), tap=tap, road=road).overlay is None  # reversed: no times
