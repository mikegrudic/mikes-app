"""Best efforts: the highest mean of an effort signal held for each duration (the mean-maximal, or power, curve).

A session's records are put on a 1 s grid, each record's value held until the next record. The grid is cut into
pieces wherever the recording pauses, has a gap, or has a stretch removed, and every window lies inside one
piece: an effort never splices across a pause. Window sums come from cumulative sums.

The monotone curve takes, at each duration, the best effort at that duration or any longer one: an effort held
for longer was also held for every shorter time, so the bumps of the observed curve are not real.

A session's longest window (its longest piece, whole) mostly lasts between two grid durations, so the curve stops
short of the distance it covers, by up to the grid's step (about 3.4 %). Its tail point, the mean over that window
at its own duration, adds it back where distances are read off the curve.
"""

from dataclasses import dataclass

import numpy as np

from mikes_app.core.pacing import STOPPED_M_PER_S, Tap

MAX_S = 48 * 3600  # the longest duration on the grid
GRID_POINTS = 360  # log-spaced points from 1 s to MAX_S, about 70 per decade, before rounding to whole seconds
# Strava's Best Efforts durations for cycling power, the lengths a session's records (medals) are given at
MEDAL_DURATIONS = (5, 15, 30, 60, 120, 180, 300, 480, 600, 900, 1200, 1800, 2700, 3600, 7200)
# A run's GAP is unreliable over shorter windows: its grade is the slope over tens of metres, GPS distance errors
# of a few metres are a large share of a short window, and the grade factor, fitted at training intensity, is
# extrapolated to a sprint's.
MEDAL_RUN_MIN_S = 60
KEY_DURATIONS = (5, 15, 30, 60, 120, 300, 600, 1200, 1800, 3600, 5400, 7200, 14400, 28800)  # always on the grid
TICKS = {1: "1 s", 5: "5 s", 15: "15 s", 60: "1 min", 300: "5 min", 1200: "20 min", 3600: "1 h", 7200: "2 h",
         14400: "4 h", 28800: "8 h", 86400: "24 h"}  # fmt: skip
RUN_MIN_S = 5  # run speed is smoothed over a few seconds, so shorter run efforts say nothing more
GAP_EXTRA_S = 4.0  # a step this much longer than the recording's usual step is a gap


def duration_grid() -> np.ndarray:
    """Whole-second durations, log-spaced from 1 s to MAX_S, with the key durations."""
    d = np.round(np.logspace(0, np.log10(MAX_S), GRID_POINTS)).astype(int)
    return np.unique(np.r_[d, KEY_DURATIONS, MEDAL_DURATIONS])


DURATIONS = duration_grid()


def tap_effort(w: np.ndarray, trail: np.ndarray, tap: Tap, j=None) -> np.ndarray:
    """TAP speed per sample from GAP speed ``w``: on trail, ``tap.tap_speed`` (of draw j), and 0 where w is under
    STOPPED_M_PER_S, so that the offset never turns standing still into speed; on road, w itself."""
    w = np.asarray(w, float)
    out = w.copy()
    on = np.asarray(trail, bool) & np.isfinite(w)
    moving = on & (w >= STOPPED_M_PER_S)
    out[moving] = tap.tap_speed(w[moving], j)
    out[on & ~moving] = 0.0
    return out


@dataclass
class Grid:
    """One session on a 1 s grid. ``t`` is each second's time on the session's clock, ``rec`` the record whose
    value it holds, ``room`` the seconds from it to the end of its piece (itself included)."""

    t: np.ndarray
    rec: np.ndarray
    room: np.ndarray

    def __len__(self):
        return len(self.t)


def piece_starts(t: np.ndarray, reset: np.ndarray, ok: np.ndarray) -> np.ndarray:
    """True at each record that starts a new piece: the first; a reset (a pause, or the first record after a
    removed stretch); one whose step from the previous record exceeds the usual step by more than GAP_EXTRA_S; and
    the first after a record without a valid value (``ok`` False; such records are left out)."""
    t = np.asarray(t, float)
    step = np.diff(t, prepend=t[0] if len(t) else 0.0)
    usual = float(np.median(step[1:])) if len(t) > 1 else 1.0
    out = np.asarray(reset, bool) | (step > usual + GAP_EXTRA_S) | (np.arange(len(t)) == 0)
    return out | np.r_[False, ~np.asarray(ok, bool)[:-1]]


