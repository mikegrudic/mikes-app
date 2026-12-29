"""Basic statistics of one activity (distance, times, pace and GAP, climb, heart rate, power, cadence), computed on
the session as the Sessions view loads it: without the stretches flagged as bad data or detected (``A.detect``).
A stretch detected by heart-rate rules alone is left out of the heart rate only; the other numbers keep it.

Moving time is the recording's time without pauses: hrmodel's loading takes a step of more than ``S.GAP_S`` between
records as a pause, and a removed stretch the same way. Each record's value holds until the next record, so every
average is a time-average over the moving time, and distance and climb count only the steps inside it.

GAP takes the grade fitted within each lap (``lap_grade``), so a repeat's turnaround at a lap press is not smoothed
over; detection, the fits and Best efforts keep hrmodel's grade.
"""

import dataclasses
from pathlib import Path

import numpy as np
from hrmodel import sessions as S

from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.efforts import Source

GAIN_THRESHOLD_M = 2.0  # a climb or descent ends only when the altitude turns back this far, so noise can't add up


def weights(s: S.Session) -> np.ndarray:
    """Seconds each record's value holds: the step to the next record, 0 before a pause or removed stretch and at
    the end. They sum to the moving time."""
    return np.r_[s.dt[1:], 0.0] if len(s.dt) else np.zeros(0)


def time_mean(x: np.ndarray, w: np.ndarray, where: np.ndarray | None = None) -> float | None:
    """Time-average of x with weights w over the records with a finite x (and ``where``), or None."""
    ok = np.isfinite(x) & (w > 0) & (True if where is None else where)
    return float(np.sum(x[ok] * w[ok]) / np.sum(w[ok])) if ok.any() else None


def climb(alt: np.ndarray, threshold: float = GAIN_THRESHOLD_M) -> tuple[float, float]:
    """(gain, loss) of an altitude series, counting each swing between turning points that is at least
    ``threshold``: wobbles smaller than that never add up."""
    if len(alt) < 2:
        return 0.0, 0.0
    ext = cand = float(alt[0])  # the last turning point, and the extreme of the swing since
    d, gain, loss = 0, 0.0, 0.0
    for x in alt[1:].tolist():
        if d == 0:
            if abs(x - ext) >= threshold:
                d, cand = (1 if x > ext else -1), x
        elif d * (x - cand) > 0:
            cand = x
        elif d * (cand - x) >= threshold:
            if d > 0:
                gain += cand - ext
            else:
                loss += ext - cand
            ext, d, cand = cand, -d, x
    if d > 0:
        gain += cand - ext
    elif d < 0:
        loss += ext - cand
    return gain, loss


def joined(x: np.ndarray, reset: np.ndarray) -> np.ndarray:
    """A cumulative series (distance, altitude) with its steps across pauses and removed stretches taken out."""
    step = np.diff(x, prepend=x[:1])
    step[reset] = 0.0
    return x[0] + np.cumsum(step) if len(x) else x


def _column(cols: dict, k: str, n: int) -> np.ndarray | None:
    v = cols.get(k)
    return None if v is None or not np.isfinite(v[:n]).any() else np.asarray(v[:n], float)


def track(cols: dict, n: int) -> tuple[np.ndarray | None, np.ndarray | None]:
    """(distance, altitude) in m at each of the first ``n`` records of a decoded file: the distance never
    decreasing, the altitude filled across missing records as the grade is (``S.load_run``); None where the file
    has no such column."""
    dist = _column(cols, "distance", n)
    if dist is not None:
        dist = np.maximum.accumulate(np.nan_to_num(dist)) if np.nanmax(dist) > 0 else None
    alt = _column(cols, "enhanced_altitude", n)
    if alt is not None:
        ok = np.isfinite(alt)
        alt = np.interp(np.arange(n), np.flatnonzero(ok), alt[ok])
    return dist, alt


