"""The Model tab's Best efforts view: best grade-adjusted pace (runs) or power (rides) held for each duration."""

from datetime import date, datetime, timedelta

import numpy as np
from fastapi import APIRouter, Query, Request

from mikes_app.core import efforts as E
from mikes_app.core.workouts import UNIT_M
from mikes_app.server import fmt
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.server.routes_activities import date_str
from mikes_app.server.routes_meta import SPEED_STR
from mikes_app.server.routes_workouts import pace_ticks, pace_unit
from mikes_app.store import efforts as SE
from mikes_app.store import fits as F
from mikes_app.store.profiles import get_profile

router = APIRouter()

RUN_MIN_S = 5  # run speed is smoothed over a few seconds, so shorter windows say nothing more
SLOWEST_MIN = 30.0  # min per unit: slower GAP is left off the chart
LEVELS = (68, 95)
PRESETS = {42: "Last 6 weeks", 91: "Last 3 months", 182: "Last 6 months", 365: "Last 12 months"}


def _day(value: str, what: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{what} must be a date (YYYY-MM-DD), not {value!r}") from None


def _range(lo: date | None, hi: date | None) -> tuple[date | None, date | None]:
    if lo and hi and lo > hi:
        raise ValueError("the From date is after the Through date")
    return lo, hi


def range_label(lo: date | None, hi: date | None, days: int | None = None) -> str:
    if days:
        return PRESETS.get(days, f"Last {days} days")
    if lo and hi:
        return f"{lo.isoformat()} to {hi.isoformat()}"
    if lo:
        return f"From {lo.isoformat()}"
    if hi:
        return f"Through {hi.isoformat()}"
    return "All"


def _band(ens, samples, level):
    try:
        return ens.band(samples, level / 100)
    except ValueError:
        return None, None


def line_out(line: SE.Line, label: str, cols: np.ndarray, to_y, ens) -> dict:
    """One line on the chart: values at the durations ``cols`` (indices into the grid), its 68 / 95 % bands, and
    per point the session and stretch that set it (a note for the tooltip, the id and a zoom range in minutes)."""
    d = E.DURATIONS[cols]
    best, which, start = line.env.best[cols], line.env.which[cols], line.env.start[cols]
    notes, aids, lo_min, hi_min = [], [], [], []
    for k in range(len(cols)):
        if which[k] < 0:
            notes.append(None), aids.append(None), lo_min.append(None), hi_min.append(None)
            continue
        row = line.rows[which[k]]
        a, b = float(start[k]), float(start[k] + d[k])
        pad = max(15.0, 0.25 * d[k])
        notes.append(f"{date_str(row['start'])}, {fmt.duration(a)}–{fmt.duration(b)} into it")
        aids.append(row["id"])
        lo_min.append(max(0.0, a - pad) / 60)
        hi_min.append((b + pad) / 60)
    out = {"label": label, "n": len(line.rows), "y": to_y(best), "notes": notes, "aid": aids, "from_min": lo_min,
           "to_min": hi_min, "raw": best, "bands": False}  # fmt: skip
    if line.draws is not None and ens is not None:
        for level in LEVELS:
            lo, hi = _band(ens, line.draws[:, cols], level)
            if lo is None:
                out[f"lo{level}"] = out[f"hi{level}"] = None
                continue
            a, b = to_y(lo), to_y(hi)  # pace falls as speed rises
            out[f"lo{level}"], out[f"hi{level}"] = np.fmin(a, b), np.fmax(a, b)
            out["bands"] = True
    return out


def _finite(arrays) -> np.ndarray:
    v = np.concatenate([np.asarray(a, float) for a in arrays if a is not None] or [np.zeros(0)])
    return v[np.isfinite(v)]


@router.get("/api/p/{pid}/fits/{fid}/efforts")
def efforts(
    pid: str,
    fid: str,
    request: Request,
    from_: str = Query("", alias="from"),
    through: str = "",
    compare: str = "",
    cmp_from: str = "",
    cmp_through: str = "",
):
    """Best efforts of every non-excluded session of the fit's sport from ``from`` through ``through`` (local
    dates, empty for open), and with ``compare`` ("dates" for cmp_from..cmp_through, or a number of days ending
    today) a second line. Runs: grade-adjusted pace under the fit's grade factor, with bands from its draws;
    rides: power, the constant-work reference curve and work against duration."""
    root = request.app.state.root
    units = get_profile(root, pid)["units"]
    ranges = [_range(_day(from_, "From"), _day(through, "Through"))]
    labels = [range_label(*ranges[0])]
    if compare == "dates":
        ranges.append(_range(_day(cmp_from, "Compare from"), _day(cmp_through, "Compare through")))
        labels.append(range_label(*ranges[1]))
    elif compare:
        if not compare.isdigit() or int(compare) < 1:
            raise ValueError(f"compare must be 'dates' or a number of days, not {compare!r}")
        today = datetime.now().astimezone().date()
        ranges.append((today - timedelta(days=int(compare) - 1), today))
        labels.append(range_label(None, None, int(compare)))
    src, lines, skipped = SE.best_efforts(root, pid, fid, ranges)
    run = src.sport == "run"
    ens = src.fit.ensemble
    what = "runs" if run else "rides"
    labels = [
        f"{lab} ({len(ln.rows)} {what[:-1] if len(ln.rows) == 1 else what})"
        for lab, ln in zip(labels, lines, strict=True)
    ]

    # durations from the shortest shown up to the longest any line reaches
    reach = np.zeros(len(E.DURATIONS), bool)
    for ln in lines:
        reach |= np.isfinite(ln.env.best)
    lo_s = RUN_MIN_S if run else 1
    top = np.flatnonzero(reach)
    cols = (
        np.flatnonzero((E.DURATIONS >= lo_s) & (E.DURATIONS <= E.DURATIONS[top[-1]])) if len(top) else np.zeros(0, int)
    )
    d = E.DURATIONS[cols]

    if run:
        unit = pace_unit(units)

        def to_y(v):
            with np.errstate(divide="ignore", invalid="ignore"):
                p = UNIT_M[unit] / np.asarray(v, float) / 60.0
            return np.where((p > 0) & (p <= SLOWEST_MIN), p, np.nan)
    else:

        def to_y(v):
            return np.asarray(v, float)

    out_lines = [line_out(ln, lab, cols, to_y, ens) for ln, lab in zip(lines, labels, strict=True)]
    values = _finite([x for ln in out_lines for x in (ln["y"], ln.get("lo95"), ln.get("hi95"), ln.get("lo68"),
                                                       ln.get("hi68"))])  # fmt: skip
    out = {
        "sport": src.sport,
        "title": "Best grade-adjusted pace by duration" if run else "Best power by duration",
        "x": d,
        "x_range": [float(d[0]), float(d[-1])] if len(d) > 1 else None,
        "x_ticks": [[k, v] for k, v in E.TICKS.items() if len(d) and d[0] <= k <= d[-1]],
        "x_format": fmt.hint("clock"),
        "lines": out_lines,
        "reference": None,
        "work": None,
    }
    if run:
        lo, hi = (float(values.min()) * 0.98, float(values.max()) * 1.02) if len(values) else (None, None)
        out.update(y_label=f"GAP, min/{unit}", y_format=fmt.hint("pace", f"/{unit}"), y_invert=True,
                   y_range=[lo, hi] if lo else None, y_ticks=pace_ticks(lo, hi) if lo else None)  # fmt: skip
    else:
        out.update(y_label="W", y_format=fmt.hint("num", "W", 0), y_invert=False,
                   y_range=[0.0, 1.05 * float(values.max())] if len(values) else None, y_ticks=None)  # fmt: skip
        work = E.constant_work(out_lines[0]["raw"], d) if len(d) else None
        if work:
            kj = work / 1e3
            out["reference"] = {"label": f"Power = work / time, {kj:.0f} kJ", "y": work / d,
                                "work_label": f"Work = {kj:.0f} kJ at any duration", "work_kj": kj}  # fmt: skip
        out["work"] = {
            "title": "Work at best average power",
            "y_label": "kJ",
            "y_format": fmt.hint("num", "kJ", 1),
            "lines": [ln["raw"] * d / 1e3 for ln in out_lines],
        }
    for ln in out_lines:
        del ln["raw"]

    gw, sp = F.grade_window(src.params), F.run_speed(src.params)
    rules = ("Windows never span a pause, a recording gap or a stretch flagged as bad data; excluded activities are "
             "left out.")  # fmt: skip
    if run:
        note = (f"Grade-adjusted pace: speed × the fit's grade factor f(grade), with its grade window (±{gw:g} m) and "
                f"{SPEED_STR[sp]}. {rules} ")  # fmt: skip
        if ens is not None and any(ln["bands"] for ln in out_lines):
            note += (f"Bands from the fit's {len(ens.draws)} parameter draws, each evaluated on the windows that are "
                     f"best under the fitted parameters (the best window of each of the {SE.CONTENDERS} best "
                     "sessions at each duration), so a draw's own best elsewhere is missed. ")  # fmt: skip
        else:
            note += "The fit has too few parameter draws for a band. "
    else:
        note = f"Recorded power. {rules} The dashed curve is constant work, P = W / t, fitted to the first line. "
    if skipped:
        note += f"{len(skipped)} {what} could not be read. "
    out["note"] = note + "Click a point to open the session that set it."
    out["skipped"] = [{"id": a, "reason": r} for a, r in skipped]
    return NumpyJSONResponse(out)
