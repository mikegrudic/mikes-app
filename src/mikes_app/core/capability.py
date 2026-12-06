"""Capability: the fastest grade-adjusted speed a runner could hold for each duration, including durations never
run all-out, estimated from the best efforts of a set of runs.

Each of K curve shapes drawn from a population prior is lowered until it touches the set's monotone record (with
the runs' longest windows, from T_MIN up); the estimate is the pointwise median of those curves. The band comes
from a bootstrap over runs, every shape touching each resample's record.

It assumes the effort that sets the level (the anchor, where most shapes touch) was near all-out. If nothing in
the set was, the whole curve is slow by that effort's shortfall, and the band does not show it. Record points are
taken as they are: a bogus record that sets the level lifts the curve, and shows as the anchor, to be flagged.
"""

from dataclasses import dataclass
from functools import cache

import numpy as np

from mikes_app.core import efforts as E

T_MIN, T_MAX = 60.0, 12 * 3600.0
GRID = E.DURATIONS[(E.DURATIONS >= T_MIN) & (E.DURATIONS <= E.DURATIONS[E.DURATIONS >= T_MAX][0])]  # T_MAX covered
TESTED = 0.95  # a duration is tested where the record is within 5 % of the estimate
K_SHAPES, B_BOOT, SEED = 200, 100, 0

# The shapes: ln v = a - gam ln(t / 1 h) + ln(1 + k / t) - gu hinge(ln(t / 4 h))^2, a Riegel-like power law with a
# short end (k / t) and an extra slowdown past about 4 h, hinge a softplus of width 0.25. The prior on (gam, ln k,
# gu) is normal, gu truncated at 0, fitted to a synthetic population built from published curves; gam 0.073 is a
# Riegel exponent of about 1.08. Past about 4 h (gu) is the least known.
PRIOR_MEAN = np.array([0.073, 2.4, 0.08])
PRIOR_SD = np.array([0.021, 0.8, 0.05])
PRIOR_CORR = np.array([[1.0, -0.31, 0.28], [-0.31, 1.0, 0.0], [0.28, 0.0, 1.0]])
X_1H, X_4H, HINGE_W = np.log(3600.0), np.log(4 * 3600.0), 0.25


def family(x, gam, lnk, gu):
    """ln v at ln durations ``x`` for shape parameters (broadcast against x), with a = 0."""
    hinge = HINGE_W * np.logaddexp(0.0, (x - X_4H) / HINGE_W)
    return -gam * (x - X_1H) + np.log1p(np.exp(lnk - x)) - gu * hinge**2


@cache
def shapes() -> np.ndarray:
    """(K_SHAPES, 3) prior draws of (gam, ln k, gu), redrawn where gam or gu is negative."""
    rng = np.random.default_rng(SEED)
    cov = PRIOR_CORR * np.outer(PRIOR_SD, PRIOR_SD)
    out = np.zeros((0, 3))
    while len(out) < K_SHAPES:
        p = rng.multivariate_normal(PRIOR_MEAN, cov, K_SHAPES)
        out = np.r_[out, p[(p[:, 0] >= 0) & (p[:, 2] >= 0)]]
    return out[:K_SHAPES]


@dataclass
class Capability:
    """Speed on ``d`` (GRID) with 68 and 95 % bands; each duration's ``regime`` ("tested", "untested" or
    "beyond"); the monotone ``record`` there (NaN beyond); the ``anchor``, the effort most shapes touch, as (session
    index, window start on its clock, duration held); and the ``longest`` run's duration (s)."""

    d: np.ndarray
    v: np.ndarray
    lo68: np.ndarray
    hi68: np.ndarray
    lo95: np.ndarray
    hi95: np.ndarray
    regime: np.ndarray
    record: np.ndarray
    anchor: tuple[int, float, float]
    longest: float

    def race(self, distance: float) -> tuple[float, float, float]:
        """(time, 68 % low, 68 % high) in s over which the curve and its band edges cover ``distance``; NaN where
        the grid does not reach it."""
        t, _ = E.cover_times(np.array([self.v, self.hi68, self.lo68]), distance, self.d)
        return float(t[0]), float(t[1]), float(t[2])


