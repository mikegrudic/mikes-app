"""A run as a shareable image: its numbers, and heart rate (measured and modeled), elevation, and pace with GAP on
one distance axis. The page draws the image with its own charts; everything it shows is computed here, axis ranges
included."""

import itertools
import re
from datetime import datetime

import numpy as np
from fastapi import APIRouter, Request
from hrmodel import sessions as S
from hrmodel.fit import SCORE_AFTER_S

from mikes_app.core.workouts import UNIT_M
from mikes_app.server import fmt
from mikes_app.server.display import thin
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.server.pace import STOPPED_M_PER_S, moving_pace, pace_axis
from mikes_app.server.routes_activities import date_str
from mikes_app.server.routes_efforts import medals_out
from mikes_app.server.routes_fits import bpm, laps_table, stats_rows
from mikes_app.server.routes_workouts import pace_unit
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store import session_stats as SS
from mikes_app.store.efforts import Source
from mikes_app.store.profiles import get_profile

router = APIRouter()

# Heart-rate axis: the start ramp (heart rate climbing from rest) runs off the bottom. The range covers the measured
# and modeled heart rate from the first time measured heart rate reaches its HR_START_Q quantile, or from
# SCORE_AFTER_S if later, between the HR_LO_Q and HR_HI_Q quantiles, padded by HR_PAD of that span.
HR_START_Q = 0.10
HR_LO_Q, HR_HI_Q = 0.01, 0.995
HR_PAD = 0.05
HR_MIN_SPAN = 20.0  # bpm: a steady run is not drawn as a jagged one
# Pace and GAP lines: centred differences over ±PACE_HALF_WINDOW_S of moving time, short enough to keep strides
# (the watch's distance field is already smoothed), on a PACE_GRID_S grid.
PACE_GRID_S = 2.0
PACE_HALF_WINDOW_S = 5.0
# Pace axis: on the slow side Tukey's fence, in log pace, around pace and around GAP, so walking breaks run off the
# plot; on the fast side the fastest pace held for PACE_FAST_HOLD_S, so strides stay on it and a lone glitch does
# not. At least PACE_MIN_RATIO from slowest to fastest, so that a steady run reads as steady.
PACE_FAST_HOLD_S = 6.0
PACE_FENCE = 1.5
PACE_MIN_RATIO = 1.2
ELEV_MIN_SPAN_M = 30.0
ELEV_PAD = 0.06
TICKS_MAX = 5  # round ticks on an axis, at most
SCORED = f"after the first {SCORE_AFTER_S / 60:g} min"


def hr_start(t, hr) -> float:
    """When the start ramp is over: the first time heart rate reaches its HR_START_Q quantile over the run, but
    not before SCORE_AFTER_S. A run that starts hard gets there at once, so it loses only those first minutes."""
    ok = np.isfinite(hr)
    if not ok.any():
        return SCORE_AFTER_S
    q = np.quantile(hr[ok], HR_START_Q)
    first = t[ok][np.argmax(hr[ok] >= q)]
    return max(SCORE_AFTER_S, float(first))


def hr_range(t, hr, model=None) -> list[float] | None:
    """The heart-rate axis [lo, hi] (bpm): measured and modeled heart rate after ``hr_start``, between its HR_LO_Q
    and HR_HI_Q quantiles, padded, at least HR_MIN_SPAN wide."""
    t, hr = np.asarray(t, float), np.asarray(hr, float)
    after = t >= hr_start(t, hr)
    vals = [hr[after]] + ([np.asarray(model, float)[after]] if model is not None else [])
    v = np.concatenate(vals)
    v = v[np.isfinite(v)]
    if not len(v):
        return None
    lo, hi = np.quantile(v, [HR_LO_Q, HR_HI_Q])
    pad = HR_PAD * (hi - lo)
    lo, hi = lo - pad, hi + pad
    if hi - lo < HR_MIN_SPAN:
        mid = (lo + hi) / 2
        lo, hi = mid - HR_MIN_SPAN / 2, mid + HR_MIN_SPAN / 2
    return [float(lo), float(hi)]


def round_ticks(rng, most: int = TICKS_MAX) -> list | None:
    """[[value, label], ...] inside ``rng`` at the finest step of 1, 2 or 5 times a power of ten that gives at most
    ``most`` of them; if that leaves one, the step before (the chart drops those too close to draw)."""
    if not rng:
        return None
    lo, hi = rng
    e0 = int(np.floor(np.log10(max(hi - lo, 1e-9)))) - 2
    prev = None
    for e in range(e0, e0 + 6):
        for m in (1, 2, 5):
            step = m * 10.0**e
            vals = np.arange(np.ceil(lo / step - 1e-9), np.floor(hi / step + 1e-9) + 1) * step
            d = max(0, -e)
            ticks = [[round(float(v), d), f"{v:,.{d}f}".replace("-", "−")] for v in vals]
            if len(ticks) <= most:
                return prev if len(ticks) < 2 and prev else ticks
            prev = ticks
    return None


