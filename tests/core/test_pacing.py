"""Pacing against goldens written by the legacy calculator (tests/tools/make_pacing_goldens.py), plus the
interval invariants."""

import json
import subprocess
import sys
from dataclasses import replace
from functools import cache
from pathlib import Path

import numpy as np
import pytest

from mikes_app.core import pacing
from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import read_gpx
from mikes_app.core.pacing import PlanSettings, build_profile, plan, total_gain

DATA = Path(__file__).parent.parent / "data"
GOLDENS = json.loads((DATA / "pacing_goldens.json").read_text())
POINTS = np.load(DATA / "pacing_points.npz")
RTOL = 1e-12

METRICS = (
    "distance_m", "flat_m", "gain_m", "grade_min", "grade_max", "time_s", "avg_pace_s_per_m", "avg_speed_m_per_s",
    "avg_gap_s_per_m", "initial_gap_s_per_m", "final_gap_s_per_m", "fatigue_per_h", "default_time_s",
)  # fmt: skip


@cache
def track_of(name):
    return read_gpx(DATA / name)


def settings_of(g):
    s = dict(g["settings"])
    s["target"] = tuple(s["target"]) if s["target"] else None
    s["technical"] = tuple(tuple(t) for t in s["technical"])
    return PlanSettings(**s)


@cache
def golden_plan(name):
    g = GOLDENS[name]
    track, wps = track_of(g["gpx"])
    return plan(track, GradeCurve.load(g["curve"]), settings_of(g), wps)


def close(actual, expected, rtol=RTOL):
    np.testing.assert_allclose(np.asarray(actual, float), np.asarray(expected, float), rtol=rtol, atol=0)


# ---------------------------------------------------------------- bitwise against ElevationProfile


@pytest.mark.parametrize("gpx", ["Escarpment_Race.gpx", "gpx_timed_outback.gpx"])
def test_profile_bitwise(gpx):
    track, _ = track_of(gpx)
    for prefix, prof in ((f"profile/{gpx}", build_profile(track)), (f"profile/{gpx}/reverse75", None)):
        prof = prof or build_profile(track, smoothing_m=75.0, reverse=True)
        for ours, theirs in (("distance", "distance"), ("elevation", "elevation"), ("grade", "grade"),
                             ("lat", "latitude"), ("lon", "longitude"), ("time_s", "time_seconds")):  # fmt: skip
            assert np.array_equal(getattr(prof, ours), POINTS[f"{prefix}/{theirs}"], equal_nan=True), (prefix, ours)


@pytest.mark.parametrize("gpx", ["Escarpment_Race.gpx", "gpx_timed_outback.gpx"])
@pytest.mark.parametrize("model", ["strava", "minetti"])
@pytest.mark.parametrize("fatigue", [0.0, 0.05])
def test_factor_and_elapsed_bitwise(gpx, model, fatigue):
    track, _ = track_of(gpx)
    p = plan(track, GradeCurve.load(model), PlanSettings(target=("time", 360.0 * 60.0), fatigue_per_h=fatigue))
    key = f"profile/{gpx}/{model}"
    assert np.array_equal(p.factor, POINTS[f"{key}/gap_factor"])
    assert np.array_equal(p.elapsed_s, POINTS[f"{key}/{fatigue}/elapsed_min_360"] * 60.0)


# ---------------------------------------------------------------- the legacy page's numbers, per configuration


@pytest.mark.parametrize("name", list(GOLDENS))
def test_metrics(name):
    p, e = golden_plan(name), GOLDENS[name]["expect"]
    for key in METRICS:
        close(getattr(p, key), e[key])
    # The page's linked fields: average GAP and pace from the target time.
    close(p.avg_gap_s_per_m, e["linked_gap_s_per_m"])
    close(p.avg_pace_s_per_m, e["linked_pace_s_per_m"])
    assert p.gain_m == total_gain(p.profile)
    assert len(p.technical_m) == len(e["technical_m"])
    if p.technical_m:
        close(p.technical_m, e["technical_m"])


