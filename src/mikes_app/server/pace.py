"""Running pace on charts: minutes per mile or km, the slowest pace drawn, and the pace axis.

A running speed is always shown as pace. Speed zero is pace infinity, so a stop, or anything slower than
SLOWEST_MIN per unit, is left out (null): the line breaks there rather than running off the axis."""

import math

import numpy as np

from mikes_app.core.workouts import UNIT_M

SLOWEST_MIN = 60.0  # min per unit (mile or km)
# Round paces (min per unit) for axis ticks: the original web calculator's.
PACE_TICKS = {
    "mi": (4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 30, 45, 60),
    "km": (2.5, 3, 3.5, 4, 5, 6, 8, 10, 15, 20, 30, 45, 60),
}
EVEN_STEPS_MIN = (10.0, 5.0, 2.0, 1.0, 0.5, 0.25, 1 / 6, 1 / 12)  # for a range too narrow for PACE_TICKS


def capped_pace(p_min):
    """Paces in min per unit, null where slower than SLOWEST_MIN (or not finite)."""
    p = np.asarray(p_min, float)
    with np.errstate(invalid="ignore"):
        return np.where(p <= SLOWEST_MIN, p, np.nan)


def pace_from_speed(v_m_per_s, unit: str):
    """Speeds (m/s) as paces in min per unit; null where stopped or slower than SLOWEST_MIN."""
    v = np.asarray(v_m_per_s, float)
    with np.errstate(divide="ignore", invalid="ignore"):
        return capped_pace(np.where(v > 0, UNIT_M[unit] / v / 60.0, np.nan))


def mmss(minutes: float) -> str:
    s = round(minutes * 60)
    return f"{s // 60}:{s % 60:02d}"


def _labelled(ticks) -> list:
    return [[float(t), mmss(t)] for t in ticks]


def pace_axis(arrays, unit: str, least: int | None = None) -> dict:
    """A pace axis as chart.js takes it: log, faster at the top, ticks at round paces labelled m:ss, never past
    SLOWEST_MIN. Without ``least`` the range is the data's, padded by 3 %. With it (a short plot), the range is
    snapped to round paces around the data, finer ones when needed, so that at least ``least`` ticks label it."""
    v = np.concatenate([np.asarray(a, float).ravel() for a in arrays] or [np.zeros(0)])
    v = v[np.isfinite(v) & (v > 0)]
    v = v[v <= SLOWEST_MIN]
    if not len(v):
        return {"log": True, "invert": True}
    lo, hi = float(v.min()), float(v.max())
    if least is None:
        lo, hi = lo * 0.97, hi * 1.03
        ticks = [t for t in PACE_TICKS[unit] if lo <= t <= hi]
        return {"log": True, "invert": True, "range": [lo, hi], "ticks": _labelled(ticks) if len(ticks) >= 2 else None}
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
    return {"log": True, "invert": True, "range": [ticks[0], ticks[-1]], "ticks": _labelled(ticks)}