def estimate(best: np.ndarray, start: np.ndarray, tail: np.ndarray) -> Capability | None:
    """The capability from per-session curves ``best`` (S, D) on E.DURATIONS, their window starts ``start`` (S, D)
    and longest windows ``tail`` (S, 3: duration, mean, start). None without an effort of T_MIN or longer."""
    best, start, tail = (np.asarray(a, float) for a in (best, start, tail))
    # each session's effort at the grid durations from T_MIN and at the sessions' longest windows (-inf: none)
    g = E.DURATIONS >= T_MIN
    has = np.isfinite(tail[:, 1]) & (tail[:, 0] >= T_MIN)
    X = np.unique(np.r_[E.DURATIONS[g], tail[has, 0]])
    raw = np.full((len(best), len(X)), -np.inf)
    at = np.full(raw.shape, np.nan)
    j = np.searchsorted(X, E.DURATIONS[g])
    raw[:, j], at[:, j] = np.nan_to_num(best[:, g], nan=-np.inf), start[:, g]
    s, j = np.flatnonzero(has), np.searchsorted(X, tail[has, 0])
    raw[s, j], at[s, j] = tail[s, 1], tail[s, 2]
    reach = np.flatnonzero(np.isfinite(raw).any(axis=0))
    if not len(reach):
        return None
    X, raw, at = X[: reach[-1] + 1], raw[:, : reach[-1] + 1], at[:, : reach[-1] + 1]

    # the record, and the column of the effort each point takes (at its duration or a longer one)
    top = raw.max(axis=0)
    src = np.arange(len(X))
    for k in range(len(X) - 2, -1, -1):
        if top[src[k + 1]] > top[k]:
            src[k] = src[k + 1]
    with np.errstate(divide="ignore"):
        rec = np.log(np.maximum(top[src], 0))
        # each session's monotone curve, for the bootstrap over the sessions with one
        mono = np.log(np.maximum(np.maximum.accumulate(raw[:, ::-1], axis=1)[:, ::-1], 0))
    mono = mono[np.isfinite(mono).any(axis=1)]

    phi = shapes()
    fx = family(np.log(X), *phi.T[:, :, None])  # (K, X)
    fg = family(np.log(GRID), *phi.T[:, :, None])  # (K, G)

    def touch(r):
        """Each shape's level where it touches the record ``r`` (ln speed), and where: (K,), (K,)."""
        e = r - fx
        k = np.argmax(e, axis=1)
        return e[np.arange(len(e)), k], k

    level, where = touch(rec)
    v = np.median(level[:, None] + fg, axis=0)
    rng = np.random.default_rng(SEED)
    draws = np.empty((B_BOOT, len(phi), len(GRID)))
    for b in range(B_BOOT):
        pick = np.unique(rng.integers(0, len(mono), len(mono)))
        draws[b] = touch(mono[pick].max(axis=0))[0][:, None] + fg
    lo68, hi68, lo95, hi95 = np.exp(np.percentile(draws.reshape(-1, len(GRID)), [16, 84, 2.5, 97.5], axis=0))

    efforts, n = np.unique(src[where], return_counts=True)
    j = efforts[np.argmax(n)]
    who = int(np.argmax(raw[:, j]))
    record = np.exp(np.interp(np.log(GRID), np.log(X), rec, right=np.nan))
    regime = np.where(GRID > X[-1], "beyond", np.where(record >= TESTED * np.exp(v), "tested", "untested"))
    return Capability(d=GRID, v=np.exp(v), lo68=lo68, hi68=hi68, lo95=lo95, hi95=hi95, regime=regime,
                      record=record, anchor=(who, float(at[who, j]), float(X[j])), longest=float(X[-1]))  # fmt: skip
