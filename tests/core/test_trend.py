from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from mikes_app.core.trend import fit_trend, ratio_to_tau, tau_to_ratio


def simulate(n, q, s2, seed, mean_spacing=2.0):
    rng = np.random.default_rng(seed)
    t = np.cumsum(rng.exponential(mean_spacing, n))
    mu = 100 + np.cumsum(rng.standard_normal(n) * np.sqrt(q * np.diff(t, prepend=t[0])))
    return t, mu + rng.standard_normal(n) * np.sqrt(s2)


def test_forecast_variance_linear_in_horizon():
    t, y = simulate(60, 0.3, 4.0, 0)
    tr = fit_trend(t, y)
    v = np.array([tr.forecast(t[-1] + H)[1] for H in (0, 5, 10, 40)])
    assert np.allclose(np.diff(v) / np.diff([0, 5, 10, 40]), tr.q, rtol=1e-12)
    assert v[0] == pytest.approx(tr.var[-1] + tr.s2)
    assert tr.forecast(t[-1] + 7)[0] == tr.mean[-1]
    assert tr.forecast(t[0])[1] == v[0]  # no backcasting: earlier dates get the current forecast


def test_innovations_calibrated_and_parameters_recovered():
    t, y = simulate(3000, 0.5, 4.0, 1)
    tr = fit_trend(t, y)
    assert tr.z_sd == pytest.approx(1.0, abs=0.04)
    assert tr.coverage68 == pytest.approx(0.6827, abs=0.03)
    assert tr.q == pytest.approx(0.5, rel=0.25)
    assert tr.s2 == pytest.approx(4.0, rel=0.1)


def test_smoother():
    t, y = simulate(80, 0.3, 4.0, 2)
    tr = fit_trend(t, y)
    assert tr.smooth_mean[-1] == tr.mean[-1] and tr.smooth_var[-1] == tr.var[-1]
    assert np.all(tr.smooth_var <= tr.var + 1e-12)
    # the smoothed level moves less from session to session than the observations
    assert np.std(np.diff(tr.smooth_mean)) < np.std(np.diff(y))


def test_tau_sets_steady_state_gain():
    t = np.arange(400.0)  # daily sessions
    y = np.random.default_rng(3).normal(100, 2, len(t))
    tr = fit_trend(t, y, tau_days=10.0)
    assert tr.tau_days == pytest.approx(10.0, rel=1e-9)
    lam = tr.q / tr.s2
    Pp = tr.var[-1] / tr.s2 + lam
    assert Pp / (Pp + 1) == pytest.approx(1 - np.exp(-1 / 10.0), rel=1e-9)  # an exponential average
    for tau, sp in ((10.0, 1.0), (30.0, 3.5), (3.0, 7.0)):
        assert ratio_to_tau(tau_to_ratio(tau, sp), sp) == pytest.approx(tau, rel=1e-9)


def test_accepts_datetimes_and_unsorted_input():
    t, y = simulate(20, 0.3, 4.0, 4)
    d0 = datetime(2026, 1, 1, tzinfo=UTC)
    dates = [d0 + timedelta(days=float(x)) for x in t]
    a = fit_trend(dates[::-1], y[::-1], tau_days=20.0)
    b = fit_trend(t + (d0.timestamp() / 86400), y, tau_days=20.0)
    assert np.allclose(a.mean, b.mean) and np.allclose(a.var, b.var)
    with pytest.raises(ValueError):
        fit_trend(t[:2], y[:2])
