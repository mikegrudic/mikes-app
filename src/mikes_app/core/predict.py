"""HR prediction for a planned session: the model run under every ensemble draw, each with its own baseline drawn
from the trend forecast.

The draws are returned, not just bands, so any functional of the trace (a step's mean or peak, time above a
threshold) gets its interval from the same draws. The baseline shift is common to the whole trace, so these
intervals are not the per-sample bands combined.

Not modeled: heat, altitude, and how the session is actually executed.
"""

import dataclasses
from dataclasses import dataclass
from datetime import UTC, date, datetime

import numpy as np
from hrmodel.sessions import make_session, to_days
from scipy.special import ndtr

from .trend import fit_trend
from .workouts import Settings, flatten

LEVELS = (68, 95)
MIN_TAIL = 5  # a band level needs at least this many draws beyond each edge (as Ensemble.band)
Z95 = 1.959963984540054


@dataclass(eq=False)
class Prediction:
    t: np.ndarray  # s
    draws: np.ndarray  # (K, T) bpm
    h: np.ndarray  # (K,) baseline of each draw
    baseline_mean: float
    baseline_sd: float  # 0 for a manual baseline
    horizon_days: float | None  # from the fit's last session; None for a manual baseline
    levels: list[int]  # band levels the ensemble supports


# ---------------------------------------------------------------- planned sessions


def plan_from_workout(workout, settings=Settings(), hr0=np.nan):
    """(planned Session, Flat). hr0 NaN starts each draw at its own baseline (at rest)."""
    flat = flatten(workout, settings)
    hr = np.full(len(flat.t), np.nan)
    hr[0] = hr0
    return make_session(flat.t, hr, flat.channels, id="planned", sport=workout.sport), flat


def step_bounds(t, ends_s):
    """Sample index where each step starts, then len(t), for steps ending at the times ends_s. A sample belongs
    to the step holding the middle of the second it closes; sample 0 belongs to the first step."""
    mid = 0.5 * (t[:-1] + t[1:])
    j = np.r_[0, np.minimum(np.searchsorted(ends_s, mid, "right"), len(ends_s) - 1)]
    return np.r_[0, np.searchsorted(j, np.arange(1, len(ends_s)), "left"), len(t)]


def plan_from_route(plan, hr0=np.nan, trail=None):
    """(planned Session, step bounds) along a pacing plan (pacing.Plan) at 1 Hz: speed is the distance covered in
    each second of the plan's elapsed times (``Plan.clock``, so 0 through an aid-station stop), grade the plan's
    grade at the middle of that second. Steps are the plan's splits (waypoint passings excluded). ``trail`` (per
    segment of the plan's profile) adds the channel "trail" the joint model reads, by the segment at the middle of
    each second."""
    el, at = plan.clock()
    dist = plan.profile.distance
    T = float(el[-1])
    t = np.unique(np.r_[np.arange(0.0, T), T])
    d = np.interp(t, el, at)
    v = np.diff(d) / np.diff(t)
    mid = np.interp(0.5 * (t[:-1] + t[1:]), el, at)
    g = np.interp(mid, dist, plan.profile.grade)
    hr = np.full(len(t), np.nan)
    hr[0] = hr0
    ch = {"v": np.r_[v[0], v], "g": np.r_[g[0], g]}
    if trail is not None:
        on = np.asarray(trail, float)[np.clip(np.searchsorted(dist, mid, "right") - 1, 0, len(dist) - 2)]
        ch["trail"] = np.r_[on[0], on]
    s = make_session(t, hr, ch, id="planned", sport="run")
    ends = np.array([sp.elapsed_s for sp in plan.splits if sp.kind != "passing"])
    return s, step_bounds(t, ends)


def graded_distance(session, f):
    """Grade-adjusted distance (m) of a planned session, sum of v f dt, with ``f`` the grade factor at each sample;
    sample i covers the second ending at t[i]."""
    return float(np.sum((session.channels["v"] * f)[1:] * np.diff(session.t)))


# ---------------------------------------------------------------- prediction


def as_datetime(d):
    """A calendar date is taken at noon UTC."""
    if isinstance(d, date) and not isinstance(d, datetime):
        return datetime(d.year, d.month, d.day, 12, tzinfo=UTC)
    return d


def baseline_trend(fit, tau_days=None):
    """Local-level trend of the fit's per-session baselines (mean over segments), sessions without a date left
    out. tau_days None: the timescale by maximum likelihood."""
    keep = [i for i, d in enumerate(fit.dates) if d is not None]
    return fit_trend([fit.dates[i] for i in keep], [float(np.mean(fit.h[i])) for i in keep], tau_days)


def supported_levels(n_draws):
    return [lv for lv in LEVELS if not n_draws * ((1 - lv / 100) / 2) < MIN_TAIL]


