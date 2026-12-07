"""Workouts: the library, live parsing with a preview and the records the workout would break, and import from Zwift
(.zwo) and FIT workout files."""

import math
from typing import Literal

import numpy as np
from fastapi import APIRouter, File, Request, UploadFile
from pydantic import BaseModel

from mikes_app.core import curves
from mikes_app.core import efforts as E
from mikes_app.core import records as R
from mikes_app.core import workouts as wk
from mikes_app.server import fmt
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.server.pace import pace_from_speed
from mikes_app.server.routes_plan import tap_or_why
from mikes_app.store import efforts as SE
from mikes_app.store import fits as F
from mikes_app.store import workouts as store
from mikes_app.store.profiles import get_profile

router = APIRouter()

MAX_POINTS = 1500  # chart points sent per series; longer sessions are subsampled
PACE_STEPS_MIN = (0.25, 0.5, 1.0, 2.0, 5.0, 10.0)


class WorkoutIn(BaseModel):
    name: str
    sport: Literal["run", "ride"]
    text: str


class ParseIn(BaseModel):
    sport: Literal["run", "ride"]
    text: str
    fit: str | None = None  # the fit whose Best efforts the workout is checked against; None: the sport's current one
    records_in: Literal["gap", "tap"] = "gap"  # the Best efforts curve it is checked against


def units_of(request: Request, pid: str) -> str:
    return get_profile(request.app.state.root, pid)["units"]


def pace_unit(units: str) -> str:
    return "mi" if units == "imperial" else "km"


def subsample(n: int) -> np.ndarray:
    """Indices of at most about MAX_POINTS samples out of n, always including the last."""
    step = max(1, math.ceil(n / MAX_POINTS))
    return np.unique(np.r_[np.arange(0, n, step), n - 1])


def _mmss(minutes: float) -> str:
    s = round(minutes * 60)
    return f"{s // 60}:{s % 60:02d}"


def pace_ticks(lo: float, hi: float) -> list:
    """[[minutes per unit, "m:ss"], ...] spanning lo..hi with at most about six ticks."""
    span = max(hi - lo, 1e-9)
    step = next((s for s in PACE_STEPS_MIN if span / s <= 6), PACE_STEPS_MIN[-1])
    first = math.floor(lo / step) * step
    n = int(math.ceil((hi - first) / step)) + 1
    return [[first + k * step, _mmss(first + k * step)] for k in range(n)]


def intensity(t, channels: dict, sport: str, units: str) -> dict:
    """The strip above the HR chart: pace (runs, axis inverted, m:ss ticks) or power (rides) per sample."""
    idx = subsample(len(t))
    x = np.asarray(t)[idx] / 60.0
    if sport == "run":
        unit = pace_unit(units)
        y = pace_from_speed(np.asarray(channels["v"])[idx], unit, recorded=False)  # planned: breaks only at a rest
        ok = y[np.isfinite(y)]
        ticks = pace_ticks(float(ok.min()), float(ok.max())) if len(ok) else None
        return {"label": f"Pace (/{unit})", "t": x, "y": y, "invert": True, "ticks": ticks,
                "x_format": fmt.hint("clock", scale=60.0), "y_format": fmt.hint("pace", f"/{unit}")}  # fmt: skip
    return {"label": "Power (W)", "t": x, "y": np.asarray(channels["w"])[idx], "invert": False, "ticks": None,
            "x_format": fmt.hint("clock", scale=60.0), "y_format": fmt.hint("num", "W", 0)}  # fmt: skip


def level_str(v: float, sport: str, units: str) -> str:
    if sport == "run":
        return "rest" if v <= 0 else fmt.pace(1.0 / v, units)
    return f"{v:.0f} W"


def target_str(step, lv, sport: str, units: str) -> str:
    """What the step asks for, resolved: ``6:30 /mi``, ``138–188 W``, ``easy: 10:00 /mi``, ``+4%``."""
    a, b = level_str(lv[0], sport, units), level_str(lv[1], sport, units)
    s = a if a == b else f"{a} → {b}"
    if step.target is not None and step.target.kind in ("effort", "pct"):
        named = wk.format_target(step.target) + ("" if step.ramp_to is None else " → " + wk.format_target(step.ramp_to))
        s = f"{named}: {s}"
    elif step.target is None:
        s = f"open (easy): {s}"
    if step.grade is not None:
        s += f", {step.grade:+g}%"
    if step.cadence is not None:
        s += f", {step.cadence:g} rpm"
    return s


