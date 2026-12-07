"""The trail offset of a joint road + trail fit: how much higher a trail run's baseline sits than a road run's at
the same fitness.

Each trail run's baseline minus the road baselines' smoothed trend (``trend.fit_trend``) at its date; the offset is
their weighted median, robust to the odd run whose baseline is off for reasons of its own (a bad strap, a hot day),
as the typical baselines are. The interval is a bootstrap over sessions, road and trail resampled apart, the trend's
timescale held at its estimate. Trail runs cluster in time, so the difference of the two typical baselines mixes in
fitness changes; it remains the fallback when there are too few road runs for a trend.
"""

from dataclasses import dataclass

import numpy as np
from hrmodel.fit import weighted_median
from hrmodel.sessions import to_days

from .trend import fit_trend

MIN_ROAD = 3  # road runs a trend needs
N_BOOT = 200


@dataclass(eq=False)
class Offset:
    value: float  # bpm
    draws: np.ndarray  # bootstrap replicates
    matched: bool  # False: too few road runs, the typical-baseline difference
    note: str

    def interval(self, level: int) -> tuple[float, float]:
        tail = (100 - level) / 2
        lo, hi = np.percentile(self.draws, [tail, 100 - tail])
        return float(lo), float(hi)


def trail_offset(dates, h, trail, w=None, n_boot=N_BOOT, seed=0) -> Offset | None:
    """The offset from per-session baselines ``h`` at ``dates``, ``trail`` true for trail runs, weights ``w``;
    None without runs of both surfaces."""
    w = np.ones(len(h)) if w is None else np.asarray(w, float)
    k = w > 0
    dates = to_days(dates)[k]  # days since the epoch, which fit_trend also takes
    h, trail, w = np.asarray(h, float)[k], np.asarray(trail, bool)[k], w[k]
    road = ~trail
    nr, nt = int(road.sum()), int(trail.sum())
    if not nr or not nt:
        return None
    rd, rh, rw = dates[road], h[road], w[road]
    td, th, tw = dates[trail], h[trail], w[trail]
    matched = nr >= MIN_ROAD
    if matched:
        ratio = fit_trend(rd, rh).ratio

        def stat(ir, it, ratio=None):
            level = fit_trend(rd[ir], rh[ir], ratio=ratio).level_at(td[it])
            return weighted_median(th[it] - level, tw[it])

        note = (f"The trail offset: each trail run's baseline minus the road runs' trend at its date, their weighted "
                f"median over {nt} trail runs; its interval is a bootstrap over sessions.")  # fmt: skip
    else:

        def stat(ir, it, ratio=None):
            return weighted_median(th[it], tw[it]) - weighted_median(rh[ir], rw[ir])

        note = (f"The trail offset: the typical trail baseline minus the typical road one, as {nr} road "
                f"run{'s are' if nr != 1 else ' is'} too few for a trend (it needs {MIN_ROAD}); it mixes in any change "
                "of fitness between them.")  # fmt: skip
    rng = np.random.default_rng(seed)
    value = float(stat(np.arange(nr), np.arange(nt)))
    draws = np.array([stat(rng.integers(0, nr, nr), rng.integers(0, nt, nt), ratio if matched else None)
                      for _ in range(n_boot)])  # fmt: skip
    return Offset(value, draws, matched, note)


def of_fit(fit, surfaces: dict, n_boot=N_BOOT) -> Offset | None:
    """A joint fit's offset from its own sessions (``surfaces``: {aid: surface}, as the fit had them)."""
    trail = [surfaces.get(a) == "trail" for a in fit.session_ids]
    return trail_offset(fit.dates, [float(np.mean(x)) for x in fit.h], trail, fit.w, n_boot)
