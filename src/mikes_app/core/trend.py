"""Trend in per-session baselines: a local-level model (random-walk level plus per-session scatter).

    y_i = mu(t_i) + eps_i,   eps ~ N(0, s2);   mu(t + D) = mu(t) + eta,   eta ~ N(0, q D)

The Kalman filter and RTS smoother are exact for irregular spacing D (days). In steady state the filter is an
exponential average, which is how a bandwidth tau maps onto q / s2.
"""

from dataclasses import dataclass

import numpy as np
from hrmodel.sessions import to_days
from scipy.optimize import minimize_scalar


def _filter(t, y, lam):
    """Filter with s2 = 1 and q = lam. Diffuse start: the first observation sets the level."""
    n = len(y)
    m, P = np.empty(n), np.empty(n)
    v, F = np.full(n, np.nan), np.full(n, np.nan)
    m[0], P[0] = y[0], 1.0
    for i in range(1, n):
        Pp = P[i - 1] + lam * (t[i] - t[i - 1])
        F[i] = Pp + 1.0
        v[i] = y[i] - m[i - 1]
        K = Pp / F[i]
        m[i] = m[i - 1] + K * v[i]
        P[i] = Pp / F[i]  # Pp * (1 - K)
    return m, P, v, F


def _profile(t, y, lam):
    """Filter output and the log likelihood maximized over s2 (which scales every variance)."""
    m, P, v, F = _filter(t, y, lam)
    s2 = np.mean(v[1:] ** 2 / F[1:])
    ll = -0.5 * np.sum(np.log(2 * np.pi * s2 * F[1:]) + 1)
    return m, P, v, F, s2, ll


def _spacing(t):
    d = np.diff(t)
    d = d[d > 0]
    return float(np.median(d)) if len(d) else 1.0


def tau_to_ratio(tau_days, spacing_days):
    """q / s2 whose steady-state filter gain, at the given session spacing, equals an exponential average with
    time constant tau_days: gain K = 1 - exp(-spacing / tau)."""
    K = -np.expm1(-spacing_days / tau_days)
    return K**2 / ((1 - K) * spacing_days)


def ratio_to_tau(lam, spacing_days):
    a = lam * spacing_days
    K = (-a + np.sqrt(a * a + 4 * a)) / 2
    return -spacing_days / np.log1p(-K)


@dataclass
class Trend:
    t: np.ndarray  # days since the epoch, ascending
    y: np.ndarray
    s2: float  # per-session scatter variance (bpm^2)
    q: float  # level variance added per day (bpm^2 / day)
    tau_days: float  # equivalent exponential-average time constant
    loglik: float
    mean: np.ndarray  # filtered level after each session
    var: np.ndarray
    smooth_mean: np.ndarray  # smoothed level, using all sessions
    smooth_var: np.ndarray
    innov: np.ndarray  # one-step-ahead forecast error of each session (nan for the first)
    innov_var: np.ndarray
    ratio: float = np.nan  # q / s2

    def forecast(self, date):
        """(mean, var) of a new session's baseline on `date`: level variance grows by q per day after the
        last session, plus the per-session scatter s2."""
        H = max(0.0, to_days(date)[0] - self.t[-1])
        return float(self.mean[-1]), float(self.var[-1] + self.q * H + self.s2)

    def level_at(self, dates):
        """The smoothed level at other dates: straight between sessions (a random walk's mean given its
        neighbours), held flat before the first and after the last."""
        return np.interp(to_days(dates), self.t, self.smooth_mean)

    @property
    def z(self):
        """Standardized one-step-ahead errors (sessions after the first)."""
        return self.innov[1:] / np.sqrt(self.innov_var[1:])

    @property
    def z_sd(self):
        return float(np.std(self.z))

    @property
    def coverage68(self):
        """Fraction of sessions inside their own 68 % forecast interval."""
        return float(np.mean(np.abs(self.z) < 1.0))


def fit_trend(dates, y, tau_days=None, ratio=None):
    """Local-level trend of y (baselines) at dates. tau_days None: the timescale by maximum likelihood;
    otherwise mapped from tau_days at the median session spacing; ``ratio`` (q / s2) instead holds it as given. The
    scatter variance is always the maximum likelihood value."""
    t = to_days(dates)
    y = np.asarray(y, float)
    o = np.argsort(t, kind="stable")
    t, y = t[o], y[o]
    if len(y) < 3:
        raise ValueError("a trend needs at least three sessions")
    sp = _spacing(t)
    if ratio is not None:
        lam = float(ratio)
    elif tau_days is None:
        r = minimize_scalar(lambda u: -_profile(t, y, 10.0**u)[5], bounds=(-6.0, 3.0), method="bounded")
        lam = 10.0**r.x
    else:
        lam = tau_to_ratio(tau_days, sp)
    m, P, v, F, s2, ll = _profile(t, y, lam)
    q = lam * s2
    ms, Ps = m.copy(), P.copy()
    for i in range(len(y) - 2, -1, -1):
        Pp = P[i] + lam * (t[i + 1] - t[i])
        C = P[i] / Pp
        ms[i] = m[i] + C * (ms[i + 1] - m[i])
        Ps[i] = P[i] + C * C * (Ps[i + 1] - Pp)
    return Trend(
        t=t,
        y=y,
        s2=float(s2),
        q=float(q),
        tau_days=float(ratio_to_tau(lam, sp)),
        loglik=float(ll),
        mean=m,
        var=P * s2,
        smooth_mean=ms,
        smooth_var=Ps * s2,
        innov=v,
        innov_var=F * s2,
        ratio=lam,
    )