def step_rows(flat, sport: str, units: str) -> list[dict]:
    rows = []
    for j, (step, rep) in enumerate(zip(flat.steps, flat.reps)):
        rows.append({
            "n": j + 1,
            "label": wk.format_step(step),
            "rep": None if rep is None else f"{rep[0]}/{rep[1]}",
            "start_min": float(flat.t[flat.bounds[j]] / 60.0),
            "duration_s": float(flat.durations[j]),
            "duration_str": fmt.duration(flat.durations[j]),
            "distance_str": fmt.distance(flat.distances[j], units) if sport == "run" else None,
            "target_str": target_str(step, flat.levels[j], sport, units),
        })  # fmt: skip
    return rows


def totals(flat, sport: str, units: str) -> dict:
    d = float(np.nansum(flat.distances)) if sport == "run" else None
    T = float(flat.durations.sum())
    return {
        "duration_s": T,
        "duration_str": fmt.duration(T),
        "distance_m": d,
        "distance_str": fmt.distance(d, units) if d is not None else None,
    }


def _lines_str(written: list[int], lines: list[int]) -> str:
    """``line 3``, ``lines 3–5``, ``lines 1, 4–6``: the lines of written steps ``written`` (sorted), with
    ``lines`` from ``wk.step_lines``; a range runs over consecutive steps."""
    parts, a = [], 0
    for k in range(1, len(written) + 1):
        if k == len(written) or written[k] != written[k - 1] + 1:
            lo, hi = lines[written[a]], lines[written[k - 1]]
            parts.append(str(lo) if lo == hi else f"{lo}–{hi}")
            a = k
    one = len(parts) == 1 and "–" not in parts[0]
    return ("line " if one else "lines ") + ", ".join(parts)


def _warning(f: R.Flag, of: list[int], lines: list[int], units: str, curve: str = "GAP") -> dict:
    """A flag as the UI shows it: ``text`` in full, ``name`` without the times and lines for a chart's tooltip, the
    ``lines`` and executed ``steps`` its spans touch, its ``window`` and ``spans`` in minutes. A personal record
    names its ``curve``, GAP or TAP."""
    dur, gap = fmt.duration(f.duration_s), f"{fmt.pace(1.0 / f.gap, units)} GAP"
    where = _lines_str(sorted({of[j] for j in f.steps}), lines)
    at = f"from {fmt.duration(f.start_s)} to {fmt.duration(f.start_s + f.duration_s)} ({where})"
    if f.kind == "personal":
        what, rec = f"faster than your best {dur} {curve}", fmt.pace(1.0 / f.speed, units)
        text = f"{dur} {at} at {gap}: {what} ({rec}, {f.on.isoformat()})"
    else:
        what = f"faster than the world record for {fmt.distance(f.distance_m, units)}" + " on the flat" * f.graded
        rec = fmt.duration(f.wr_s)
        text = f"{dur} {at} at {gap}: {what} ({rec})"
    return {
        "kind": f.kind,
        "text": text,
        "name": f"{dur} at {gap}: {what}, {rec}",
        "lines": sorted({lines[of[j]] for j in f.span_steps}),
        "steps": list(f.span_steps),
        "window": [f.start_s / 60.0, (f.start_s + f.duration_s) / 60.0],
        "spans": [[a / 60.0, b / 60.0] for a, b in f.spans],
    }


