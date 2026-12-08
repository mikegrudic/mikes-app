"""The Model tab's Best efforts view: best grade-adjusted or terrain-adjusted pace (runs) or power (rides) held for
each duration, as observed and made monotone, for runs with a capability estimate, and a table from the monotone curve
(race distances for runs, with the estimate's times; standard durations for rides), also as CSV."""

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import quote

import numpy as np
from fastapi import APIRouter, Query, Request, Response

from mikes_app.core import capability as C
from mikes_app.core import efforts as E
from mikes_app.core.pacing import STOPPED_M_PER_S
from mikes_app.server import fmt
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.server.pace import pace_from_speed
from mikes_app.server.routes_activities import date_str
from mikes_app.server.routes_meta import SPEED_STR
from mikes_app.server.routes_plan import tap_or_why
from mikes_app.server.routes_workouts import pace_ticks, pace_unit
from mikes_app.store import activities as A
from mikes_app.store import efforts as SE
from mikes_app.store import fits as F
from mikes_app.store.profiles import get_profile

router = APIRouter()

LEVELS = (68, 95)
PRESETS = {42: "Last 6 weeks", 91: "Last 3 months", 182: "Last 6 months", 365: "Last 12 months"}
RACES = (("400 m", 400.0), ("800 m", 800.0), ("1500 m", 1500.0), ("1 mile", 1609.344), ("3 km", 3000.0),
         ("5 km", 5000.0), ("10 km", 10000.0), ("Half marathon", 21097.5), ("Marathon", 42195.0), ("50 km", 50000.0),
         ("50 miles", 80467.2), ("100 km", 100000.0), ("100 miles", 160934.4))  # fmt: skip
RIDE_DURATIONS = (5, 15, 60, 300, 1200, 3600)  # always listed
RIDE_LONGER = (7200, 14400, 28800)  # listed when the data reach them
NOT_COVERED = "not yet covered"
MONO_STR = ("The monotone curve takes, at each duration, the best effort held for that long or longer, since a "
            "longer effort was also held for every shorter time.")  # fmt: skip
SESSIONS = ("", "all", "range", "fit", "custom")  # all dates, the fit's dates, the fit's sessions, typed dates
SURFACE_STR = {"road": "road runs", "trail": "trail runs", "all": "all runs"}
BEYOND_STR = "population shape only"
MODES = ("gap", "tap")  # runs' effort: grade-adjusted or terrain-adjusted pace
ADJUSTED = {"gap": "grade-adjusted", "tap": "terrain-adjusted"}
TAP_CAVEAT = ("TAP is a steady heart-rate equivalence, so for short all-out efforts it can overstate trail "
              "ability.")  # fmt: skip
CAP_STR = ("The capability estimate is the fastest pace you could hold for each duration: the median of curve "
           "shapes from a population of runners, each lowered until it touches your best efforts from 1 min, with "
           "bands from resampling the runs. It is solid where an effort comes within 5 % of it and dashed where "
           "none does; past your longest run it rests on the population's shape alone. It assumes the effort that "
           "sets its level (named in the key) was near all-out; if that effort was easier, the whole curve is too "
           "slow by as much.")  # fmt: skip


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


def duration_name(s: float) -> str:
    """``5 s``, ``20 min``, ``1 h``; otherwise h:mm:ss."""
    s = round(float(s))
    if s in E.TICKS:
        return E.TICKS[s]
    return fmt.duration(s)


def pace_cell(s_per_m: float, units: str) -> str:
    """Pace as m:ss, its unit left to the column heading."""
    return fmt.pace(s_per_m, units).split(" ")[0]


@dataclass
class Where:
    """Where a point's effort was held: the session, its window on the session's clock and the zoom range for
    the Sessions view (minutes)."""

    row: dict
    start: float
    held: float
    d: float

    @property
    def inherited(self) -> bool:
        return self.held > self.d

    def stretch(self) -> str:
        return f"{fmt.duration(self.start)}–{fmt.duration(self.start + self.held)}"

    def note(self) -> str:
        base = f"{date_str(self.row['start'])}, {self.stretch()} into it"
        return f"held {duration_name(self.held)}: {base}" if self.inherited else base

    def zoom(self) -> tuple[float, float]:
        pad = max(15.0, 0.25 * self.held)
        return max(0.0, self.start - pad) / 60, (self.start + self.held + pad) / 60