@pytest.mark.parametrize("name", list(GOLDENS))
def test_per_point(name):
    p, g = golden_plan(name), GOLDENS[name]
    assert np.array_equal(p.factor, POINTS[f"{name}/factor"])
    if g["settings"]["target"] and g["settings"]["target"][0] == "time":
        assert np.array_equal(p.elapsed_s, POINTS[f"{name}/elapsed_min"] * 60.0)
    else:  # the total is derived (gap, pace, default) and so differs from the page's in the last bit
        close(p.elapsed_s, POINTS[f"{name}/elapsed_min"] * 60.0)
    if f"{name}/pace_s_per_m" in POINTS:
        # np.gradient on a nonuniform grid: the page differentiates in display units, and the 0.07 mm segment in
        # Escarpment_Race.gpx amplifies that last-bit difference to ~2e-8 of the largest value.
        tol = 1e-7 if g["gpx"] == "Escarpment_Race.gpx" else 1e-12
        for key in ("pace_s_per_m", "vspeed_m_per_s"):
            ref = POINTS[f"{name}/{key}"]
            assert np.max(np.abs(getattr(p, key) - ref)) <= tol * np.max(np.abs(ref)), key
    close(p.gap_pace_s_per_m, p.pace_s_per_m / p.factor)


@pytest.mark.parametrize("name", list(GOLDENS))
def test_splits(name):
    p, e = golden_plan(name), GOLDENS[name]["expect"]
    assert [(s.kind, s.name) for s in p.splits] == [(r["kind"], r["name"]) for r in e["splits"]]
    for s, r in zip(p.splits, e["splits"]):
        close(s.distance_m, r["distance_m"])
        close(s.elapsed_s, r["elapsed_s"])
        if s.kind == "passing":
            assert s.gain_m is None and s.duration_s is None and s.pace_s_per_m is None
            continue
        close(s.gain_m, r["gain_m"])
        close(s.duration_s, r["duration_s"])
        if r["pace_s_per_m"] is None:
            assert s.pace_s_per_m is None
        else:
            close(s.pace_s_per_m, r["pace_s_per_m"])


@pytest.mark.parametrize("name", list(GOLDENS))
def test_steps_and_overlay(name):
    p, g = golden_plan(name), GOLDENS[name]
    e = g["expect"]
    for key in ("edges_m", "factor", "pace_s_per_m", "vspeed_m_per_s"):
        close(getattr(p.steps, key), e["steps"][key])
    if "gap_pace_s_per_m" in e["steps"]:
        # Averages of the per-point GAP pace, so they inherit its gradient roundoff (see test_per_point).
        close(
            p.steps.gap_pace_s_per_m,
            e["steps"]["gap_pace_s_per_m"],
            1e-8 if g["gpx"] == "Escarpment_Race.gpx" else RTOL,
        )
    if "overlay" not in e:
        assert p.overlay is None
        return
    for key, ref in e["overlay"].items():
        actual = np.asarray(getattr(p.overlay, key), float)
        ref = np.asarray(ref, float)
        assert np.array_equal(np.isnan(actual), np.isnan(ref)), key
        ok = ~np.isnan(ref)
        close(actual[ok], ref[ok])


def test_golden_grid_covers_the_controls():
    s = [g["settings"] for g in GOLDENS.values()]
    assert {x["split_mode"] for x in s} == set(pacing.SPLIT_MODES)
    assert {x["split_unit"] for x in s} == {"mi", "km"}
    assert {g["curve"] for g in GOLDENS.values()} == {"strava", "minetti"}
    assert {x["target"][0] if x["target"] else None for x in s} == {"time", "pace", "gap", None}
    assert any(x["reverse"] and x["technical"] for x in s) and any(x["bias"] for x in s)
    assert any(x["split_pct"] for x in s) and any(x["fatigue_per_h"] for x in s)
    assert any("overlay" in g["expect"] for g in GOLDENS.values())
    assert any(r["kind"] == "passing" for g in GOLDENS.values() for r in g["expect"]["splits"])


def test_waypoint_visits():
    p = golden_plan("timed")
    names = [n for _, n in p.waypoint_marks]
    assert names.count("Bridge") == 2 and names.count("Summit") == 1 and "Elsewhere" not in names


# ---------------------------------------------------------------- intervals