def records(root, pid: str, w, flat, text: str, units: str, fid: str | None = None,
            mode: str = "gap") -> tuple[list[dict], str | None, str | None, str | None, dict | None]:  # fmt: skip
    """(the records workout ``w``, typed as ``text`` and laid out as ``flat``, would break, as ``_warning``s and, when
    a window is longer than every effort on record, a note of kind "longer"; what they were checked against; the
    curve used, "gap" or "tap"; why TAP is not available, or None; the workout's mean-maximal curve beside the
    all-time best, as ``compared`` gives it.) The personal check is against the all-time Best efforts of run fit
    ``fid`` (default the current one), in ``mode`` (GAP without the fit's Tap), the workout's windows at GAP under
    its grade factor; without a fit or an effort it is left out, and grades are adjusted by Strava's GAP. A ride is
    not checked; its power curve is compared with the Best efforts of ride fit ``fid``."""
    if w.sport != "run":
        fid = fid or F.get_current(root, pid, "ride")
        best, name = _best(root, pid, fid, "ride", None)[:2]
        return [], None, None, None, compared(R.power_curve(flat), best, "ride", units, "power", name)
    fid = fid or F.get_current(root, pid, "run")
    tap, tap_why = tap_or_why(root, pid, fid)
    tap = tap if mode == "tap" else None
    mode = "tap" if tap else "gap"
    best, name, src, why = _best(root, pid, fid, "run", tap)
    factor = (lambda g: F.grade_factor(src.model, src.fit.theta, g)) if src else curves.builtin("strava")
    chk = R.check(w, flat, factor, best, wk.UNIT_M[pace_unit(units)])
    of, lines = wk.written_index(w), wk.step_lines(text)
    out = [_warning(f, of, lines, units, mode.upper()) for f in chk.flags]
    if chk.longest is not None:
        msg = (f"Longer than any effort on record ({fmt.duration(chk.longest)}): windows past that are checked "
               "against the men's world records only")  # fmt: skip
        out.append({"kind": "longer", "text": msg, "name": None, "lines": [], "steps": [], "window": None,
                    "spans": []})  # fmt: skip
    note = f"Checked against the men's world records only: {why}."
    if best:
        note = (f"Checked against the men's world records and your all-time Best efforts under fit {name!r}, in "
                f"{mode.upper()}.")  # fmt: skip
    return out, note, mode, tap_why, compared(chk.curve, best, "run", units, mode, name)


def _best(root, pid: str, fid: str | None, sport: str, tap) -> tuple:
    """(the all-time Best efforts of fit ``fid`` or None, the fit's name, its source or None, why there is no curve
    or None)."""
    if not fid:
        return None, None, None, f"there is no {sport} fit"
    try:
        if F.read_meta(root, pid, fid).get("sport") != sport:
            return None, None, None, f"fit {fid} is not a {sport} fit"
        best, src = SE.all_time_best(root, pid, fid, tap)
    except ValueError as e:  # no grade factor
        return None, None, None, str(e)
    except (LookupError, OSError):
        return None, None, None, f"the files of fit {fid} cannot be read"
    name = src.meta.get("name") or fid
    return best, name, src, None if best else f"the fit's {sport}s have no best efforts"


def compared(curve: R.Curve | None, best: R.Best | None, sport: str, units: str, mode: str,
             name: str | None) -> dict | None:  # fmt: skip
    """The chart of the workout's mean-maximal curve (pace for a run, in ``mode``; power for a ride) and the all-time
    best at the same durations, which stops at the longest effort on record; None without a curve."""
    if curve is None:
        return None
    keep = curve.d >= (E.RUN_MIN_S if sport == "run" else 1)
    d, y = curve.d[keep], curve.y[keep]
    if not len(d):
        return None
    rec = np.full(len(d), np.nan)
    if best is not None:
        for i, t in enumerate(d):
            at = best.at(t)
            if at is not None:
                rec[i] = at[0]
    lines = [{"label": "This workout", "y": y}]
    about = ("This workout: its best effort of each length, any window of the workout, so a longer window can beat "
             "a shorter one.")  # fmt: skip
    if best is not None:
        lines.append({"label": "All-time best", "y": rec})
        about += (f" All-time best: the Best efforts of fit {name!r} over all its sessions, at each length the best "
                  "held that long or longer.")  # fmt: skip
    out = {"x": d, "x_range": [float(d[0]), float(d[-1])] if len(d) > 1 else None,
           "x_ticks": [[k, v] for k, v in E.TICKS.items() if d[0] <= k <= d[-1]], "x_format": fmt.hint("clock"),
           "lines": lines, "about": about,
           "note": None if best is not None else "No Best efforts to compare with."}  # fmt: skip
    if sport == "run":
        unit = pace_unit(units)
        for ln in lines:
            ln["y"] = pace_from_speed(ln["y"], unit, recorded=False)
        ok = np.concatenate([ln["y"][np.isfinite(ln["y"])] for ln in lines])
        if not len(ok):  # standing still throughout, with no efforts to compare
            return None
        lo, hi = float(ok.min()) * 0.98, float(ok.max()) * 1.02
        out.update(title=f"Best {mode.upper()} by duration", y_format=fmt.hint("pace", f"/{unit}"), y_invert=True,
                   y_range=[lo, hi], y_ticks=pace_ticks(lo, hi))  # fmt: skip
    else:
        top = max(float(np.nanmax(ln["y"])) for ln in lines if np.isfinite(ln["y"]).any())
        out.update(title="Best power by duration", y_format=fmt.hint("num", "W", 0), y_invert=False,
                   y_range=[0.0, 1.05 * top], y_ticks=None)  # fmt: skip
    return out