def session_stats(root: Path, pid: str, fid: str, aid: str) -> dict:
    """The numbers (SI units, None where the recording lacks them) of one activity, with GAP under the fit ``fid``
    when it is a run fit with a grade factor and the activity is a run. A run under a run fit is loaded with the
    fit's grade window and speed source, as the session plots are; otherwise with the profile's settings."""
    row = A.get_activity(root, pid, aid)
    meta = F.read_meta(root, pid, fid)
    sport = row["sport"]
    params = meta["params"] if meta["sport"] == sport == "run" else None
    full = A.load_session(root, pid, aid, *((F.grade_window(params), F.run_speed(params)) if params else ()))
    manual, auto = A.bad_spans(root, pid).get(aid, []), A.detect(full)
    spans = A.all_spans(manual, [r for r in auto if not r["hr_only"]])  # left out of every number
    hr_spans = A.all_spans(manual, auto)  # left out of the heart rate's
    s, hs = A.drop_bad(full, spans), A.drop_bad(full, hr_spans)
    idx = np.searchsorted(full.t, s.t)  # the records kept, in the decoded file's order
    _, cols = S.decode_cached(A.raw_path(root, pid, aid), A.session_cache(root, pid))
    n = len(full.t)
    w, hw = weights(s), weights(hs)
    moving = float(np.sum(w))
    end = float(full.t[-1]) if n else 0.0

    def covered(sp):
        return float(sum(max(0.0, min(b, end) - max(a, 0.0)) for a, b in sp))

    out = {
        "sport": sport,
        "surface": row.get("surface"),
        "strap_frac": row.get("strap_frac"),
        "hr_source": row.get("hr_source"),
        "place": row.get("place"),
        "place_name": row.get("place_name"),
        "place_state": row.get("place_state"),
        "moving_s": moving,
        "elapsed_s": end,
        "excluded_s": covered(spans),
        "hr_excluded_s": covered(hr_spans) - covered(spans),  # more, from the heart rate only
        "hr_avg": time_mean(hs.hr, hw),
        "hr_max": float(np.nanmax(hs.hr)) if np.isfinite(hs.hr).any() else None,
        "distance_m": None,
        "speed": None,
        "gain_m": None,
        "loss_m": None,
        "cadence": None,
        "gap_speed": None,
        "gap_fit": None,
        "gap_missing": None,
    }
    dist, alt = track(cols, n)
    d = joined(dist[idx], s.reset) if dist is not None else None
    a = joined(alt[idx], s.reset) if alt is not None else None
    if d is not None:
        out["distance_m"] = float(d[-1] - d[0]) if len(d) else 0.0
        out["speed"] = out["distance_m"] / moving if moving > 0 else None
    effort = power = None
    starts = A.lap_starts(root, pid, aid)
    if sport == "run":
        if a is not None:
            out["gain_m"], out["loss_m"] = climb(a)
        cad = _column(cols, "cadence", n)
        if cad is not None:  # the FIT file's running cadence is per foot
            frac = _column(cols, "fractional_cadence", n)
            spm = 2 * (np.nan_to_num(cad) + (0.0 if frac is None else np.nan_to_num(frac)))[idx]
            out["cadence"] = time_mean(spm, w, spm > 0)
        surface = row.get("surface")
        labels = F.labels_for(root, pid, aid, meta["params"], surface) if params else None
        sg = s
        if len(starts) > 1 and dist is not None and alt is not None:
            g = lap_grade(dist, alt, full.t, starts, full.grade_half_m)[idx]
            sg = dataclasses.replace(s, channels={**s.channels, "g": g})
        gap, effort = _gap(root, pid, fid, meta, F.mark_surface(sg, surface, labels))
        out.update(gap)
        if effort is not None:
            out["gap_speed"] = time_mean(effort, w)
    else:
        power, cad = s.channels["w"], s.channels["cad"]
        out["power_avg"] = time_mean(power, w)
        out["power_max"] = float(np.max(power)) if len(power) else None
        out["work_kj"] = float(np.sum(power * w)) / 1000
        out["cadence"] = time_mean(cad, w, cad > 0)
    out["laps"] = laps(starts, end, s, hs, w, hw, d, a, effort, power) if len(starts) > 1 else []
    return out


def lap_grade(dist, alt, t, starts, half_m) -> np.ndarray:
    """Grade (%) at each record as ``hrmodel.sessions.load_run`` fits it (slope of altitude against distance over
    +-half_m), but within each lap: at a lap press, often a repeat's turnaround, the window does not reach across
    into the slope on the other side."""
    g = np.empty(len(t))
    edges = np.searchsorted(t, starts[1:])  # each later lap's first record
    for lo, hi in zip(np.r_[0, edges], np.r_[edges, len(t)], strict=True):
        g[lo:hi] = S.centered_slope(dist[lo:hi], alt[lo:hi], half_m)
    return g


def laps(starts, end, s, hs, w, hw, d, a, effort, power) -> list[dict]:
    """Each lap's numbers, on the activity's records and weights (``session_stats``): lap k holds the records from
    its start to the next lap's, so the step from its last record to the next lap's first is its own, and the laps'
    distances and times add up to the activity's. Grade is the lap's net climb over its distance; gain and loss
    count the lap's own swings, so they need not add up."""
    bounds = np.r_[-np.inf, starts[1:], np.inf]
    step = (lambda x: None if x is None else np.r_[np.diff(x), 0.0])  # fmt: skip
    dstep, astep = step(d), step(a)
    out = []
    for k in range(len(starts)):
        lo, hi = bounds[k], bounds[k + 1]
        m, hm = (s.t >= lo) & (s.t < hi), (hs.t >= lo) & (hs.t < hi)
        moving = float(np.sum(w[m]))
        dist = float(np.sum(dstep[m])) if dstep is not None else None
        lap = {
            "from_s": max(0.0, float(starts[k])),
            "to_s": min(end, float(hi)),
            "moving_s": moving,
            "distance_m": dist,
            "speed": dist / moving if dist is not None and moving > 0 else None,
            "gap_speed": time_mean(effort, w, m) if effort is not None else None,
            "grade_pct": 100 * float(np.sum(astep[m])) / dist if astep is not None and dist else None,
            "gain_m": None,
            "loss_m": None,
            "hr_avg": time_mean(hs.hr, hw, hm),
            "power_avg": time_mean(power, w, m) if power is not None else None,
        }
        i = np.flatnonzero(m)
        if a is not None and len(i):
            lap["gain_m"], lap["loss_m"] = climb(a[i[0] : i[-1] + 2])  # to the next lap's first record
        out.append(lap)
    return out


def _gap(root, pid, fid, meta, s) -> tuple[dict, np.ndarray | None]:
    """(the fit GAP is under, or why there is none; each record's grade-adjusted speed by Best efforts' effort,
    ``Source.effort``)."""
    if meta["sport"] != "run":
        return {"gap_missing": "the selected fit is for rides"}, None
    try:
        src = Source(root, pid, fid)
    except ValueError as e:  # a model without a grade factor
        return {"gap_missing": str(e)}, None
    return {"gap_fit": {"id": fid, "name": meta.get("name") or fid, "created": meta.get("created")}}, src.effort(s)