def wobbly_curve(k=60, identical=False):
    """A curve on grades -20..20 % with k draws that tilt it, so uphill and downhill trade off between draws."""
    g = np.arange(-20.0, 21.0)
    f = 1.0 + 0.035 * g + 0.0015 * g**2
    if identical:
        draws = np.tile(f, (k, 1))
    else:
        rng = np.random.default_rng(3)
        draws = f * (1.0 + np.outer(rng.normal(0, 0.03, k), g / 20.0) + rng.normal(0, 0.01, (k, 1)))
    return GradeCurve(grade=g, f=f, draws=draws)


ESC = "Escarpment_Race.gpx"


def run(curve, **kw):
    track, wps = track_of(ESC)
    return plan(track, curve, PlanSettings(**kw), wps)


def test_no_draws_no_intervals():
    p = run(GradeCurve.load("strava"), target=("time", 6 * 3600.0), split_mode="distance-waypoints")
    assert p.n_draws == 0
    for attr in ("elapsed_lo", "elapsed_hi", "time_ci", "avg_pace_ci", "avg_gap_ci", "flat_ci", "elapsed_draws"):
        assert getattr(p, attr) is None, attr
    for s in p.splits:
        assert (s.elapsed_lo, s.elapsed_hi, s.duration_lo, s.duration_hi) == (None,) * 4


@pytest.mark.parametrize("target", [("time", 6 * 3600.0), ("pace", 0.4), ("gap", 0.33)])
def test_identical_draws_give_zero_width(target):
    curve = wobbly_curve(identical=True)
    p = run(curve, target=target, fatigue_per_h=0.04, bias=0.01, technical=((2000.0, 5000.0, 0.2),),
            split_mode="distance-waypoints")  # fmt: skip
    assert np.array_equal(p.elapsed_lo, p.elapsed_s) and np.array_equal(p.elapsed_hi, p.elapsed_s)
    assert p.time_ci == (p.time_s, p.time_s) and p.avg_gap_ci == (p.avg_gap_s_per_m, p.avg_gap_s_per_m)
    assert p.flat_ci == (p.flat_m, p.flat_m)
    for s in p.splits:
        assert s.elapsed_lo == s.elapsed_hi == s.elapsed_s
        if s.kind != "passing":
            assert s.duration_lo == s.duration_hi == s.duration_s


@pytest.mark.parametrize("fatigue,split_pct", [(0.0, 0.0), (0.05, 0.0), (0.0, 12.0)])
def test_time_target_pinches_at_start_and_finish(fatigue, split_pct):
    T = 6 * 3600.0
    curve = wobbly_curve()
    p = run(curve, target=("time", T), fatigue_per_h=fatigue, split_pct=split_pct, technical=((8000.0, 9000.0, 0.3),))
    assert p.n_draws == 60
    close(p.elapsed_draws[:, -1], np.full(60, T))
    assert np.all(p.elapsed_draws[:, 0] == 0.0)
    assert p.elapsed_lo[0] == p.elapsed_hi[0] == 0.0
    assert p.elapsed_lo[-1] == p.elapsed_hi[-1]
    assert p.time_ci[0] == p.time_ci[1] == T
    assert p.splits[-1].elapsed_lo == p.splits[-1].elapsed_hi
    mid = len(p.elapsed_s) // 2
    assert p.elapsed_hi[mid] - p.elapsed_lo[mid] > 1.0  # the tilt moves time between climbs and descents
    # The by-product is the average GAP that T requires, per draw.
    flats = np.array([pacing._effort(pacing._adjust(f, p.profile.grade, p.profile.distance, 0.0, p.technical_m),
                                     p.profile.distance) for f in curve.draws_at(p.profile.grade)])  # fmt: skip
    close(p.avg_gap_ci, np.quantile(T / flats, [0.16, 0.84]))
    close(p.flat_ci, np.quantile(flats, [0.16, 0.84]))
    assert sum(s.duration_lo <= s.duration_s <= s.duration_hi for s in p.splits) >= len(p.splits) - 2


