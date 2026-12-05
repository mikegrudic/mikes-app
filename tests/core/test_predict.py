"""HR prediction on a fit made from synthetic runs: baselines, bands, summaries, the backtest, route plans."""

import dataclasses
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.stats import norm

from mikes_app.core import pacing
from mikes_app.core.curves import builtin
from mikes_app.core.fit import Ensemble, fit, jackknife
from mikes_app.core.gpx import Track
from mikes_app.core.models import RidePowerModel, RunGapModel
from mikes_app.core.predict import (
    baseline_backtest,
    baseline_trend,
    interval,
    outer_band,
    plan_from_route,
    plan_from_workout,
    predict_hr,
    step_stats,
    supported_levels,
    time_above,
)
from mikes_app.core.sessions import make_session
from mikes_app.core.workouts import Settings, parse_workout

RUN = RunGapModel()
TRUE = np.array([12.0, 45.0, 0.02, 2.3, 700.0, 4.0, 15.0, 14.0])
SLOW = {"d": 0.02, "p_d": 2.3, "tau_w": 700.0}  # held, so the fit needs no multistart
T0 = datetime(2026, 1, 1, 7, tzinfo=UTC)
MI = 1609.344
S = Settings()
WORKOUT = "10min easy\n4x\n  3min @ 6:30/mi\n  2min jog\n5min @ 8:00/mi +3%\n"


def synth_runs(n, seed):
    """Half-hour runs simulated at TRUE; baselines drift slowly around 60 bpm, sessions every 3 days."""
    rng = np.random.default_rng(seed)
    out, level = [], 60.0
    for i in range(n):
        t = np.arange(1800.0)
        g = 6 * np.sin(2 * np.pi * t / 600 + rng.uniform(0, 6))
        v = np.repeat(rng.uniform(2.0, 3.8, 10), 180)
        level += rng.normal(0, 0.7)
        s = make_session(t, np.r_[110.0, np.full(1799, np.nan)], {"v": v, "g": g}, id=f"r{i}",
                         start=T0 + timedelta(days=3 * i))  # fmt: skip
        s.hr = RUN.predict(TRUE, np.full(1800, level + rng.normal(0, 1.5)), s) + rng.normal(0, 1.0, 1800)
        out.append(s)
    return out


@pytest.fixture(scope="module")
def fitted():
    f = fit(RUN, synth_runs(14, 0), fix=SLOW)
    f.ensemble = jackknife(f, n_draws=200)
    return f


def last_date(f):
    return max(f.dates)


def fixed(f, k=40):
    """The fit with k identical draws at its best values."""
    ens = Ensemble(f.theta, np.tile(f.theta, (k, 1)), f.names, "test", f.n_sessions, f.h_typ, np.full(k, f.h_typ))
    return dataclasses.replace(f, ensemble=ens)


def workout():
    w, errors = parse_workout(WORKOUT, "run")
    assert not errors
    return w


def test_manual_baseline_with_identical_draws_is_the_model(fitted):
    f = fixed(fitted)
    s, flat = plan_from_workout(workout(), S)
    pred = predict_hr(RUN, f, s, last_date(f), baseline=62.0)
    started = dataclasses.replace(s, hr=np.r_[62.0, s.hr[1:]])
    direct = RUN.predict(f.theta, np.full(len(s.t), 62.0), started)
    assert np.array_equal(pred.draws, np.tile(direct, (40, 1)))
    assert pred.baseline_sd == 0 and pred.horizon_days is None and pred.levels == [68]
    band = interval(pred.draws, pred.levels)
    assert np.array_equal(band[68][0], band[68][1]) and np.array_equal(band["mid"], direct)
    # an explicit starting HR is kept
    s2, _ = plan_from_workout(workout(), S, hr0=95.0)
    pred2 = predict_hr(RUN, f, s2, last_date(f), baseline=62.0)
    assert pred2.draws[0, 0] == 95.0 and np.array_equal(
        pred2.draws[0], RUN.predict(f.theta, np.full(len(s.t), 62.0), s2)
    )