def to_grid(t: np.ndarray, starts: np.ndarray, ok: np.ndarray | None = None) -> Grid:
    """Records at times ``t`` (s, increasing) on a 1 s grid, cut where ``starts`` is True. Each piece runs from
    its first record's time to its last's, a second per whole second; records with ``ok`` False are left out."""
    t = np.asarray(t, float)
    keep = np.ones(len(t), bool) if ok is None else np.asarray(ok, bool)
    idx = np.flatnonzero(keep)
    if not len(idx):
        return Grid(np.zeros(0), np.zeros(0, int), np.zeros(0, int))
    tk = t[idx]
    first = np.flatnonzero(np.asarray(starts, bool)[idx] | (np.arange(len(idx)) == 0))
    last = np.r_[first[1:] - 1, len(idx) - 1]
    lengths = np.floor(tk[last] - tk[first] + 1e-9).astype(int) + 1
    n = int(lengths.sum())
    begin = np.r_[0, np.cumsum(lengths)[:-1]]
    k = np.arange(n) - np.repeat(begin, lengths)  # seconds into the piece
    gt = np.repeat(tk[first], lengths) + k
    rec = np.searchsorted(tk, gt + 1e-9, side="right") - 1
    return Grid(t=gt, rec=idx[rec], room=np.repeat(lengths, lengths) - k)


def mean_max(x: np.ndarray, room: np.ndarray, durations: np.ndarray = DURATIONS) -> tuple[np.ndarray, np.ndarray]:
    """(best, start): for each duration d, the highest mean of ``x`` (per grid second) over d consecutive seconds
    of one piece, and the grid index where that window starts; NaN and -1 where no piece is that long."""
    x = np.asarray(x, float)
    n = len(x)
    best, start = np.full(len(durations), np.nan), np.full(len(durations), -1)
    if not n:
        return best, start
    c = np.r_[0.0, np.cumsum(x)]
    longest = int(room.max())
    for j, d in enumerate(durations):
        d = int(d)
        if d > longest:
            break
        s = np.where(room[: n - d + 1] >= d, c[d:] - c[:-d], -np.inf)
        i = int(np.argmax(s))
        best[j], start[j] = s[i] / d, i
    return best, start


def window_means(c: np.ndarray, start: np.ndarray, d: np.ndarray) -> np.ndarray:
    """Means over windows [start, start + d) from cumulative sums ``c`` = r_[0, cumsum(x)] along the last axis."""
    start, d = np.asarray(start, int), np.asarray(d, int)
    return (c[..., start + d] - c[..., start]) / d


@dataclass
class Envelope:
    """The best over several sessions per duration: the value, which session set it (index into the list given,
    -1 where none) and where its window starts (as the sessions' starts were given; NaN where none). On a
    monotone envelope ``held`` is the duration (s) that window actually lasts, which may be longer."""

    best: np.ndarray
    which: np.ndarray
    start: np.ndarray
    held: np.ndarray | None = None


def envelope(best: np.ndarray, start: np.ndarray) -> Envelope:
    """Envelope of per-session curves ``best`` (S, D) with window starts ``start`` (S, D)."""
    best = np.asarray(best, float)
    D = best.shape[1]
    if not len(best):
        return Envelope(np.full(D, np.nan), np.full(D, -1), np.full(D, np.nan))
    filled = np.where(np.isnan(best), -np.inf, best)
    which = np.argmax(filled, axis=0)
    cols = np.arange(D)
    top = filled[which, cols]
    none = ~np.isfinite(top)
    return Envelope(
        best=np.where(none, np.nan, top),
        which=np.where(none, -1, which),
        start=np.where(none, np.nan, np.asarray(start, float)[which, cols]),
    )


def contenders(best: np.ndarray, m: int) -> np.ndarray:
    """(D, m) indices of the m sessions with the highest ``best`` (S, D) at each duration, best first; -1 where
    fewer than m sessions reach that duration."""
    best = np.asarray(best, float)
    filled = np.where(np.isnan(best), -np.inf, best)
    order = np.argsort(-filled, axis=0, kind="stable")[:m].T  # (D, m)
    ok = np.isfinite(np.take_along_axis(filled.T, order, axis=1))
    out = np.where(ok, order, -1)
    if out.shape[1] < m:
        out = np.pad(out, ((0, 0), (0, m - out.shape[1])), constant_values=-1)
    return out