def test_gap_target_finish_interval():
    gap = 0.36  # s/m
    curve = wobbly_curve()
    p = run(curve, target=("gap", gap), level=0.9, bias=-0.01)
    dist = p.profile.distance
    adjusted = [np.maximum(0.01, f - 0.01 * p.profile.grade) for f in curve.draws_at(p.profile.grade)]
    flats = np.array([np.sum(0.5 * (f[:-1] + f[1:]) * np.diff(dist)) for f in adjusted])
    close(p.time_ci, np.percentile(gap * flats, [5.0, 95.0]))
    close(p.elapsed_draws[:, -1], gap * flats)
    width = p.elapsed_hi - p.elapsed_lo
    n = len(width)
    assert width[0] == 0.0 and width[n // 4] < width[n // 2] < width[-1]  # grows along the route
    assert p.avg_gap_ci == pytest.approx((gap, gap), rel=1e-12)
    close(p.avg_pace_ci, np.array(p.time_ci) / p.distance_m)
    assert p.target_kind == "gap"


PACE_ATTRS = ("pace_lo", "pace_hi", "step_pace_lo", "step_pace_hi")


def test_pace_interval_needs_draws():
    p = run(GradeCurve.load("strava"), target=("time", 6 * 3600.0))
    assert all(getattr(p, a) is None for a in PACE_ATTRS)


@pytest.mark.parametrize("target", [("time", 6 * 3600.0), ("gap", 0.33)])
def test_identical_draws_give_zero_width_pace(target):
    p = run(wobbly_curve(identical=True), target=target, fatigue_per_h=0.04, technical=((2000.0, 5000.0, 0.2),))
    assert np.array_equal(p.pace_lo, p.pace_s_per_m) and np.array_equal(p.pace_hi, p.pace_s_per_m)
    close(p.step_pace_lo, p.steps.pace_s_per_m)
    close(p.step_pace_hi, p.steps.pace_s_per_m)


def test_pace_interval_is_each_draws_own_pace():
    # Without fatigue, a GAP target makes each draw's elapsed time gap x its own cumulative flat-equivalent distance,
    # so its pace follows from its factors alone, independently of the time allocation.
    gap = 0.36
    curve = wobbly_curve()
    p = run(curve, target=("gap", gap), level=0.9)
    dist, edges = p.profile.distance, p.steps.edges_m
    cum = np.array(
        [np.r_[0.0, np.cumsum(0.5 * (f[:-1] + f[1:]) * np.diff(dist))] for f in curve.draws_at(p.profile.grade)]
    )
    point = np.gradient(gap * cum, dist, axis=1)
    # The two routes to elapsed time round differently, which a gradient over a near-zero segment magnifies.
    h = np.diff(dist)
    ok = np.r_[True, h > 1.0] & np.r_[h > 1.0, True]
    assert ok.mean() > 0.95
    close(p.pace_lo[ok], np.quantile(point, 0.05, axis=0)[ok], 1e-9)
    close(p.pace_hi[ok], np.quantile(point, 0.95, axis=0)[ok], 1e-9)
    per_bin = gap * np.diff([np.interp(edges, dist, c) for c in cum], axis=1) / np.diff(edges)
    close(p.step_pace_lo, np.quantile(per_bin, 0.05, axis=0), 1e-9)
    close(p.step_pace_hi, np.quantile(per_bin, 0.95, axis=0), 1e-9)
    assert np.all(p.pace_lo <= p.pace_hi) and np.all(p.step_pace_lo < p.step_pace_hi)


def test_pace_band_does_not_pinch_under_a_fixed_time():
    p = run(wobbly_curve(), target=("time", 6 * 3600.0), fatigue_per_h=0.03)
    assert p.elapsed_hi[0] - p.elapsed_lo[0] == 0.0 and p.elapsed_hi[-1] - p.elapsed_lo[-1] == 0.0
    width = p.pace_hi - p.pace_lo
    assert width[0] > 0.0 and width[-1] > 0.0 and np.all(width >= 0.0)
    step_width = p.step_pace_hi - p.step_pace_lo
    assert step_width[0] > 0.0 and step_width[-1] > 0.0
    wide = run(wobbly_curve(), target=("time", 6 * 3600.0), fatigue_per_h=0.03, level=0.95)
    assert np.all(wide.pace_lo <= p.pace_lo) and np.all(wide.pace_hi >= p.pace_hi)


def test_outside_support_fraction():
    p = run(wobbly_curve(), target=("time", 6 * 3600.0))
    g, d = p.profile.grade, p.profile.distance
    out = (np.abs(g) > 20.0).astype(float)
    assert 0.0 < p.outside_support < 1.0
    assert p.outside_support == pytest.approx(np.sum(0.5 * (out[:-1] + out[1:]) * np.diff(d)) / d[-1], rel=1e-12)
    assert run(GradeCurve.load("minetti"), target=("time", 6 * 3600.0)).outside_support < p.outside_support


# ---------------------------------------------------------------- settings and plumbing


def test_target_kinds_are_linked():
    curve = GradeCurve.load("strava")
    by_time = run(curve, target=("time", 20000.0), fatigue_per_h=0.03)
    by_pace = run(curve, target=("pace", by_time.avg_pace_s_per_m), fatigue_per_h=0.03)
    by_gap = run(curve, target=("gap", by_time.avg_gap_s_per_m), fatigue_per_h=0.03)
    for p in (by_pace, by_gap):
        close(p.time_s, 20000.0)
        close(p.elapsed_s, by_time.elapsed_s, 1e-12)
    assert (by_time.target_kind, by_pace.target_kind, by_gap.target_kind) == ("time", "pace", "gap")
    default = run(curve)
    assert default.target_kind == "time" and default.time_s == default.default_time_s


def test_reverse_mirrors_technical_sections():
    curve = GradeCurve.load("strava")
    fwd = run(curve, target=("time", 20000.0), technical=((3000.0, 6000.0, 0.5),))
    rev = run(curve, target=("time", 20000.0), technical=((3000.0, 6000.0, 0.5),), reverse=True)
    D = rev.distance_m
    assert rev.technical_m == [(D - 6000.0, D - 3000.0, 0.5)]
    # The same stretch of terrain carries the penalty in both directions.
    inside = (rev.profile.distance >= D - 6000.0) & (rev.profile.distance <= D - 3000.0)
    plain = run(curve, target=("time", 20000.0), reverse=True)
    close(rev.factor[inside], plain.factor[inside] * 1.5)
    assert np.array_equal(rev.factor[~inside], plain.factor[~inside])
    assert fwd.technical_m == [(3000.0, 6000.0, 0.5)]


def test_parse_technical():
    assert pacing.parse_technical("3.2-4.5 20\n\n 10 - 11: -10% ", "km") == [
        (3200.0, 4500.0, 0.2),
        (10000.0, 11000.0, -0.1),
    ]
    mi = pacing.UNIT_M["mi"]
    assert pacing.parse_technical(".5-1,15", "mi") == [(0.5 * mi, 1.0 * mi, 0.15)]
    for bad, msg in (("4-3 10", "end must be after start"), ("1-2 -100", "above -100"), ("x", "expected")):
        with pytest.raises(ValueError, match=msg):
            pacing.parse_technical(bad)


def test_settings_validation():
    base = PlanSettings()
    for bad in (dict(target=("speed", 3.0)), dict(target=("time", -1.0)), dict(split_unit="ft"),
                dict(split_mode="laps"), dict(technical=((5.0, 1.0, 0.1),)), dict(level=1.0)):  # fmt: skip
        with pytest.raises(ValueError):
            replace(base, **bad).validate()


def test_bias_floor():
    p = run(GradeCurve.load("strava"), target=("time", 20000.0), bias=-0.2)
    assert p.factor.min() == 0.01


def test_too_short_track():
    track, _ = track_of(ESC)
    one = replace(track, lat=track.lat[:1], lon=track.lon[:1], ele=track.ele[:1], time=track.time[:1])
    with pytest.raises(ValueError, match="fewer than 2"):
        build_profile(one)


def test_pacing_and_gpx_import_only_numpy():
    code = (
        "import sys; import mikes_app.core.pacing, mikes_app.core.gpx; "
        "print(' '.join(sorted({m.split('.')[0] for m in sys.modules} - set(sys.stdlib_module_names))))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    assert set(out) <= {"__main__", "numpy", "mikes_app", "_distutils_hack"}, out