def test_forecast_baseline_carries_each_draws_offset(fitted):
    s, _ = plan_from_workout(workout(), S)
    when = last_date(fitted) + timedelta(days=10)
    pred = predict_hr(RUN, fitted, s, when, seed=3)
    tr = baseline_trend(fitted)
    mean, var = tr.forecast(when)
    ens = fitted.ensemble
    z = np.random.default_rng(3).standard_normal(len(ens.draws))
    assert np.allclose(pred.h, mean + (ens.h_typ - ens.h_typ_hat) + np.sqrt(var) * z)
    assert pred.baseline_mean == pytest.approx(mean) and pred.baseline_sd == pytest.approx(np.sqrt(var))
    assert pred.horizon_days == pytest.approx(10 + (T0.hour - 12) / 24, abs=1)  # a date is taken at noon UTC
    assert pred.levels == [68, 95]


def test_band_widens_with_horizon(fitted):
    s, flat = plan_from_workout(workout(), S)
    widths, sds = [], []
    for days in (1, 30, 120):
        pred = predict_hr(RUN, fitted, s, last_date(fitted) + timedelta(days=days))
        lo, hi = interval(pred.draws, pred.levels)[95]
        widths.append(float(np.median(hi - lo)))
        sds.append(pred.baseline_sd)
    assert sds[0] < sds[1] < sds[2]
    assert widths[0] < widths[1] < widths[2]


def test_summaries_agree_with_the_draws(fitted):
    s, flat = plan_from_workout(workout(), S)
    pred = predict_hr(RUN, fitted, s, last_date(fitted) + timedelta(days=5))
    stats = step_stats(pred, flat.bounds)
    assert len(stats) == len(flat.steps)
    dt = np.diff(pred.t, prepend=0.0)
    for j, st in enumerate(stats):
        a, b = flat.bounds[j], flat.bounds[j + 1]
        means = (pred.draws[:, a:b] * dt[a:b]).sum(1) / dt[a:b].sum()
        peaks = pred.draws[:, a:b].max(1)
        assert st["mean"]["mid"] == pytest.approx(np.median(means))
        assert st["mean"][95] == pytest.approx(tuple(np.percentile(means, [2.5, 97.5])))
        assert st["peak"][68] == pytest.approx(tuple(np.percentile(peaks, [16, 84])))
        # the step mean shares its baseline across samples, so its band is not the mean of per-sample bands
        assert st["mean"][68][0] <= st["mean"]["mid"] <= st["mean"][68][1]
    above = time_above(pred, 140.0)
    secs = ((pred.draws > 140.0) * dt).sum(1)
    assert above["mid"] == pytest.approx(np.median(secs))
    assert above[68] == pytest.approx(tuple(np.percentile(secs, [16, 84])))
    assert time_above(pred, 250.0)["mid"] == 0


def test_levels_the_ensemble_cannot_support_are_absent(fitted):
    assert supported_levels(30) == [] and supported_levels(40) == [68] and supported_levels(200) == [68, 95]
    s, _ = plan_from_workout(workout(), S)
    for k, levels in ((30, []), (100, [68])):
        f = dataclasses.replace(fitted, ensemble=jackknife(fitted, n_draws=k))
        pred = predict_hr(RUN, f, s, last_date(f))
        assert pred.levels == levels
        band = interval(pred.draws, pred.levels)
        assert set(band) == {"mid", *levels}
        st = step_stats(pred, np.array([0, len(s.t)]))[0]
        assert 95 not in st["mean"] and 95 not in time_above(pred, 120)
        assert set(outer_band(pred.draws[:, ::50], 3.0, pred.levels)) == set(levels)


def test_outer_band_is_the_mixture_quantile(fitted):
    s, _ = plan_from_workout(workout(), S)
    pred = predict_hr(RUN, fixed(fitted, 200), s, last_date(fitted), baseline=60.0)
    out = outer_band(pred.draws[:, ::20], 3.0, [68, 95])
    mid = pred.draws[0, ::20]
    for lv in (68, 95):
        z = norm.ppf(0.5 + lv / 200)
        assert np.allclose(out[lv][0], mid - z * 3.0, atol=1e-6)
        assert np.allclose(out[lv][1], mid + z * 3.0, atol=1e-6)
    wide = predict_hr(RUN, fitted, s, last_date(fitted) + timedelta(days=5))
    plain = interval(wide.draws[:, ::20], [95])[95]
    outer = outer_band(wide.draws[:, ::20], 3.0, [95])[95]
    assert np.all(outer[0] < plain[0]) and np.all(outer[1] > plain[1])