def where(line: SE.Line, env: E.Envelope, j: int) -> Where | None:
    if env.which[j] < 0:
        return None
    held = env.held[j] if env.held is not None else E.DURATIONS[j]
    return Where(line.rows[env.which[j]], float(env.start[j]), float(held), float(E.DURATIONS[j]))


def series_out(line: SE.Line, env: E.Envelope, label: str, cols: np.ndarray, to_y) -> dict:
    """A curve at the durations ``cols`` with, per point, the session and stretch that set it: a note for the
    tooltip, its id and a zoom range (minutes)."""
    notes, aids, lo_min, hi_min = [], [], [], []
    for j in cols:
        w = where(line, env, j)
        z = w.zoom() if w else (None, None)
        notes.append(w.note() if w else None)
        aids.append(w.row["id"] if w else None)
        lo_min.append(z[0])
        hi_min.append(z[1])
    return {"label": label, "y": to_y(env.best[cols]), "raw": env.best[cols], "notes": notes, "aid": aids,
            "from_min": lo_min, "to_min": hi_min}  # fmt: skip


def line_out(line: SE.Line, label: str, cols: np.ndarray, to_y, ens, monotone: bool = True) -> dict:
    """The line drawn as the main one with its 68 / 95 % bands (percentiles of the draws' curves): with
    ``monotone`` the monotone curve, each draw's curve made monotone, and the observed curve under ``observed``;
    without, the observed curve alone."""
    env, draws = (line.mono, line.mono_draws) if monotone else (line.env, line.draws)
    out = {**series_out(line, env, label, cols, to_y), "n": len(line.rows), "bands": False}
    if monotone:
        raw = line.env.best[cols]
        out["observed"] = {"label": f"{label.split(' (')[0]}, observed", "y": to_y(raw), "raw": raw}
    if draws is not None and ens is not None:
        for level in LEVELS:
            lo, hi = _band(ens, draws[:, cols], level)
            if lo is None:
                out[f"lo{level}"] = out[f"hi{level}"] = None
                continue
            a, b = to_y(lo), to_y(hi)  # pace falls as speed rises
            out[f"lo{level}"], out[f"hi{level}"] = np.fmin(a, b), np.fmax(a, b)
            out["bands"] = True
    return out


def capability_out(cap: C.Capability, line: SE.Line, cols: np.ndarray, to_y) -> dict:
    """The estimate at the durations ``cols`` (null off its grid) with its 68 / 95 % bands, each point's regime,
    and the effort it is set by."""
    on = np.isin(E.DURATIONS[cols], cap.d)
    k = np.searchsorted(cap.d, E.DURATIONS[cols])

    def put(a):
        return np.where(on, np.asarray(a)[np.minimum(k, len(cap.d) - 1)], np.nan)

    out = {"label": "Capability estimate", "y": to_y(put(cap.v)), "beyond": BEYOND_STR,
           "regime": [str(cap.regime[i]) if o else None for i, o in zip(k, on, strict=True)]}  # fmt: skip
    for level in LEVELS:
        a, b = to_y(put(getattr(cap, f"lo{level}"))), to_y(put(getattr(cap, f"hi{level}")))
        out[f"lo{level}"], out[f"hi{level}"] = np.fmin(a, b), np.fmax(a, b)
    who, start, held = cap.anchor
    w = Where(line.rows[who], start, held, held)
    lo, hi = w.zoom()
    out["anchor"] = {"note": f"Level set by {w.note()}", "aid": w.row["id"], "from_min": lo, "to_min": hi}
    return out


def _finite(arrays) -> np.ndarray:
    v = np.concatenate([np.asarray(a, float) for a in arrays if a is not None] or [np.zeros(0)])
    return v[np.isfinite(v)]


# --- tables -------------------------------------------------------------------------------------------------


