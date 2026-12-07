"""Records a planned run's steps would break: the athlete's best grade-adjusted pace held for the step's duration
(the monotone Best efforts curve), and the men's world record for the distance the step covers at its GAP.

A step is checked when its target resolves to a running speed: a pace, a percentage of threshold, or a named
effort other than rest. Steps without a target, and every step of a ride, are not. A repeat's steps are checked
once each. Times and paces are compared to the second, as they are shown.
"""

from dataclasses import dataclass
from datetime import date

import numpy as np

from mikes_app.core import workouts as wk
from mikes_app.core.pacing import M_TO_MI, world_record_pace_min_per_mi


@dataclass
class Best:
    """A monotone best-effort curve: GAP speed ``v`` (m/s) held for durations ``d`` (s, increasing), and the date
    of the effort each point takes."""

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
    """kind "personal": faster than the best effort for the step's duration, of GAP speed ``speed`` set on ``on``;
    "longer": longer than any effort on record; "world": faster than the men's world record, ``wr_s`` seconds, for
    the step's grade-adjusted distance."""

    kind: str
    duration_s: float
    distance_m: float  # at the step's GAP
    speed: float | None = None
    on: date | None = None
    wr_s: float | None = None


def _paced(step: wk.Step) -> bool:
    targets = [t for t in (step.target, step.ramp_to) if t is not None]
    return bool(targets) and all(t.kind in ("pace", "pct", "effort") for t in targets)


def check(workout: wk.Workout, settings: wk.Settings, factor, best: Best | None = None,
          unit_m: float = wk.UNIT_M["mi"]) -> list[list[Flag]]:  # fmt: skip
    """Flags per step as written (``wk.written``). ``factor`` maps grade (%) to the grade factor, GAP speed being
    speed times it; ``best`` is the personal curve, None to check world records only. Paces are compared to the
    second per ``unit_m`` metres."""
    out = []
    for step in wk.written(workout):
        flags = []
        out.append(flags)
        if workout.sport != "run" or not _paced(step):
            continue
        # a ramp is linear in time, so its average speed is the mean of its ends
        v = float(np.mean([wk.level(t, "run", settings) for t in (step.target, step.ramp_to or step.target)]))
        if not v > 0:
            continue
        T = step.duration_s if step.distance is None else step.distance_m / v
        gap = v if not step.grade else v * float(factor(np.array([step.grade]))[0])
        D = gap * T
        if best is not None:
            rec = best.at(T)
            if rec is None:
                flags.append(Flag("longer", T, D))
            elif round(unit_m / gap) < round(unit_m / rec[0]):
                flags.append(Flag("personal", T, D, speed=rec[0], on=rec[1]))
        wr_s = world_record_pace_min_per_mi(D * M_TO_MI) * 60.0 * D * M_TO_MI
        if round(T) < round(wr_s):
            flags.append(Flag("world", T, D, wr_s=wr_s))
    return out