def test_refuses_mismatched_model_and_missing_draws(fitted):
    s, _ = plan_from_workout(workout(), S)
    with pytest.raises(ValueError, match="run_gap"):
        predict_hr(RidePowerModel(), fitted, s, last_date(fitted))
    with pytest.raises(ValueError, match="draws"):
        predict_hr(RUN, dataclasses.replace(fitted, ensemble=None), s, last_date(fitted))
    old = dataclasses.replace(fitted, model_version=0)
    with pytest.raises(ValueError, match="v0"):
        predict_hr(RUN, old, s, last_date(fitted))


def test_backtest_is_calibrated_on_a_local_level_model():
    rng = np.random.default_rng(11)
    n = 600
    gaps = rng.choice([1.0, 1.0, 2.0, 3.0, 7.0], n - 1)
    days = np.r_[0.0, np.cumsum(gaps)]
    level = 60 + np.cumsum(np.r_[0.0, rng.normal(0, np.sqrt(0.3 * gaps))])  # q = 0.3 bpm^2 / day
    y = level + rng.normal(0, 2.0, n)  # s2 = 4 bpm^2
    fake = SimpleNamespace(dates=[T0 + timedelta(days=float(d)) for d in days], h=[np.array([v]) for v in y])
    bt = baseline_backtest(fake)
    assert bt["n"] == n - 1
    sd68 = np.sqrt(0.68 * 0.32 / n)
    sd95 = np.sqrt(0.95 * 0.05 / n)
    assert abs(bt["coverage68"] - 0.68) < 3 * sd68
    assert abs(bt["coverage95"] - 0.95) < 3 * sd95
    assert np.allclose(bt["forecast"] + (bt["baseline"] - bt["forecast"]), y[1:])


def test_plan_from_route_reproduces_the_plan():
    # due north, 10 m spacing: 3 km flat, 2 km at +5 %, 3 km at -3 %
    d = np.arange(0.0, 8000.0 + 1, 10.0)
    ele = 100 + np.interp(d, [0, 3000, 5000, 8000], [0, 0, 100, 10])
    lat = 42.0 + d / 111194.93  # metres per degree of latitude on the haversine sphere
    track = Track(lat=lat, lon=np.full_like(d, -74.0), ele=ele, time=np.full_like(d, np.nan))
    plan = pacing.plan(track, builtin("strava"), pacing.PlanSettings(target=("time", 3000.0)))
    s, bounds = plan_from_route(plan)
    dist = plan.profile.distance
    assert s.t[-1] == pytest.approx(plan.time_s) and np.all(np.diff(s.t) <= 1.0)
    assert np.sum(s.channels["v"][1:] * np.diff(s.t)) == pytest.approx(dist[-1])
    d_mid = np.interp(0.5 * (s.t[:-1] + s.t[1:]), plan.elapsed_s, dist)
    inside = ((d_mid > 300) & (d_mid < 2900)) | ((d_mid > 3400) & (d_mid < 4900)) | (d_mid > 5400)
    v_plan = 1.0 / np.interp(d_mid, dist, plan.pace_s_per_m)
    assert np.allclose(s.channels["v"][1:][inside], v_plan[inside], rtol=1e-6)
    g = s.channels["g"][1:]
    assert np.allclose(g[(d_mid > 3400) & (d_mid < 4900)], 5.0, atol=0.05)
    assert np.allclose(g[d_mid > 5400], -3.0, atol=0.05)
    ends = [sp.elapsed_s for sp in plan.splits if sp.kind != "passing"]
    assert len(bounds) == len(ends) + 1 and bounds[-1] == len(s.t)
    for j, e in enumerate(ends[:-1]):
        assert s.t[bounds[j + 1]] - 1.5 < e <= s.t[bounds[j + 1]] - 0.5  # the step holding the second's middle
