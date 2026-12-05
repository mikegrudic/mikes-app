"""Display strings sent with every number the user sees. ``units`` is "imperial" or "metric"."""

import math

M_PER_MI = 1609.344
M_PER_FT = 0.3048
MISSING = "—"


def _bad(x) -> bool:
    return x is None or not math.isfinite(x)


def distance(m: float, units: str) -> str:
    """``18.56 mi`` / ``29.87 km``"""
    if _bad(m):
        return MISSING
    return f"{m / M_PER_MI:.2f} mi" if units == "imperial" else f"{m / 1000:.2f} km"


def elevation(m: float, units: str) -> str:
    """``8,123 ft`` / ``2,476 m``; for gain and altitude alike."""
    if _bad(m):
        return MISSING
    return f"{round(m / M_PER_FT):,} ft" if units == "imperial" else f"{round(m):,} m"


def duration(s: float, seconds: bool = True) -> str:
    """``1:42:10``, ``42:10``; with ``seconds=False`` rounded to the minute: ``1:42``, ``0:42``."""
    if _bad(s):
        return MISSING
    sign = "-" if s < 0 else ""
    s = abs(s)
    if not seconds:
        m = round(s / 60)
        return f"{sign}{m // 60}:{m % 60:02d}"
    s = round(s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{sign}{h}:{m:02d}:{sec:02d}" if h else f"{sign}{m}:{sec:02d}"


def _pace_value(s_per_m: float, units: str) -> str:
    s = round(s_per_m * (M_PER_MI if units == "imperial" else 1000))
    return f"{s // 60}:{s % 60:02d}"


def pace(s_per_m: float, units: str) -> str:
    """``9:12 /mi`` / ``5:43 /km``"""
    if _bad(s_per_m):
        return MISSING
    return f"{_pace_value(s_per_m, units)} /{'mi' if units == 'imperial' else 'km'}"


def duration_interval(mid: float, lo: float, hi: float) -> str:
    """``1:42:10 (1:39–1:46)``: bounds to the minute past an hour, else to the second."""
    if _bad(lo) or _bad(hi):
        return duration(mid)
    coarse = max(abs(lo), abs(hi)) >= 3600
    return f"{duration(mid)} ({duration(lo, not coarse)}–{duration(hi, not coarse)})"


def pace_interval(mid: float, lo: float, hi: float, units: str) -> str:
    """``9:12 /mi (9:01–9:25)``"""
    if _bad(lo) or _bad(hi) or _bad(mid):
        return pace(mid, units)
    return f"{pace(mid, units)} ({_pace_value(lo, units)}–{_pace_value(hi, units)})"


def hint(kind: str = "num", unit: str = "", digits: int = 0, scale: float = 1.0) -> dict:
    """How a chart prints a value at its cursor. kind: "num" (``digits`` decimals, then ``unit``), "pace" (minutes
    per unit as m:ss, then ``unit``), "clock" (value × ``scale`` seconds as h:mm:ss) or "date" (unix seconds)."""
    return {"kind": kind, "unit": unit, "digits": digits, "scale": scale}
