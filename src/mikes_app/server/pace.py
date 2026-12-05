"""Running pace on charts: minutes per mile or km, when a recording counts as stopped, and the pace axis.

A running speed is always shown as pace. A planned pace is drawn however slow it is; it breaks only at a planned
rest (speed zero). A recorded series breaks only where the runner is stopped: at a pause in the recording, or
below STOPPED_M_PER_S, under which a speed is indistinguishable from the noise of standing still."""

import math

import numpy as np

from mikes_app.core.workouts import UNIT_M

# Standing still, GNSS Doppler noise of about 0.05 m/s per axis (open sky) gives the watch's speed a Rayleigh
# spread, and the +-2 s distance difference its average: both stay under 0.2 m/s for 99.97 % of samples or more.
# Under trees (0.1 m/s) a few percent get through, as isolated points that draw no line. Real movement is well
# above: 1 mph is 0.45 m/s, 70 min/mi 0.38 m/s.
STOPPED_M_PER_S = 0.2  # 134:07 /mi, 83:20 /km
# Round paces (min per unit) for axis ticks: the original web calculator's, then slower for hiking and scrambling.
PACE_TICKS = {
    "mi": (4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 30, 45, 60, 90, 120, 180),
    "km": (2.5, 3, 3.5, 4, 5, 6, 8, 10, 15, 20, 30, 45, 60, 90, 120),
}
EVEN_STEPS_MIN = (10.0, 5.0, 2.0, 1.0, 0.5, 0.25, 1 / 6, 1 / 12)  # for a range too narrow for PACE_TICKS
# The axis spans every value within a factor FENCE of the 1st to 99th percentile paces: a stretch of more than 1 % of
# the samples, however slow, is on it with anything up to twice as slow again, and a lone outlier does not squash
# the rest.
TAIL, FENCE = 0.01, 2.0


def pace_from_speed(v_m_per_s, unit: str, recorded: bool = True):
    """Speeds (m/s) as paces in min per unit. Null where stopped: speed zero (a planned rest), or for a recording,
    below STOPPED_M_PER_S."""
    v = np.asarray(v_m_per_s, float)
    least = STOPPED_M_PER_S if recorded else 0.0
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where((v > least) & np.isfinite(v), UNIT_M[unit] / v / 60.0, np.nan)


def moving_pace(p_min, unit: str):
    """Recorded paces (min per unit), null where the runner was stopped: no pace, or slower than STOPPED_M_PER_S."""
    p = np.asarray(p_min, float)
    with np.errstate(invalid="ignore"):
        return np.where((p > 0) & (p < UNIT_M[unit] / STOPPED_M_PER_S / 60.0), p, np.nan)


def mmss(minutes: float) -> str:
    s = round(minutes * 60)
    return f"{s // 60}:{s % 60:02d}"


def _labelled(ticks) -> list:
    return [[float(t), mmss(t)] for t in ticks]


def _robust(v):
    """The lowest and highest of the values within FENCE of their TAIL and 1 - TAIL quantiles (log pace)."""
    q_lo, q_hi = np.quantile(v, [TAIL, 1 - TAIL])
    kept = v[(v >= q_lo / FENCE) & (v <= q_hi * FENCE)]
    return float(kept.min()), float(kept.max())


def pace_axis(arrays, unit: str, least: int | None = None) -> dict:
    """A pace axis as chart.js takes it: log, faster at the top, ticks at round paces labelled m:ss. The range is
    fitted to the values (see FENCE); any beyond it are joined over by the line (``join``), not drawn to the edge.
    Without ``least`` the range is padded by 3 %. With it (a short plot), the range is snapped to round paces
    around the values, finer ones when needed, so that at least ``least`` ticks label it."""
    v = np.concatenate([np.asarray(a, float).ravel() for a in arrays] or [np.zeros(0)])
    v = v[np.isfinite(v) & (v > 0)]
    if not len(v):
        return {"log": True, "invert": True}
    lo, hi = _robust(v)
    if least is None:
        lo, hi = lo * 0.97, hi * 1.03
        ticks = [t for t in PACE_TICKS[unit] if lo <= t <= hi]
        ticks = _labelled(ticks) if len(ticks) >= 2 else None
        return {"log": True, "invert": True, "join": True, "range": [lo, hi], "ticks": ticks}
    marks = PACE_TICKS[unit]
    below, above = [t for t in marks if t <= lo], [t for t in marks if t >= hi]
    ticks = [t for t in marks if below[-1] <= t <= above[0]] if below and above else []
    for step in EVEN_STEPS_MIN:
        if len(ticks) >= least:
            break
        a, b = math.floor(lo / step + 1e-9), math.ceil(hi / step - 1e-9)
        if a > 0 and b - a + 1 >= least:
            ticks = [k * step for k in range(a, b + 1)]
    if len(ticks) < least:  # one pace throughout: the finest step, extended
        step = EVEN_STEPS_MIN[-1]
        a = max(1, math.floor(lo / step + 1e-9))
        ticks = [k * step for k in range(a, a + least)]
    return {"log": True, "invert": True, "join": True, "range": [ticks[0], ticks[-1]], "ticks": _labelled(ticks)}