def monotone(best: np.ndarray) -> np.ndarray:
    """Running maximum from the long end along the last axis: the best at each duration or any longer one. NaN (no
    session that long) stays NaN."""
    best = np.asarray(best, float)
    filled = np.where(np.isnan(best), -np.inf, best)
    m = np.maximum.accumulate(filled[..., ::-1], axis=-1)[..., ::-1]
    return np.where(np.isnan(best), np.nan, m)


def monotone_envelope(env: Envelope, durations: np.ndarray = DURATIONS) -> Envelope:
    """``env`` made monotone. Each point keeps the session and window of the duration whose effort it takes (its
    own where that is the best), and ``held`` is the duration that effort was held for."""
    best = np.asarray(env.best, float)
    src = np.full(len(best), -1)
    top, k = -np.inf, -1
    for j in range(len(best) - 1, -1, -1):
        if not np.isnan(best[j]):
            if best[j] >= top:
                top, k = best[j], j
            src[j] = k
    ok = src >= 0
    at = np.maximum(src, 0)
    return Envelope(
        best=np.where(ok, best[at], np.nan),
        which=np.where(ok, np.asarray(env.which)[at], -1),
        start=np.where(ok, np.asarray(env.start, float)[at], np.nan),
        held=np.where(ok, np.asarray(durations, float)[at], np.nan),
    )


def tail_points(env: Envelope, held, best, start, durations: np.ndarray = DURATIONS) -> Envelope:
    """Of the sessions' longest windows (session i's lasting ``held[i]`` s from ``start[i]`` with mean ``best[i]``),
    those the monotone curve over ``env`` and them takes: off the grid, and beaten by nothing held longer.
    ``which`` indexes the sessions as given."""
    held, best, start = (np.asarray(a, float) for a in (held, best, start))
    d = np.r_[np.asarray(durations, float), held]
    v = np.nan_to_num(np.r_[env.best, best], nan=-np.inf)
    o = np.argsort(-d, kind="stable")
    longer = np.empty(len(d))
    longer[o] = np.r_[-np.inf, np.maximum.accumulate(v[o])[:-1]]
    k = np.flatnonzero(np.isfinite(best) & ~np.isin(held, durations) & (best >= longer[len(durations) :]))
    return Envelope(best=best[k], which=k, start=start[k], held=held[k])


def with_tail(env: Envelope, tail: Envelope, draws=None, tail_draws=None, durations: np.ndarray = DURATIONS):
    """(durations, envelope, draws): the curve ``env`` with the points ``tail`` (each at its own duration,
    ``tail.held``) in order of duration, made monotone, and the draws' curves ``draws`` (K, D) with theirs
    ``tail_draws`` (K, T) likewise (None without)."""
    d = np.r_[np.asarray(durations, float), tail.held]
    o = np.argsort(d, kind="stable")
    both = Envelope(best=np.r_[env.best, tail.best][o], which=np.r_[env.which, tail.which][o],
                    start=np.r_[env.start, tail.start][o])  # fmt: skip
    k = None if draws is None else monotone(np.concatenate([draws, tail_draws], axis=-1)[..., o])
    return d[o], monotone_envelope(both, d[o]), k


def cover_times(speed: np.ndarray, distance: float, durations: np.ndarray = DURATIONS) -> tuple[np.ndarray, np.ndarray]:
    """(t, j): the first duration at which speed x duration reaches ``distance``, along the last axis of ``speed``
    (on ``durations``), interpolated linearly between the grid points either side, and the grid index at or
    after it. NaN and -1 where no grid point reaches the distance, or the first one already does (no shorter
    duration to interpolate from)."""
    speed = np.asarray(speed, float)
    d = np.asarray(durations, float)
    c = speed * d
    reach = np.nan_to_num(c, nan=-np.inf) >= distance
    j = np.argmax(reach, axis=-1)
    ok = reach.any(axis=-1) & (j > 0)
    j = np.where(ok, j, 1)
    c1 = np.take_along_axis(c, j[..., None], -1)[..., 0]
    c0 = np.take_along_axis(c, (j - 1)[..., None], -1)[..., 0]
    with np.errstate(invalid="ignore", divide="ignore"):
        t = d[j - 1] + (distance - c0) * (d[j] - d[j - 1]) / (c1 - c0)
    return np.where(ok, t, np.nan), np.where(ok, j, -1)