def with_records(rows: list[dict], warnings: list[dict]) -> None:
    """Each row of ``step_rows`` (steps as executed) gets the records whose windows touch it, as {kind, text}."""
    for j, row in enumerate(rows):
        row["records"] = [{"kind": x["kind"], "text": x["text"]} for x in warnings if j in x["steps"]]


def preview(flat, sport: str, units: str) -> dict:
    return {
        "steps": step_rows(flat, sport, units),
        "totals": totals(flat, sport, units),
        "intensity": intensity(flat.t, flat.channels, sport, units),
    }


@router.get("/api/p/{pid}/workouts")
def list_workouts(pid: str, request: Request):
    return {"workouts": store.list_workouts(request.app.state.root, pid)}


@router.post("/api/p/{pid}/workouts")
def add_workout(pid: str, body: WorkoutIn, request: Request):
    return store.add_workout(request.app.state.root, pid, body.name, body.sport, body.text)


@router.post("/api/p/{pid}/workouts/parse")
def parse(pid: str, body: ParseIn, request: Request):
    """Text -> normalized text, errors by line, and a preview of the steps (empty while there are errors); the records
    the workout would break (``warnings``, see ``records``), each step with those whose windows touch it
    (``records``), ``records_note``, ``records_in`` (the curve used), ``records_tap_why``, and ``compared``: the
    workout's best effort by duration beside the all-time Best efforts."""
    root = request.app.state.root
    units = units_of(request, pid)
    w, errors = wk.parse_workout(body.text, body.sport)
    out = {"ok": not errors, "text": None, "errors": [{"line": n, "message": m} for n, m in errors], "steps": [],
           "totals": None, "intensity": None, "warnings": [], "records_note": None, "records_in": None,
           "records_tap_why": None, "compared": None}  # fmt: skip
    if w is None:
        return NumpyJSONResponse(out)
    settings = store.resolved_settings(root, pid)
    try:
        flat = wk.flatten(w, settings)
        out.update(preview(flat, w.sport, units), text=wk.format_workout(w))
    except ValueError as e:  # a workout that reads but cannot be laid out, e.g. far too long
        out.update(ok=False, errors=[{"line": 0, "message": str(e)}])
        return NumpyJSONResponse(out)
    out["warnings"], out["records_note"], out["records_in"], out["records_tap_why"], out["compared"] = records(
        root, pid, w, flat, body.text, units, body.fit, body.records_in
    )
    with_records(out["steps"], out["warnings"])
    return NumpyJSONResponse(out)


@router.post("/api/p/{pid}/workouts/import")
def import_workout(pid: str, request: Request, file: UploadFile = File(...)):
    """A .zwo or .fit workout file -> {name, sport, text, notes}; notes list what could not be carried over."""
    name = file.filename or ""
    data = file.file.read()
    if name.lower().endswith(".zwo") or data.lstrip()[:1] == b"<":
        imp = wk.read_zwo(data)
    elif name.lower().endswith(".fit") or data[8:12] == b".FIT":
        imp = wk.read_fit_workout(data, pace_unit(units_of(request, pid)))
    else:
        raise ValueError(f"{name or 'the file'}: expected a Zwift workout (.zwo) or a FIT workout (.fit)")
    w = imp.workout
    return {
        "name": w.name or name.rsplit(".", 1)[0] or "Imported workout",
        "sport": w.sport,
        "text": wk.format_workout(w),
        "notes": imp.notes,
    }


@router.get("/api/p/{pid}/workouts/{wid}")
def get_workout(pid: str, wid: str, request: Request):
    return store.get_workout(request.app.state.root, pid, wid)


@router.put("/api/p/{pid}/workouts/{wid}")
def update_workout(pid: str, wid: str, body: WorkoutIn, request: Request):
    return store.update_workout(request.app.state.root, pid, wid, body.name, body.sport, body.text)


@router.delete("/api/p/{pid}/workouts/{wid}")
def delete_workout(pid: str, wid: str, request: Request):
    store.delete_workout(request.app.state.root, pid, wid)
    return {"ok": True}