def smoothed_pace(t, d, f, moving, reset):
    """(x, pace, gap) in m and s/m on a PACE_GRID_S grid of moving time: each a centred difference over
    ±PACE_HALF_WINDOW_S of moving time, so a stop (``moving`` false) is left out rather than drawn as a slow stretch.
    ``d`` is the distance at each record and ``f`` the grade factor. The window stays inside a stretch between pauses and removed records, and a stretch with less than half a
    window of moving time has none. Null between stretches, so the line breaks there."""
    e = np.r_[0.0, np.cumsum(f[:-1] * np.diff(d))]  # grade-adjusted distance; each record's factor holds to the next
    clock = np.cumsum(np.where(moving & ~reset, np.diff(t, prepend=t[:1]), 0.0))
    starts = np.r_[0, np.flatnonzero(reset[1:]) + 1, len(t)]
    xs, ps, gs = [], [], []
    for a, b in itertools.pairwise(starts):
        tp, dp, ep = clock[a:b], d[a:b], e[a:b]
        if b - a < 2 or tp[-1] - tp[0] < PACE_HALF_WINDOW_S:
            continue
        grid = np.arange(tp[0], tp[-1] + PACE_GRID_S / 2, PACE_GRID_S)
        lo = np.clip(grid - PACE_HALF_WINDOW_S, tp[0], tp[-1])
        hi = np.clip(grid + PACE_HALF_WINDOW_S, tp[0], tp[-1])
        dd = np.interp(hi, tp, dp) - np.interp(lo, tp, dp)
        de = np.interp(hi, tp, ep) - np.interp(lo, tp, ep)
        with np.errstate(divide="ignore", invalid="ignore"):
            xs.append(np.interp(grid, tp, dp))
            ps.append(np.where(dd > 0, (hi - lo) / dd, np.nan))
            gs.append(np.where(de > 0, (hi - lo) / de, np.nan))
        xs.append(xs[-1][-1:])  # a null at the stretch's end
        ps.append([np.nan])
        gs.append([np.nan])
    if not xs:
        return np.zeros(0), np.zeros(0), np.zeros(0)
    return np.concatenate(xs), np.concatenate(ps), np.concatenate(gs)


def pace_range(arrays, unit: str) -> dict:
    """The pace axis (``pace_axis``, with at least three round paces) for series on the PACE_GRID_S grid: from the
    fastest pace each holds for PACE_FAST_HOLD_S to the slow Tukey fence of each in log pace. Slower stretches run
    off the plot rather than being joined over."""
    ends = []
    n = max(1, round(PACE_FAST_HOLD_S / PACE_GRID_S))
    for a in arrays:
        a = np.log(np.asarray(a, float))
        v = a[np.isfinite(a)]
        if len(v):
            q1, q3 = np.quantile(v, [0.25, 0.75])
            held = np.lib.stride_tricks.sliding_window_view(a, n).max(axis=1) if len(a) >= n else np.zeros(0)
            held = held[np.isfinite(held)]  # a window with a gap in it holds nothing
            ends += [held.min() if len(held) else v.min(), min(v.max(), q3 + PACE_FENCE * (q3 - q1))]
    if not ends:
        return pace_axis([], unit)
    lo, hi = min(ends), max(ends)
    short = np.log(PACE_MIN_RATIO) - (hi - lo)
    if short > 0:
        lo, hi = lo - short / 2, hi + short / 2
    axis = pace_axis([np.exp([lo, hi])], unit)
    if len(axis.get("ticks") or []) < 3:  # too narrow for the round paces: snapped to finer ones
        axis = pace_axis([np.exp([lo, hi])], unit, least=3)
    return {**axis, "join": False}


def elevation_range(z) -> list[float] | None:
    """The elevation axis [lo, hi] (m): the whole profile, padded, at least ELEV_MIN_SPAN_M tall."""
    z = np.asarray(z, float)
    z = z[np.isfinite(z)]
    if not len(z):
        return None
    lo, hi = float(z.min()), float(z.max())
    pad = ELEV_PAD * max(hi - lo, ELEV_MIN_SPAN_M)
    if hi - lo < ELEV_MIN_SPAN_M:
        mid = (lo + hi) / 2
        lo, hi = mid - ELEV_MIN_SPAN_M / 2, mid + ELEV_MIN_SPAN_M / 2
    return [lo - pad, hi + pad]


def split_unit(text: str) -> tuple[str, str]:
    """``("8:57", "/mi")`` from ``8:57 /mi``, so the unit can be drawn smaller; a value without one is whole."""
    head, _, tail = text.rpartition(" ")
    return (head, tail) if head and tail and not tail[0].isdigit() else (text, "")


def filename(start: str | None, place: str | None) -> str:
    day = datetime.fromisoformat(start).astimezone().strftime("%Y-%m-%d") if start else "run"
    name = f"{day} {place}" if place else f"{day} run"
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip() + ".png"


