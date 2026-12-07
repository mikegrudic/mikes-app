"""Records a planned run would break: the athlete's best grade-adjusted (or terrain-adjusted) pace held for a duration
(the monotone Best efforts curve), and the men's world record for a distance.

The run is laid out at 1 Hz as Predict forecasts it, its GAP being speed times the grade factor. For each window
length, the fastest window of that length (the run's own mean-maximal curve) is compared with both records. The
lengths are those of the Best efforts grid, each step's own and each stretch's whole. Times and paces are compared
to the second, as they are shown.

Windows run over steps whose target resolves to a running speed: a pace, a percentage of threshold, or a named
effort, rest being standing still. A step without a target has no known pace, so no window crosses it. Rides are not
checked; ``power_curve`` gives their mean-maximal power, to compare with the Best efforts.

Neighbouring lengths flagged for a record, while their fastest windows overlap, make one flag, given at the length
that beats the record by the most pace. Of equally fast windows the first is taken; the flag's spans
are it and the others, such as each repetition of a fast step.
"""

from dataclasses import dataclass, field
from datetime import date

import numpy as np

from mikes_app.core import efforts as E
from mikes_app.core import workouts as wk
from mikes_app.core.pacing import M_TO_MI, world_record_pace_min_per_mi


@dataclass
class Best:
    """A monotone best-effort curve: GAP (or TAP) speed ``v`` (m/s) held for durations ``d`` (s, increasing), and
    the date of the effort each point takes."""

    d: np.ndarray
    v: np.ndarray
    on: list[date]

    def at(self, t: float) -> tuple[float, date] | None:
        """(speed, date) held for ``t`` s: the distance covered interpolated linearly between the durations either
        side, as ``efforts.cover_times`` reads the curve, and the date of the effort at or after ``t``. None past the
        longest duration."""
        if t > self.d[-1]:
            return None
        j = int(np.searchsorted(self.d, t))
        if j == 0 or self.d[j] == t:
            return float(self.v[j]), self.on[j]
        d0, d1 = self.d[j - 1], self.d[j]
        c0, c1 = self.v[j - 1] * d0, self.v[j] * d1
        return float((c0 + (t - d0) * (c1 - c0) / (d1 - d0)) / t), self.on[j]


@dataclass(frozen=True)
class Flag:
    """Windows of the run that beat a record. kind "personal": the best effort for the window's length, of speed
    ``speed`` on the personal curve, set on ``on``; "world": the men's world record, ``wr_s`` seconds, for the
    window's GAP distance.

    The window given lasts ``duration_s`` from ``start_s`` (s into the run) at GAP speed ``gap``, covering
    ``distance_m`` at its GAP; ``graded`` when it has an incline. ``steps`` are the executed steps (``wk.executed``)
    it touches; ``spans`` [(start, end) s] cover it and the windows of its length as fast as it, and ``span_steps``
    are the executed steps they touch."""

    kind: str
    duration_s: int
    start_s: int
    gap: float
    distance_m: float
    graded: bool
    steps: tuple[int, ...]
    spans: tuple[tuple[int, int], ...]
    span_steps: tuple[int, ...]
    speed: float | None = None
    on: date | None = None
    wr_s: float | None = None


@dataclass(frozen=True)
class Curve:
    """A workout's mean-maximal curve: the highest mean ``y`` (GAP speed in m/s, or power in W) held for each
    duration ``d`` (s, increasing)."""

    d: np.ndarray
    y: np.ndarray


@dataclass(frozen=True)
class Checked:
    """The flags, by start; ``longest`` is the longest effort on record (s) when the run has a longer window, whose
    lengths past it are checked against world records only; ``curve`` is the run's mean-maximal GAP."""

    flags: list[Flag]
    longest: float | None = None
    curve: Curve | None = field(default=None, compare=False)


def _paced(step: wk.Step) -> bool:
    targets = [t for t in (step.target, step.ramp_to) if t is not None]
    return bool(targets) and all(t.kind in ("pace", "pct", "effort") for t in targets)


def _room(ok: np.ndarray) -> np.ndarray:
    """Seconds from each second to the end of its run of True, itself included; 0 where False."""
    i = np.arange(len(ok))
    stops = np.r_[np.flatnonzero(~ok), len(ok)]
    return np.where(ok, stops[np.searchsorted(stops, i)] - i, 0)


def _wr_s(distance_m: float) -> float:
    mi = distance_m * M_TO_MI
    return world_record_pace_min_per_mi(mi) * 60.0 * mi


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    edges = np.flatnonzero(np.diff(np.r_[0, mask.astype(int), 0]))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2])]


TIE = 1e-9  # window sums this close (relative) are equal: equal paces summed at different offsets differ slightly