def table_curve(line: SE.Line, lo: float) -> tuple[np.ndarray, E.Envelope, np.ndarray | None]:
    """(durations, monotone envelope, monotone draws) from ``lo`` s: the line's curve with its sessions' longest
    windows (see ``E.with_tail``), so a session covers whatever it covered in one window."""
    d, env, draws = E.with_tail(line.env, line.tail, line.draws, line.tail_draws)
    k = d >= lo
    return (
        d[k],
        E.Envelope(env.best[k], env.which[k], env.start[k], env.held[k]),
        None if draws is None else draws[:, k],
    )


def race_rows(lines: list[SE.Line], labels: list[str], cols: np.ndarray, units: str, ens, mode: str = "gap") -> dict:
    """For each race distance, the first duration at which the monotone GAP (or TAP, by ``mode``) speed covers it
    (see ``E.cover_times`` and ``table_curve``), with the pace, a 68 % interval from the draws and the session that
    set it; and with the main line's capability estimate, its time and 68 % interval."""
    unit = pace_unit(units)
    pace_title = f"Record pace (/{unit})" if mode == "gap" else f"Record TAP (/{unit})"
    main = lines[0]
    d, mono, mono_draws = table_curve(main, E.DURATIONS[cols[0]])
    banded = main.mono_draws is not None and ens is not None and _band(ens, main.mono_draws[:, :1], 68)[0] is not None
    cmp_label = labels[1].split(" (")[0] if len(lines) > 1 else None
    cap = main.cap
    columns = [{"key": "name", "title": "Distance"}, {"key": "time", "title": "Record", "num": True},
               {"key": "pace", "title": pace_title, "num": True}]  # fmt: skip
    if banded:
        columns.append({"key": "interval", "title": "Record, 68 %", "num": True})
    columns.append({"key": "set", "title": "Set by"})
    if cap:
        columns += [{"key": "est", "title": "Estimate", "num": True},
                    {"key": "est_interval", "title": "Estimate, 68 %", "num": True}]  # fmt: skip
    if cmp_label:
        columns += [{"key": "cmp_time", "title": f"Time, {cmp_label}", "num": True},
                    {"key": "cmp_pace", "title": f"Pace, {cmp_label}", "num": True}]  # fmt: skip
        cmp_d, cmp_mono, _ = table_curve(lines[1], E.DURATIONS[cols[0]])
    rows = []
    for name, dist in RACES:
        t, j = E.cover_times(mono.best, dist, d)
        r = {"name": name, "distance_m": dist, "time_s": None, "aid": None, "csv": {}}
        if np.isfinite(t):
            j = int(j)
            w = Where(main.rows[mono.which[j]], float(mono.start[j]), float(mono.held[j]), float(d[j]))
            r.update(time_s=float(t), time=fmt.duration(t), pace=pace_cell(t / dist, units),
                     set=f"{date_str(w.row['start'])}, {w.stretch()}", aid=w.row["id"])  # fmt: skip
            r["from_min"], r["to_min"] = w.zoom()
            r["csv"] = {"set_on": date_str(w.row["start"]), "from": fmt.duration(w.start),
                        "to": fmt.duration(w.start + w.held), "held": fmt.duration(w.held)}  # fmt: skip
            if banded:
                tk, _ = E.cover_times(mono_draws, dist, d)
                lo, hi = _band(ens, np.where(np.isfinite(tk), tk, np.inf), 68)
                r["lo_s"], r["hi_s"] = float(lo), float(hi)
                r["interval"] = f"{fmt.duration(lo)}–" + (fmt.duration(hi) if np.isfinite(hi) else NOT_COVERED)
        else:
            r.update(time=fmt.MISSING, pace="", set=NOT_COVERED)
        if cap:
            ts = cap.race(dist)  # the faster band edge gives the shorter time
            cells = [fmt.duration(t) if np.isfinite(t) else outside(cap, v, dist)
                     for t, v in zip(ts, (cap.v, cap.hi68, cap.lo68), strict=True)]  # fmt: skip
            r.update(est_s=ts[0], est_lo_s=ts[1], est_hi_s=ts[2], est=cells[0],
                     est_interval=f"{cells[1]}–{cells[2]}" if np.isfinite(ts[1:]).any() else "")  # fmt: skip
        if cmp_label:
            ct, _ = E.cover_times(cmp_mono.best, dist, cmp_d)
            ok = np.isfinite(ct)
            r["cmp_s"] = float(ct) if ok else None
            r["cmp_time"] = fmt.duration(ct) if ok else fmt.MISSING
            r["cmp_pace"] = pace_cell(ct / dist, units) if ok else ""
        rows.append(r)
    note = (
        f"Flat-equivalent, not race results. The record is where the monotone curve's {ADJUSTED[mode]} pace first "
        "covers each distance, interpolated between its durations; a session's longest stretch counts whole "
        "where it ends between them. It is not extrapolated past the longest effort. "
        f"{MONO_STR}"
    )
    if cap:
        note += (" The estimate is where the capability estimate covers the distance, from 1 min to 12 h; it is as "
                 "fast as the effort that sets its level was hard.")  # fmt: skip
    title = (f"{ADJUSTED[mode].capitalize()} distance covered: records from the monotone curve"
             + (", and estimates" if cap else ""))  # fmt: skip
    return {"title": title, "columns": columns, "rows": rows, "note": note, "unit": unit, "banded": banded,
            "cmp_label": cmp_label, "estimate": bool(cap), "pace_title": pace_title}  # fmt: skip