def predict_hr(model, fit, session, when, *, baseline=None, trend=None, seed=0, extra=None):
    """Modeled HR of a planned session under every draw of fit.ensemble.

    Baseline: the trend forecast for `when`, shifted for each draw by that draw's typical-baseline offset
    (ens.h_typ[k] - ens.h_typ_hat), which carries the anticorrelation between baseline and gain without
    refitting baselines per draw, plus a normal draw with the forecast's variance. A manual baseline (bpm)
    replaces the forecast, variance and shift included. trend: the baselines' Trend (default baseline_trend(fit));
    its baselines must be under the fit's parameters. A NaN session.hr[0] starts each draw at its baseline.
    ``extra`` is added to the baseline: per sample (T,), or per draw and sample (K, T)."""
    ens = fit.ensemble
    if ens is None or not len(ens.draws):
        raise ValueError("the fit has no parameter draws (bootstrap or jackknife), so it gives no intervals")
    if (fit.model_name, fit.model_version) != (model.name, model.version):
        raise ValueError(
            f"the fit was made with {fit.model_name} v{fit.model_version}, not {model.name} v{model.version}"
        )
    missing = set(model.channels) - set(session.channels)
    if missing:
        raise ValueError(f"the planned session lacks channels {sorted(missing)} that {model.name} reads")
    K = len(ens.draws)
    if baseline is None:
        tr = trend or baseline_trend(fit)
        when = as_datetime(when)
        mean, var = tr.forecast(when)
        shift = np.zeros(K) if ens.h_typ is None else np.asarray(ens.h_typ) - ens.h_typ_hat
        z = np.random.default_rng(seed).standard_normal(K)
        h = mean + shift + np.sqrt(var) * z
        sd, horizon = float(np.sqrt(var)), max(0.0, to_days(when)[0] - tr.t[-1])
    else:
        mean, sd, horizon = float(baseline), 0.0, None
        h = np.full(K, mean)
    n = len(session.t)
    draws = np.empty((K, n))
    for k in range(K):
        hk = np.full(n, h[k]) if extra is None else h[k] + (extra[k] if np.ndim(extra) == 2 else extra)
        s = session
        if np.isnan(session.hr[0]):
            hr = session.hr.copy()
            hr[0] = hk[0]
            s = dataclasses.replace(session, hr=hr)
        draws[k] = model.predict(ens.draws[k], hk, s)
    return Prediction(session.t, draws, h, float(mean), sd, horizon, supported_levels(K))


# ---------------------------------------------------------------- summaries


def interval(samples, levels):
    """{"mid": median, level: (lo, hi), ...} over the first axis of samples."""
    samples = np.asarray(samples, float)
    out = {"mid": np.median(samples, axis=0)}
    for lv in levels:
        tail = (1 - lv / 100) / 2
        lo, hi = np.percentile(samples, [100 * tail, 100 * (1 - tail)], axis=0)
        out[lv] = (lo, hi)
    return out


def outer_band(draws, sd, levels, iters=40):
    """{level: (lo, hi)} per sample of draws (K, n) with independent N(0, sd^2) noise added to each sample: the
    quantiles of the equal mixture of normals centred on the draws, by bisection. This is where a single
    recorded sample is expected to fall, so it applies per sample only, never to step means or peaks."""
    draws = np.asarray(draws, float)
    out = {}
    for lv in levels:
        tail = (1 - lv / 100) / 2
        edges = []
        for p in (tail, 1 - tail):
            a = draws.min(0) - 8 * sd
            b = draws.max(0) + 8 * sd
            for _ in range(iters):
                m = 0.5 * (a + b)
                below = ndtr((m - draws) / sd).mean(0) < p
                a = np.where(below, m, a)
                b = np.where(below, b, m)
            edges.append(0.5 * (a + b))
        out[lv] = tuple(edges)
    return out


def step_stats(pred, bounds):
    """Per step: {"mean": interval, "peak": interval} of the time-weighted mean and the peak HR over each draw.
    A step with no samples of positive length gets None."""
    w = np.diff(pred.t, prepend=pred.t[0])
    out = []
    for a, b in zip(bounds[:-1], bounds[1:]):
        ww = w[a:b]
        if b <= a or ww.sum() <= 0:
            out.append(None)
            continue
        x = pred.draws[:, a:b]
        out.append({"mean": interval(x @ ww / ww.sum(), pred.levels), "peak": interval(x.max(1), pred.levels)})
    return out


def time_above(pred, threshold):
    """Interval of the seconds spent above threshold (bpm)."""
    return interval((pred.draws > threshold) @ np.diff(pred.t, prepend=pred.t[0]), pred.levels)


def baseline_backtest(fit, trend=None):
    """Calibration of the baseline forecast: each session's fitted baseline against the trend's one-step-ahead
    forecast from the sessions before it. The shared parameters stay at their fitted values (and the trend's two
    variances are fitted to all sessions), so this tests the baseline forecast alone, not the HR prediction.
    trend: as for predict_hr."""
    tr = trend or baseline_trend(fit)
    z = tr.z
    return {
        "n": len(z),
        "coverage68": float(np.mean(np.abs(z) < 1.0)),
        "coverage95": float(np.mean(np.abs(z) < Z95)),
        "z_sd": tr.z_sd,
        "t_days": tr.t[1:],
        "baseline": tr.y[1:],
        "forecast": (tr.y - tr.innov)[1:],
        "forecast_sd": np.sqrt(tr.innov_var[1:]),
        "tau_days": tr.tau_days,
    }
