"""Workouts: the library, live parsing with a preview, and import from Zwift (.zwo) and FIT workout files."""

import math
from typing import Literal

import numpy as np
from fastapi import APIRouter, File, Request, UploadFile
from pydantic import BaseModel

from mikes_app.core import workouts as wk
from mikes_app.server import fmt
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.store import workouts as store
from mikes_app.store.profiles import get_profile

router = APIRouter()

MAX_POINTS = 1500  # chart points sent per series; longer sessions are subsampled
PACE_STEPS_MIN = (0.25, 0.5, 1.0, 2.0, 5.0, 10.0)
SLOWEST_MIN = 30.0  # slower than this per unit (walking, rest) is left off the pace strip


class WorkoutIn(BaseModel):
    name: str
    sport: Literal["run", "ride"]
    text: str


class ParseIn(BaseModel):
    sport: Literal["run", "ride"]
    text: str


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
        v = np.asarray(channels["v"])[idx]
        with np.errstate(divide="ignore"):
            y = np.where(v > 0, wk.UNIT_M[unit] / v / 60.0, np.nan)
        y = np.where(y <= SLOWEST_MIN, y, np.nan)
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


def preview(w, settings, units: str) -> dict:
    flat = wk.flatten(w, settings)
    return {
        "steps": step_rows(flat, w.sport, units),
        "totals": totals(flat, w.sport, units),
        "intensity": intensity(flat.t, flat.channels, w.sport, units),
    }


@router.get("/api/p/{pid}/workouts")
def list_workouts(pid: str, request: Request):
    return {"workouts": store.list_workouts(request.app.state.root, pid)}


@router.post("/api/p/{pid}/workouts")
def add_workout(pid: str, body: WorkoutIn, request: Request):
    return store.add_workout(request.app.state.root, pid, body.name, body.sport, body.text)


@router.post("/api/p/{pid}/workouts/parse")
def parse(pid: str, body: ParseIn, request: Request):
    """Text -> normalized text, errors by line, and a preview of the steps (empty while there are errors)."""
    root = request.app.state.root
    units = units_of(request, pid)
    w, errors = wk.parse_workout(body.text, body.sport)
    out = {"ok": not errors, "text": None, "errors": [{"line": n, "message": m} for n, m in errors], "steps": [],
           "totals": None, "intensity": None}  # fmt: skip
    if w is not None:
        try:
            out.update(preview(w, store.get_settings(root, pid), units), text=wk.format_workout(w))
        except ValueError as e:  # a workout that reads but cannot be laid out, e.g. far too long
            out.update(ok=False, errors=[{"line": 0, "message": str(e)}])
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