def outside(cap: C.Capability, v: np.ndarray, dist: float) -> str:
    """Why the curve ``v`` (on the estimate's grid) gives no time for ``dist``: covered by its first duration, or
    not by its last (which is past C.T_MAX)."""
    return f"under {duration_name(cap.d[0])}" if v[0] * cap.d[0] >= dist else f"over {C.T_MAX / 3600:g} h"


def ride_rows(lines: list[SE.Line], labels: list[str], cols: np.ndarray) -> dict:
    """Best power at the standard durations, from the monotone curve, with the session that set each."""
    main = lines[0]
    reach = max((E.DURATIONS[cols][np.isfinite(ln.mono.best[cols])].max(initial=0) for ln in lines), default=0)
    want = [s for s in RIDE_DURATIONS if s in E.DURATIONS] + [s for s in RIDE_LONGER if s <= reach]
    cmp_label = labels[1].split(" (")[0] if len(lines) > 1 else None
    columns = [{"key": "name", "title": "Duration"}, {"key": "power", "title": "Power", "num": True},
               {"key": "set", "title": "Set by"}]  # fmt: skip
    if cmp_label:
        columns.append({"key": "cmp_power", "title": f"Power, {cmp_label}", "num": True})
    rows = []
    for s in want:
        j = int(np.searchsorted(E.DURATIONS, s))
        p = main.mono.best[j]
        r = {"name": duration_name(s), "duration_s": s, "power_w": None, "aid": None, "csv": {}}
        w = where(main, main.mono, j)
        if w is not None:
            r.update(power_w=float(p), power=f"{p:.0f} W", aid=w.row["id"],
                     set=f"{date_str(w.row['start'])}, {w.stretch()}")  # fmt: skip
            r["from_min"], r["to_min"] = w.zoom()
            r["csv"] = {"set_on": date_str(w.row["start"]), "from": fmt.duration(w.start),
                        "to": fmt.duration(w.start + w.held), "held": fmt.duration(w.held)}  # fmt: skip
        else:
            r.update(power=fmt.MISSING, set=NOT_COVERED)
        if cmp_label:
            c = lines[1].mono.best[j]
            r["cmp_w"] = float(c) if np.isfinite(c) else None
            r["cmp_power"] = f"{c:.0f} W" if np.isfinite(c) else fmt.MISSING
        rows.append(r)
    return {"title": "Best power at standard durations, from the monotone curve", "columns": columns, "rows": rows,
            "note": f"Each value may be held longer than its duration: the stretch says how long. {MONO_STR}",
            "cmp_label": cmp_label}  # fmt: skip