def _sums(c: np.ndarray, room: np.ndarray, d: int) -> np.ndarray:
    """Sums over every window of ``d`` s from cumulative sums ``c``; -inf for one that leaves its stretch."""
    return np.where(room[: len(c) - d] >= d, c[d:] - c[:-d], -np.inf)


def check(workout: wk.Workout, flat: wk.Flat, factor, best: Best | None = None,
          unit_m: float = wk.UNIT_M["mi"]) -> Checked:  # fmt: skip
    """The records ``workout``, laid out as ``flat`` (``wk.flatten``), would break. ``factor`` maps grade (%) to the
    grade factor; ``best`` is the personal curve, None to check world records only. Paces are compared to the second
    per ``unit_m`` metres."""
    m = int(np.floor(flat.t[-1] + 1e-9))  # whole seconds; a shorter last one is left out
    if workout.sport != "run" or m < 1:
        return Checked([])
    of = np.searchsorted(flat.bounds, np.arange(1, m + 1), "right") - 1  # executed step of each second
    paced = np.array([_paced(s) for s in flat.steps])
    room = _room(paced[of])
    longest = int(room.max())
    if longest < 1:
        return Checked([])
    v, g = flat.channels["v"][1 : m + 1], flat.channels["g"][1 : m + 1]
    graded = g != 0
    gap = v.astype(float)
    if graded.any():
        gap[graded] = v[graded] * np.asarray(factor(g[graded]), float)
    whole = room[np.r_[True, room[:-1] == 0] & (room > 0)]  # each stretch's length
    steps = np.bincount(of, minlength=len(paced))[paced]  # each step's whole seconds
    D = np.unique(np.r_[E.DURATIONS, steps, whole].astype(int))
    D = D[(D >= 1) & (D <= longest)]
    c = np.r_[0.0, np.cumsum(gap)]

    # the run's mean-maximal curve: per length, the fastest window's sum and the first window as fast
    top, start = np.empty(len(D)), np.empty(len(D), int)
    for j, d in enumerate(D):
        s = _sums(c, room, d)
        top[j] = s.max()
        start[j] = int(np.argmax(s >= top[j] * (1 - TIE)))

    flagged = {"personal": [], "world": []}  # per record, (index into D, margin in s/m, the record's fields)
    for j, d in enumerate(D):
        d, s = int(d), top[j]
        if not s > 0:  # standing still
            continue
        rec = best.at(d) if best is not None else None
        if rec is not None and round(unit_m * d / s) < round(unit_m / rec[0]):
            flagged["personal"].append((j, 1 / rec[0] - d / s, {"speed": rec[0], "on": rec[1]}))
        wr = _wr_s(s)
        if d < round(wr):
            flagged["world"].append((j, (wr - d) / s, {"wr_s": wr}))

    flags = []
    for kind, rows in flagged.items():
        groups = []
        for row in rows:
            j, p = row[0], groups[-1][-1][0] if groups else None
            if p == j - 1 and start[j] < start[p] + D[p] and start[p] < start[j] + D[j]:
                groups[-1].append(row)
            else:
                groups.append([row])
        for grp in groups:
            j, _, extra = max(grp, key=lambda r: (round(r[1], 6), r[0]))  # equal margins: the longest
            d, i = int(D[j]), int(start[j])
            at = np.flatnonzero(_sums(c, room, d) >= top[j] * (1 - TIE))
            covered = np.cumsum(np.bincount(at, minlength=m + 1) - np.bincount(at + d, minlength=m + 1))[:m] > 0
            flags.append(Flag(
                kind=kind, duration_s=d, start_s=i, gap=float(top[j] / d), distance_m=float(top[j]),
                graded=bool(graded[i : i + d].any()), steps=tuple(int(k) for k in np.unique(of[i : i + d])),
                spans=tuple(_runs(covered)), span_steps=tuple(int(k) for k in np.unique(of[covered])), **extra,
            ))  # fmt: skip
    flags.sort(key=lambda f: (f.start_s, f.kind != "personal"))
    over = best is not None and longest > best.d[-1]
    return Checked(flags, float(best.d[-1]) if over else None, Curve(D.astype(float), top / D))


def power_curve(flat: wk.Flat) -> Curve | None:
    """A ride's mean-maximal power, at the Best efforts durations and each step's whole length; None under 1 s."""
    m = int(np.floor(flat.t[-1] + 1e-9))
    if m < 1:
        return None
    w = np.nan_to_num(np.asarray(flat.channels["w"][1 : m + 1], float))
    of = np.searchsorted(flat.bounds, np.arange(1, m + 1), "right") - 1
    D = np.unique(np.r_[E.DURATIONS, np.bincount(of), m].astype(int))
    D = D[(D >= 1) & (D <= m)]
    y, _ = E.mean_max(w, m - np.arange(m), D)
    return Curve(D.astype(float), y)