@router.get("/api/p/{pid}/fits/{fid}/sessions/{aid}/share")
def share(pid: str, fid: str, aid: str, request: Request):
    """A run under a run fit, as the share image draws it: the title, the numbers of the Sessions view's activity
    box, the model's error, and the three plots against distance, each with its axis range."""
    root = request.app.state.root
    aid = A.check_aid(aid)
    units = get_profile(root, pid)["units"]
    row = A.get_activity(root, pid, aid)
    if row["sport"] != "run":
        raise ValueError("a share image is for runs only")
    meta = F.read_meta(root, pid, fid)
    if meta["sport"] != "run":
        raise ValueError("a share image needs a run fit; the selected fit is for rides")
    v = F.session_under_fit(root, pid, fid, aid)
    full, keep, s = v["full"], v["keep"], v["session"]
    st = SS.session_stats(root, pid, fid, aid)
    unit = pace_unit(units)
    unit_m = UNIT_M[unit]
    ele_k, ele_unit = (1 / fmt.M_PER_FT, "ft") if units == "imperial" else (1.0, "m")

    n = len(full.t)
    _, cols = S.decode_cached(A.raw_path(root, pid, aid), A.session_cache(root, pid))
    dist, alt = SS.track(cols, n)
    if dist is None:  # no distance recorded: the speed's
        dist = np.cumsum(full.channels["v"] * full.dt)
    dist = dist - dist[0]
    x = dist / unit_m

    # heart rate: the stretches left out of the model are left out of both lines
    held = v["heldout"] is not None
    line = v["heldout"] if held else v["pred"]
    model = np.full(n, np.nan)
    model[keep] = line
    hr = np.where(keep, full.hr, np.nan)
    rms = (v["heldout_errors"] if held else v["errors"])[0]
    sample = "held-out" if held else "in-sample" if v["in_fit"] else "out-of-sample"

    # pace and GAP: without the stretches left out, the grade factor of the header's GAP
    idx = np.searchsorted(full.t, s.t)
    src = Source(root, pid, fid)
    f = src.factors(s, v["fit"].theta)
    moving = s.channels["v"] >= STOPPED_M_PER_S
    px, pace, gap = smoothed_pace(s.t, dist[idx], f, moving, s.reset)
    pace = moving_pace(pace * unit_m / 60, unit)  # min per unit; stopped is null
    gap = np.where(np.isfinite(pace), gap * unit_m / 60, np.nan)

    rows = {r["label"]: r["value"] for r in stats_rows(st, units)}
    stats = [
        ("Distance", rows["Distance"]),
        ("Moving time", rows["Moving time"]),
        ("Gain", fmt.elevation(st["gain_m"], units)),
        ("Avg pace", rows["Avg pace"]),
        ("Avg GAP", rows["Avg GAP"]),
        ("HR avg / max", rows["HR avg / max"]),
    ]
    place = st["place"]
    hr_rng = hr_range(full.t, hr, model)
    ele_rng = elevation_range(alt) if alt is not None else None
    ele_rng = [v * ele_k for v in ele_rng] if ele_rng else None
    per = thin({"x": x, "hr": hr, "model": model, "ele": alt * ele_k if alt is not None else None}, n)
    return NumpyJSONResponse({
        "id": aid,
        "title": date_str(row.get("start")) + (f" · {place}" if place else ""),
        "filename": filename(row.get("start"), place),
        "laps": laps_table(st, units),
        "laps_filename": filename(row.get("start"), place)[: -len(".png")] + " laps.png",
        "stats": [{"label": k, **dict(zip(("value", "unit"), split_unit(t)))} for k, t in stats],
        "medals": [m["name"] for m in medals_out(root, pid, fid, aid, units)["medals"]],
        "model_lines": [f"Model error {bpm(rms, '.2f')} RMS ({sample}), {SCORED}", f"Fit: {meta.get('name') or fid}"],
        "credit": "Mike's App",
        "x": {"label": f"Distance, {unit}", "range": [0.0, float(x[-1]) if n else 1.0]},
        "hr": {"title": "Heart rate, bpm", "x": per["x"], "measured": per["hr"], "model": per["model"],
               "measured_label": "Measured", "model_label": f"Predicted ({sample})", "held_out": held,
               "axis": {"range": hr_rng, "ticks": round_ticks(hr_rng)}},
        "elevation": None if alt is None else {
            "title": f"Elevation, {ele_unit}", "x": per["x"], "y": per["ele"],
            "axis": {"range": ele_rng, "ticks": round_ticks(ele_rng, 3)}},
        "pace": {"title": f"Pace and GAP, /{unit}", "x": px / unit_m, "pace": pace, "gap": gap,
                 "pace_label": "Pace", "gap_label": "GAP", "axis": pace_range([pace, gap], unit)},
    })  # fmt: skip