def table_csv(sport: str, table: dict) -> str:
    """The table for a spreadsheet: times as h:mm:ss, interval bounds and the setting stretch in columns."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    cmp = table["cmp_label"]
    if sport == "run":
        head = ["Distance", "Distance (m)", "Record", table["pace_title"]]
        head += ["Record 68 % low", "Record 68 % high"] if table["banded"] else []
        head += ["Set on", "From", "To", "Held for"]
        head += ["Estimate", "Estimate 68 % low", "Estimate 68 % high"] if table["estimate"] else []
        head += [f"Time, {cmp}", f"Pace, {cmp}"] if cmp else []
        w.writerow(head)
        for r in table["rows"]:
            c = r["csv"]
            row = [r["name"], f"{r['distance_m']:g}", r["time"] if r["time_s"] else "", r.get("pace", "")]
            if table["banded"]:
                lo, hi = r.get("lo_s"), r.get("hi_s")
                row += [fmt.duration(lo) if lo else "", fmt.duration(hi) if hi and np.isfinite(hi) else ""]
            row += [c.get("set_on", ""), c.get("from", ""), c.get("to", ""), c.get("held", "")]
            if table["estimate"]:
                row += [fmt.duration(r[k]) if np.isfinite(r[k]) else "" for k in ("est_s", "est_lo_s", "est_hi_s")]
            row += [r["cmp_time"] if r["cmp_s"] else "", r["cmp_pace"]] if cmp else []
            w.writerow(row)
    else:
        head = ["Duration", "Duration (s)", "Power (W)", "Set on", "From", "To", "Held for"]
        head += [f"Power (W), {cmp}"] if cmp else []
        w.writerow(head)
        for r in table["rows"]:
            c = r["csv"]
            row = [r["name"], r["duration_s"], "" if r["power_w"] is None else round(r["power_w"])]
            row += [c.get("set_on", ""), c.get("from", ""), c.get("to", ""), c.get("held", "")]
            row += ["" if r["cmp_w"] is None else round(r["cmp_w"])] if cmp else []
            w.writerow(row)
    return out.getvalue()


# --- the view -----------------------------------------------------------------------------------------------


def plural(n: int, what: str) -> str:
    """``1 road run``, ``2 road runs``."""
    return f"{n} {what[:-1] if n == 1 else what}"


def compute(request: Request, pid: str, fid: str, from_: str, through: str, compare: str, cmp_from: str,
            cmp_through: str, surface: str, monotone: bool = True, sessions: str = "",
            capability: bool = True, mode: str = "gap") -> dict:  # fmt: skip
    root = request.app.state.root
    units = get_profile(root, pid)["units"]
    meta = F.read_meta(root, pid, fid)
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}, not {mode!r}")
    tap = tap_why = None
    if meta.get("sport") == "run":
        tap, tap_why = tap_or_why(root, pid, fid)
        mode = "tap" if mode == "tap" and tap is not None else "gap"  # without a Tap, GAP
        tap = tap if mode == "tap" else None
    else:
        mode = None
    fit_lo, fit_hi = SE.fit_range(meta)
    fit_ids = set(F.load_fit(root, pid, fid).session_ids)
    # each range: (from, through) or (from, through, ids), with how its label starts ("fit" for the fit's set)
    if sessions not in SESSIONS:
        raise ValueError(f"sessions must be one of {', '.join(SESSIONS)}, not {sessions!r}")
    if sessions == "all":
        ranges, labels = [(None, None)], ["All"]
    elif sessions == "range":
        ranges, labels = [(fit_lo, fit_hi)], [f"Fit's dates, {range_label(fit_lo, fit_hi).lower()}"]
    elif sessions == "fit":
        ranges, labels = [(fit_lo, fit_hi, fit_ids)], ["fit"]
    else:
        ranges = [_range(_day(from_, "From"), _day(through, "Through"))]
        labels = [range_label(*ranges[0])]
    if compare == "dates":
        ranges.append(_range(_day(cmp_from, "Compare from"), _day(cmp_through, "Compare through")))
        labels.append(range_label(*ranges[1]))
    elif compare == "fit_range":
        ranges.append((fit_lo, fit_hi))
        labels.append(f"Fit's dates, {range_label(fit_lo, fit_hi).lower()}")
    elif compare == "fit":
        ranges.append((fit_lo, fit_hi, fit_ids))
        labels.append("fit")
    elif compare == "all":
        ranges.append((None, None))
        labels.append("All")
    elif compare:
        if not compare.isdigit() or int(compare) < 1:
            raise ValueError(f"compare must be dates, fit_range, fit, all or a number of days, not {compare!r}")
        today = datetime.now().astimezone().date()
        ranges.append((today - timedelta(days=int(compare) - 1), today))
        labels.append(range_label(None, None, int(compare)))
    src, lines, skipped = SE.best_efforts(root, pid, fid, ranges, surface or None, capability, tap=tap)
    run = src.sport == "run"
    ens = src.fit.ensemble
    what = "rides" if not run else "runs" if src.surface == "all" else f"{src.surface} runs"
    fit_surface = SE.fit_surface(meta)
    fit_what = "rides" if not run else "runs" if fit_surface == "all" else f"{fit_surface} runs"
    labels = [
        f"The fit's {plural(len(ln.rows), fit_what)}" if lab == "fit" else f"{lab} ({plural(len(ln.rows), what)})"
        for lab, ln in zip(labels, lines, strict=True)
    ]
    # the fit's sessions that are no longer usable
    lost = None
    if "fit" in (sessions, compare):
        rows = {r["id"]: r for r in A.list_activities(root, pid)}
        used = {r["id"] for ln, rng in zip(lines, ranges, strict=True) if len(rng) == 3 for r in ln.rows}
        gone = [a for a in fit_ids if a not in used]
        excluded = sum(1 for a in gone if a in rows and rows[a]["exclude"])
        missing = sum(1 for a in gone if a not in rows)
        other = len(gone) - excluded - missing
        parts = [f"{n} {w}" for n, w in ((excluded, "now excluded"), (missing, "no longer in the library"),
                                         (other, "unreadable or without the data")) if n]  # fmt: skip
        if parts:
            lost = f"Of the fit's {len(fit_ids)} sessions, " + ", ".join(parts) + "; left out."
    main_set = "the fit's " + fit_what if sessions == "fit" else SURFACE_STR[src.surface] if run else "rides"
    iso = lambda d: d.isoformat() if d else None
    in_force = {"from": iso(ranges[0][0]), "through": iso(ranges[0][1]),
                "surface": fit_surface if sessions == "fit" else src.surface}  # fmt: skip

    # durations from the shortest shown up to the longest any line reaches
    reach = np.zeros(len(E.DURATIONS), bool)
    for ln in lines:
        reach |= np.isfinite(ln.env.best)
    lo_s = E.RUN_MIN_S if run else 1
    top = np.flatnonzero(reach)
    last = E.DURATIONS[top[-1]] if len(top) else 0
    cap = lines[0].cap
    if cap:
        last = max(last, cap.d[-1])  # the estimate goes on past the longest run
    cols = np.flatnonzero((E.DURATIONS >= lo_s) & (E.DURATIONS <= last))
    d = E.DURATIONS[cols]

    if run:
        unit = pace_unit(units)

        def to_y(v):  # best average speeds: drawn however slow
            return pace_from_speed(v, unit, recorded=False)
    else:

        def to_y(v):
            return np.asarray(v, float)

    out_lines = [line_out(ln, lab, cols, to_y, ens, monotone) for ln, lab in zip(lines, labels, strict=True)]
    cap_out = capability_out(cap, lines[0], cols, to_y) if cap else None
    arrays = [ln.get(k) for ln in out_lines + [cap_out or {}] for k in ("y", "lo95", "hi95", "lo68", "hi68")]
    values = _finite(arrays + [ln["observed"]["y"] for ln in out_lines if "observed" in ln])
    out = {
        "sport": src.sport,
        "title": f"Best {ADJUSTED[mode] + ' pace' if run else 'power'} by duration"
        + ("" if main_set == "rides" else f", {main_set}"),
        "mode": mode,
        "tap_why": tap_why,
        "set": main_set,
        "sessions": sessions or "custom",
        "in_force": in_force,
        "sessions_note": lost,
        "surface": src.surface,
        "surfaces": [[k, v.capitalize()] for k, v in SURFACE_STR.items()] if run else None,
        "x": d,
        "x_range": [float(d[0]), float(d[-1])] if len(d) > 1 else None,
        "x_ticks": [[k, v] for k, v in E.TICKS.items() if len(d) and d[0] <= k <= d[-1]],
        "x_format": fmt.hint("clock"),
        "lines": out_lines,
        "capability": cap_out,
    }
    if run:
        lo, hi = (float(values.min()) * 0.98, float(values.max()) * 1.02) if len(values) else (None, None)
        tag = " TAP" if tap else ""  # the cursor's readout says which
        out.update(y_label=f"{mode.upper()}, min/{unit}", y_format=fmt.hint("pace", f"/{unit}{tag}"), y_invert=True,
                   y_range=[lo, hi] if lo else None, y_ticks=pace_ticks(lo, hi) if lo else None)  # fmt: skip
        out["table"] = race_rows(lines, labels, cols, units, ens, mode) if len(d) else None
    else:
        out.update(y_label="W", y_format=fmt.hint("num", "W", 0), y_invert=False,
                   y_range=[0.0, 1.05 * float(values.max())] if len(values) else None, y_ticks=None)  # fmt: skip
        out["table"] = ride_rows(lines, labels, cols) if len(d) else None
    for ln in out_lines:
        ln.pop("raw")
        ln.get("observed", {}).pop("raw", None)

    gw, sp = F.grade_window(src.params), F.run_speed(src.params)
    mono = (
        "The thick line is monotone: at each duration, the best effort held for that long or longer, since "
        "a longer effort was also held for every shorter time. The thin dotted line is the observed best. "
        if monotone
        else "The lines are the observed bests, as recorded. "
    )
    rules = ("Windows never span a pause, a recording gap or a stretch flagged as bad data or found automatically "
             f"(heart rate outside {A.HR_MIN_BPM:.0f}–{A.HR_MAX_BPM:.0f} bpm"
             + (f", speed over {A.MAX_RUN_SPEED:g} m/s, grade steeper than {A.MAX_GRADE_PCT:.0f} %, climbing faster "
                f"than {A.MAX_CLIMB:g} m/s or descending faster than {A.MAX_DESCENT:g} m/s vertically" if run else "")
             + f", with {A.AUTO_MARGIN_S:.0f} s either side). Excluded activities are left out. ")  # fmt: skip
    if run:
        note = ("Grade-adjusted pace is speed × the fit's grade factor f(grade), with the fit's grade window "
                f"(±{gw:g} m) and {SPEED_STR[sp]}. Past the grades its data cover, the factor is as its published "
                "curve and the heart-rate model have it. It comes from heart rate at training paces, so on a hill "
                f"the shortest durations extrapolate it in intensity. {mono}{rules}")  # fmt: skip
        if tap:
            how = "its fitted trail offset" if tap.fitted else "the time-matched offset of its trail runs' baselines"
            stop = f"{STOPPED_M_PER_S:g} m/s ({fmt.pace(1 / STOPPED_M_PER_S, units)})"
            note = (
                f"Terrain-adjusted pace (TAP): on trail, each sample's GAP is raised to the flat-road pace with "
                f"the same steady heart rate, by the fit's trail offset of {tap.offset:.1f} bpm ({how}); road "
                f"keeps its GAP, and a trail sample slower than {stop} GAP counts zero. {TAP_CAVEAT} {note}"
            )
        if ens is not None and any(ln["bands"] for ln in out_lines):
            each = "each with its own trail offset and" if tap and tap.n_draws else "each"
            note += (f"Bands from the fit's {len(ens.draws)} parameter draws, {each} evaluated on the windows that are "
                     f"best under the fitted parameters (the best window of each of the {SE.CONTENDERS} best "
                     "sessions at each duration), so a draw's own best elsewhere is missed. ")  # fmt: skip
        else:
            note += "The fit has too few parameter draws for a band. "
        if cap:
            note += f"{CAP_STR} "
    else:
        note = f"Recorded power. {mono}{rules}"
    if skipped:
        note += f"{len(skipped)} {what} could not be read. "
    out["note"] = note + "Click a point or a table row to open the session that set it."
    out["skipped"] = [{"id": a, "reason": r} for a, r in skipped]
    return out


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
    surface: str = "",
    monotone: bool = True,
    sessions: str = "",
    capability: bool = True,
    mode: str = "gap",
):
    """Best efforts of every non-excluded session of the fit's sport from ``from`` through ``through`` (local
    dates, empty for open), and with ``compare`` ("dates" for cmp_from..cmp_through, or a number of days ending
    today) a second line; for runs, those of ``surface`` (road, trail or all; empty for the fit's). With
    ``monotone`` (the default) each line comes monotone (with bands for runs under a fit with draws) and as
    observed; without, as observed only, with its own bands and notes. Runs:
    grade-adjusted pace under the fit's grade factor and the race-distance table, and with ``capability`` (the
    default) the main line's capability estimate, from 1 min to 12 h, with its times in the table; rides: power
    and the standard-duration table. The tables' records
    are always from the monotone curve. Runs' ``mode`` is "gap" or "tap"; a fit without a Tap gives GAP, with
    ``tap_why`` saying why (as it does whatever the mode), and ``mode`` says which was used."""
    out = compute(request, pid, fid, from_, through, compare, cmp_from, cmp_through, surface, monotone, sessions,
                  capability, mode)  # fmt: skip
    if out["table"]:
        for r in out["table"]["rows"]:
            del r["csv"]
    return NumpyJSONResponse(out)


@router.get("/api/p/{pid}/fits/{fid}/efforts.csv")
def efforts_csv(
    pid: str,
    fid: str,
    request: Request,
    from_: str = Query("", alias="from"),
    through: str = "",
    compare: str = "",
    cmp_from: str = "",
    cmp_through: str = "",
    surface: str = "",
    sessions: str = "",
    capability: bool = True,
    mode: str = "gap",
):
    """The Best efforts table as CSV, for the same query as the view (records always from the monotone curve)."""
    out = compute(request, pid, fid, from_, through, compare, cmp_from, cmp_through, surface, sessions=sessions,
                  capability=capability, mode=mode)  # fmt: skip
    if not out["table"]:
        raise ValueError("no sessions in this range")
    name = f"best efforts {out['set']}{' TAP' if out['mode'] == 'tap' else ''}.csv"
    return Response(table_csv(out["sport"], out["table"]).encode(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(name)}"})  # fmt: skip


def medal_name(s: int) -> str:
    """As Strava names its lengths: ``30 s``, ``8 min``, ``2 h``."""
    return f"{s} s" if s < 60 else f"{s // 60} min" if s < 3600 else f"{s // 3600} h"


def medals_out(root, pid: str, fid: str, aid: str, units: str) -> dict:
    """The records a session set (see ``SE.medals``), each with its length's name, its value, where it lies (minutes
    into the session) and a tooltip; ``tip`` says how they are found."""
    meta = F.read_meta(root, pid, fid)
    run = meta.get("sport") == "run"
    out = []
    for m in SE.medals(root, pid, fid, aid):
        name = medal_name(m.duration_s)

        def val(x):
            return f"{fmt.pace(1 / x, units)} GAP" if run else f"{x:.0f} W"

        before = (f"the best before was {val(m.previous)}, on {m.previous_on.isoformat()}" if m.previous is not None
                  else "the first effort this long")  # fmt: skip
        out.append({"duration_s": m.duration_s, "name": name, "value_str": val(m.value),
                    "from_min": m.start_s / 60, "to_min": (m.start_s + m.duration_s) / 60,
                    "tip": f"Best {name}: {val(m.value)} from {fmt.duration(m.start_s)}; {before}."})  # fmt: skip
    lengths = "from 1 min, where grade-adjusted pace holds up" if run else "from 5 s"
    what = f"GAP under fit {meta.get('name') or fid!r}" if run else "power"
    tip = (f"Records in {what}, at Strava's Best Efforts lengths ({lengths}): the session's best for the length beat "
           "every earlier session's.")  # fmt: skip
    return {"medals": out, "tip": tip}


@router.get("/api/p/{pid}/fits/{fid}/sessions/{aid}/medals")
def session_medals(pid: str, fid: str, aid: str, request: Request):
    """The records the session set (see ``medals_out``); none when the fit is of the other sport."""
    root = request.app.state.root
    return NumpyJSONResponse(medals_out(root, pid, fid, A.check_aid(aid), get_profile(root, pid)["units"]))
