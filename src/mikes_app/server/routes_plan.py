"""Pacing plans for a stored route: the plan with every display string, saved settings, and the plan as a Garmin
course or a timed GPX.

The browser sends the target as typed plus which of the linked fields was edited; that field sets the plan's total
time and the others are derived from it. ``hold`` says what the plan keeps even: pace, GAP or TAP. Average TAP
(``pacing.Tap``), as a target or held, needs a plan's model with road and trail grade curves and a trail offset. Technical sections are text in the display unit, along the direction of
travel; ``technical_unit`` and ``technical_reversed`` say what the text was written for, so a change of units or
direction rewrites it (``settings.technical`` in the response) instead of silently moving the sections.

Elevation smoothing is the profile's route setting, not a plan setting; exports carry the stored elevation,
unsmoothed. A route a search found can be planned ``as_searched``: on the search's own elevation with its road and
trail curves, so the plan's time is the time the search budgeted.

The plan's model (``fit``) is a run fit, the current one by default; it gives Average TAP, the heart-rate strip
and, unless a curve is chosen, the grade adjustment (see ``Ctx``).

A route recorded with timestamps also gets the recording's own figures (``recorded_out``), apart from the plan's.

``workout`` (Predict's text format) holds the plan to a workout step by step in place of the target: each step's
pace target, resolved with the profile's efforts, is the held pace, GAP or TAP over the step's distance or time
(``workout_schedule``, ``pacing.PlanSettings.schedule``).

``limits`` bound each stretch's pace, GAP, TAP or vertical speed (``pacing.plan``); their values are text in the
display units, and ``limits_units`` says which units they were written in, so a change of units rewrites them.
``aid_stop_min`` stops the plan at each passing of an aid station.
"""

import csv
import dataclasses
import functools
import io
import itertools
import re
import time
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import numpy as np
from fastapi import APIRouter, Request
from fastapi.responses import Response
from hrmodel.sessions import GAP_S
from pydantic import BaseModel, Field, field_validator, model_validator

from mikes_app.core import pacing
from mikes_app.core import surface as surface_core
from mikes_app.core import workouts as wk
from mikes_app.core.curves import for_search
from mikes_app.core.fit_course import course_fit
from mikes_app.core.gpx import Track, read_gpx, write_gpx
from mikes_app.server import fmt
from mikes_app.server.display import thin, thin_index
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.server.pace import moving_pace, pace_axis
from mikes_app.server.routes_curves import curve_out, support_str
from mikes_app.store import curves as curve_store
from mikes_app.store import profiles as profile_store
from mikes_app.store import routes as route_store
from mikes_app.store import surface_labels as labels_store
from mikes_app.store import workouts as workout_store
from mikes_app.store.fs import NotFound, read_json
from mikes_app.store.profiles import get_profile

router = APIRouter()

LEVELS = (68, 95)
MIN_TAIL_DRAWS = 5  # a band level needs at least this many draws beyond each of its edges
SAVED = route_store.LAST_PLAN
INTERVAL_LABEL = "grade-adjustment uncertainty only"
TAP_INTERVAL_LABEL = "grade-adjustment and trail-offset uncertainty"

VSPEED_CAP = {"ft": 10000.0, "m": 3048.0}  # per hour

GRADE_STOPS = ((-20, "#000080"), (-10, "#0000ff"), (-3, "#00ffff"), (0, "#00ff00"), (3, "#ffff00"), (10, "#ff0000"),
               (20, "#800000"))  # fmt: skip
PACE_COLOURS = ("#0000ff", "#008000", "#ffff00", "#ff0000", "#800000")  # fast to slow, at the 5/25/50/75/95 % points
PACE_QUANTILES = (0.05, 0.25, 0.5, 0.75, 0.95)


class Target(BaseModel):
    field: Literal["time", "gap", "pace", "tap"]
    text: str


class Limit(BaseModel):
    """A bound on every stretch: a fastest or slowest pace, GAP or TAP (text m:ss per unit), or for vertical speed
    the fastest climb or fastest descent (text, ft/h or m/h). Blank text is a row not yet filled in."""

    quantity: Literal["pace", "gap", "tap", "vspeed"]
    bound: Literal["fastest", "slowest", "max_climb", "max_descent"]
    text: str = ""

    @model_validator(mode="after")
    def _bound_fits(self):
        if self.bound not in pacing.LIMIT_BOUNDS[self.quantity]:
            raise ValueError(f"a {self.quantity} limit cannot be {self.bound}")
        return self


HOLD_NAMES = {"pace": "pace", "gap": "GAP", "tap": "TAP"}
TARGET_NAMES = {"time": "Total time", "gap": "Average GAP", "pace": "Average pace", "tap": "Average TAP"}


class PlanSettingsIn(BaseModel):
    target: Target | None = None  # None: the route's default time
    hold: Literal["pace", "gap", "tap"] = "gap"  # what the plan keeps even; the target sets only the level
    fatigue_pct: float = Field(0.0, gt=-100.0, description="increase per hour of the held pace, %")
    split_pct: float = Field(0.0, gt=-100.0, description="final over initial held pace - 1, %; overrides fatigue")
    units: Literal["imperial", "metric"] | None = None  # None: the profile's
    curve: str | None = None  # curve id; None: the model's own, or without a run fit the current road curve
    fit: str | None = None  # the model: a run fit's id; None: the current run fit
    bias: float = Field(0.0, ge=-1.0, le=1.0, description="added to the grade factor per % grade, for allocating time")
    technical: str = ""
    technical_unit: Literal["mi", "km"] | None = None
    technical_reversed: bool | None = None
    as_searched: bool = False  # the search's elevation and road/trail curves; ``curve`` is then not used
    surface: Literal["route", "road", "trail"] = "route"  # road and trail: the route's own (map or search), or all one
    reverse: bool = False
    split_mode: Literal["distance", "distance-waypoints", "waypoints"] = "distance"
    level: Literal[68, 95] = 68
    step_averages: bool = False
    overlay: bool = False
    colour: Literal["none", "grade", "pace"] = "none"
    workout: str | None = None  # a workout's text: its steps set the time in place of the target
    limits: list[Limit] = []
    limits_units: Literal["imperial", "metric"] | None = None  # what the limits' text was written in
    aid_stop_min: float = Field(0.0, ge=0.0, le=600.0, description="stop at each passing of an aid station, min")

    @field_validator("workout")
    @classmethod
    def _blank_is_none(cls, v):
        return v if v and v.strip() else None

    @model_validator(mode="before")
    @classmethod
    def _tap_target_holds_tap(cls, data):
        """Settings from before ``hold`` existed: a TAP target held the TAP even."""
        if isinstance(data, dict) and "hold" not in data:
            t = data.get("target")
            if (t.get("field") if isinstance(t, dict) else getattr(t, "field", None)) == "tap":
                data = {**data, "hold": "tap"}
        return data

    @model_validator(mode="before")
    @classmethod
    def _drop_slowest_climb(cls, data):
        """Settings that hold a slowest-climb limit, no longer offered: the row is dropped."""
        if isinstance(data, dict) and isinstance(data.get("limits"), list):
            kept = [x for x in data["limits"] if not (isinstance(x, dict) and x.get("bound") == "min_climb")]
            if len(kept) < len(data["limits"]):
                data = {**data, "limits": kept}
        return data


class PlanRequest(PlanSettingsIn):
    range: tuple[float, float] | None = None  # a stretch of the profile, display units, for segment statistics


# ---------------------------------------------------------------- parsing and formatting


def parse_target(t: Target, unit: str) -> tuple[str, float]:
    """("time", s) | ("gap" | "pace" | "tap", s/m) from the text typed in a target field."""
    if t.field == "time":
        m = re.fullmatch(r"\s*(\d+):([0-5]?\d):([0-5]?\d)\s*", t.text)
        if not m:
            raise ValueError(f"Total time must be h:mm:ss, e.g. 6:30:00, not {t.text!r}")
        value = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
    else:
        m = re.fullmatch(r"\s*(\d+):([0-5]?\d)\s*", t.text)
        if not m:
            raise ValueError(f"{TARGET_NAMES[t.field]} must be m:ss per {unit}, e.g. 10:30, not {t.text!r}")
        value = (int(m[1]) * 60 + int(m[2])) / pacing.UNIT_M[unit]
    if value <= 0:
        raise ValueError("the target must be more than zero")
    return t.field, float(value)


LIMIT_NAMES = {
    ("pace", "fastest"): "Fastest pace", ("pace", "slowest"): "Slowest pace",
    ("gap", "fastest"): "Fastest GAP", ("gap", "slowest"): "Slowest GAP",
    ("tap", "fastest"): "Fastest TAP", ("tap", "slowest"): "Slowest TAP",
    ("vspeed", "max_climb"): "Fastest climb", ("vspeed", "max_descent"): "Fastest descent",
}  # fmt: skip


def parse_limit(lim: Limit, units: str) -> tuple[str, str, float]:
    """(quantity, bound, value) for pacing.PlanSettings.limits from a limit's text in ``units``: s/m, or m/s for
    vertical speed."""
    name = LIMIT_NAMES[lim.quantity, lim.bound]
    if lim.quantity == "vspeed":
        ele = "ft" if units == "imperial" else "m"
        try:
            v = float(lim.text.replace(",", "").strip())
        except ValueError:
            raise ValueError(f"{name} must be a number of {ele}/h, e.g. 3000, not {lim.text!r}") from None
        if not (np.isfinite(v) and v > 0):
            raise ValueError(f"{name} must be more than zero")
        return lim.quantity, lim.bound, v * (fmt.M_PER_FT if ele == "ft" else 1.0) / 3600.0
    unit = "mi" if units == "imperial" else "km"
    m = re.fullmatch(r"\s*(\d+):([0-5]?\d)\s*", lim.text)
    if not m or int(m[1]) * 60 + int(m[2]) <= 0:
        raise ValueError(f"{name} must be m:ss per {unit}, e.g. 10:30, not {lim.text!r}")
    return lim.quantity, lim.bound, (int(m[1]) * 60 + int(m[2])) / pacing.UNIT_M[unit]


def limit_text(quantity: str, value: float, units: str) -> str:
    """parse_limit's inverse: a limit's value as text in ``units``."""
    if quantity == "vspeed":
        return f"{value * 3600.0 / (fmt.M_PER_FT if units == 'imperial' else 1.0):.0f}"
    return mmss(value, units)


def hms(s: float) -> str:
    """Total-time field text, always h:mm:ss so it reads back unambiguously."""
    s = round(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def mmss(s_per_m: float, units: str) -> str:
    """Pace field text, ``10:30`` (per mile or km)."""
    return fmt.pace(s_per_m, units).split(" ")[0]


def dur_range(lo: float, hi: float) -> str | None:
    """``1:39–1:46`` (to the minute past an hour, else to the second), or None when the bounds read the same."""
    coarse = max(abs(lo), abs(hi)) >= 3600
    a, b = fmt.duration(lo, not coarse), fmt.duration(hi, not coarse)
    return None if a == b else f"{a}–{b}"


def pace_range(lo: float, hi: float, units: str) -> str | None:
    a, b = mmss(lo, units), mmss(hi, units)
    return None if a == b else f"{a}–{b}"


def with_range(mid: str, rng: str | None) -> str:
    return f"{mid} ({rng})" if rng else mid


def tech_text(sections, unit_m: float) -> str:
    return "\n".join(f"{a / unit_m:.2f}-{b / unit_m:.2f} {frac * 100:g}" for a, b, frac in sections)


BPM = re.compile(r"\d\s*bpm\b", re.IGNORECASE)
EXAMPLE_PACE = {"mi": "6:30/mi", "km": "4:00/km"}


def _step_lines(text: str) -> list[int]:
    """Line numbers of a workout's steps in written order: its lines that are neither blank nor a repeat's head, as
    core.workouts.parse_workout reads them."""
    lines = [(n, s.expandtabs(4).strip().lower()) for n, s in enumerate(text.splitlines(), 1)]
    return [n for n, s in lines if s and not wk._REPEAT.fullmatch(s)]


def workout_schedule(root, pid, text: str, unit: str = "mi") -> tuple[tuple, int, list[tuple[int, str]]]:
    """(pacing.PlanSettings.schedule, number of steps done, errors by line) of a run workout's text; with errors, an
    empty schedule. A step holds the pace of its target, resolved as Predict resolves it (a ramp's mean speed); a step
    needs a target with a pace, and its grade is the route's. An error suggests a pace per ``unit``."""
    give = f"give the step a pace, such as easy or {EXAMPLE_PACE[unit]}"
    w, errors = wk.parse_workout(text, "run")
    if errors:
        lines = text.splitlines()

        def why(n, m):
            if 0 < n <= len(lines) and BPM.search(lines[n - 1]):
                return f"{lines[n - 1].strip()}: a heart-rate target has no pace to hold on a route; {give}"
            return m

        return (), 0, [(n, why(n, m)) for n, m in errors]
    written = [x for item in w.steps for x in (item.steps if isinstance(item, wk.Repeat) else (item,))]
    races = any(t is not None and t.value in wk.RACE_M for x in written for t in (x.target, x.ramp_to))
    efforts = workout_store.resolved_settings(root, pid) if races else workout_store.get_settings(root, pid)
    held = {}
    for n, x in zip(_step_lines(text), written):
        ends = (x.target, x.ramp_to or x.target)
        speed = np.mean([wk.level(t, "run", efforts) for t in ends]) if x.target is not None else 0.0
        if speed > 0:
            held[id(x)] = 1.0 / speed
        else:
            why = "without a target" if x.target is None else "standing still"
            errors.append((n, f"{wk.format_step(x)}: {why}, there is no pace to hold on a route; {give}"))
    if errors:
        return (), 0, errors
    done = [x for x, _ in wk.executed(w)]
    sched = tuple(("time", x.duration_s, held[id(x)]) if x.distance is None else ("distance", x.distance_m, held[id(x)])
                  for x in done)  # fmt: skip
    return sched, len(done), []


def levels_for(n_draws: int) -> list[int]:
    # 68 % is offered whenever there are draws; wider levels need MIN_TAIL_DRAWS draws in each tail.
    if not n_draws:
        return []
    return [lv for lv in LEVELS if lv == 68 or round(n_draws * (1 - lv / 100) / 2, 9) >= MIN_TAIL_DRAWS]


# ---------------------------------------------------------------- TAP


def _fits():
    from mikes_app.store import fits

    return fits


@functools.lru_cache(maxsize=8)
def _tap_of(d: str, mtime: float) -> tuple[pacing.Tap | None, str | None]:
    """(Tap, None) from the stored run fit in d, its surface left to the plan; (None, why) when it cannot give one.
    The draws are the fit's ensemble's, each with a bootstrap replicate of the offset, paired by index."""
    from hrmodel.fit import Fit

    from mikes_app.core import offset as O

    fs = _fits()
    fit = Fit.load(d)
    model = fs.model_for(fit)
    if not fs.is_joint(model):
        return None, "the run fit has one grade curve; Road + trail with Separate grade curves gives TAP"

    def params(th):
        k, _, dd, p_d, tau_w = th[:5]
        return [k, dd * tau_w, p_d]

    ens = fit.ensemble
    have = ens is not None and len(ens.draws)
    if "delta_t" in fit.free:  # the fit's own offset on trail stretches, under each of its draws
        j = fit.names.index("delta_t")
        draws = np.array([[th[j], *params(th)] for th in ens.draws], float) if have else None
        return pacing.Tap(float(fit.theta[j]), *params(fit.theta), draws=draws, fitted=True), None
    off = O.of_fit(fit, fs.fit_surfaces(read_json(f"{d}/meta.json")))
    if off is None:
        return None, "the run fit has runs of one surface only, so no trail offset"
    draws = None
    if have:
        offs = off.draws[np.arange(len(ens.draws)) % len(off.draws)]
        draws = np.array([[o, *params(th)] for o, th in zip(offs, ens.draws)], float)
    return pacing.Tap(off.value, *params(fit.theta), draws=draws), None


def tap_source(root, pid, fid=None) -> tuple[pacing.Tap | None, str | None]:
    """The Tap of run fit ``fid``, by default the current one; or (None, why)."""
    fs = _fits()
    fid = fid or fs.get_current(root, pid, "run")
    if fid is None:
        return None, "there is no run fit yet"
    d = fs.fit_dir(root, pid, fid)
    try:
        return _tap_of(str(d), (d / "result.json").stat().st_mtime)
    except ValueError as e:  # a model since changed
        return None, f"the run fit cannot be read ({e})"


def tap_or_why(root, pid, fid=None) -> tuple[pacing.Tap | None, str | None]:
    """(the Tap of run fit ``fid``, None) or (None, why TAP is not available, as a sentence)."""
    try:
        tap, why = tap_source(root, pid, fid)
    except (LookupError, OSError):
        tap, why = None, "the run fit cannot be read"
    return tap, None if tap else f"TAP needs a run fit with road and trail grade curves: {why}."


@functools.lru_cache(maxsize=8)
def _model_curves(d: str, mtime: float) -> dict:
    """{"road": GradeCurve, and a joint fit's "trail" one} of the run fit in d, as Publish builds them; empty when
    the fit gives no road curve."""
    from hrmodel.fit import Fit

    from mikes_app.server.routes_fits import published_curve

    fs = _fits()
    try:
        fit = Fit.load(d)
        joint = fs.is_joint(fit.model_name)
        out = {}
        for surface in fs.SURFACES if joint else ("road",):
            p = Path(d) / fs.curve_file(surface)
            if not p.is_file():
                continue
            with np.load(p) as z:
                tab = {k: z[k] for k in z.files}
            if len(tab["grade_pct"]) < 2:
                continue
            gc = published_curve(fit, tab, surface)
            form = fs.curve_form(fit, surface)
            gc.meta = {"kind": "fitted", "support": [float(tab["grade_pct"][0]), float(tab["grade_pct"][-1])],
                       **({"fit_curve": surface} if joint else {}), **({"form": form} if form else {})}  # fmt: skip
            out[surface] = gc
    except ValueError:  # a model since changed
        return {}
    return out if "road" in out else {}


def model_curves(root, pid, fid) -> dict:
    """``_model_curves`` of a stored run fit, each named after it."""
    d = _fits().fit_dir(root, pid, fid)
    name = read_json(d / "meta.json").get("name") or fid
    curves = _model_curves(str(d), d.stat().st_mtime)
    joint = len(curves) > 1
    return {k: dataclasses.replace(c, name=f"{name}, {k}" if joint else name) for k, c in curves.items()}


def search_curve(root, pid, spec):
    """The grade curve a search names for a surface: a stored or built-in curve's id, or {"fit": id, "curve":
    "road" | "trail"} for one of a run fit's own curves (``model_curves``)."""
    if isinstance(spec, str):
        return curve_store.load_curve(root, pid, spec)
    curve = model_curves(root, pid, spec["fit"]).get(spec["curve"])
    if curve is None:
        raise ValueError(f"The run fit {spec['fit']} no longer gives the {spec['curve']} curve the search used.")
    return curve


def plan_surface(c, root, pid) -> str:
    """The surface a plan is for, as a joint fit reads it: trail when its grade adjustment is a trail one (stored
    for trail, a joint fit's trail curve, or the current trail adjustment and not also the current road one) or,
    planned with the route's road flags (a search's, or its map labels), when most of the route is trail; else
    road."""
    if c.plan.profile.road is not None:
        ds = np.diff(c.plan.profile.distance)
        return "trail" if ds[~c.plan.profile.road].sum() > ds.sum() / 2 else "road"
    return curve_surface(c, root, pid)


def curve_surface(c, root, pid) -> str:
    """plan_surface by the grade adjustment alone."""
    cur = curve_store.get_current(root, pid)
    trail = c.curve_info["surface"] == "trail" or c.curve.meta.get("fit_curve") == "trail"
    return "trail" if trail or c.curve_id == cur["trail"] != cur["road"] else "road"


# ---------------------------------------------------------------- the plan


class Ctx:
    """A computed plan with the units, model, curve and settings it was computed under.

    The model is a run fit, the current one unless the settings pin one, and gives TAP and the heart-rate strip
    and, unless a curve is chosen, the grade adjustment: a joint fit's road and trail curves stretch by stretch
    where the route has road flags (an imported route's map labels, a found route's search), else its road curve.
    Without a run fit the default curve is the current road one. Planned as searched or paired, ``curves`` holds
    the road and trail curves and ``curve`` is the road one."""

    def __init__(self, root, pid, rid, s: PlanSettingsIn):
        self.root, self.pid = root, pid
        self.units = s.units or get_profile(root, pid)["units"]
        self.unit = "mi" if self.units == "imperial" else "km"
        self.unit_m = pacing.UNIT_M[self.unit]
        self.ele_unit = "ft" if self.units == "imperial" else "m"
        self.ele_k = 1.0 / fmt.M_PER_FT if self.units == "imperial" else 1.0
        self.route = route_store.get_route(root, pid, rid)
        self.smoothing_m = profile_store.get_settings(root, pid)["route_smooth_m"]
        track, waypoints = read_gpx(route_store.gpx_path(root, pid, rid))
        self.stored = track
        self.searchable = route_store.load_searched(root, pid, rid)
        self.searched = None

        fs = _fits()
        self.fit_id, self.fit_meta, self.fit_pinned = s.fit or fs.get_current(root, pid, "run"), None, bool(s.fit)
        if self.fit_id is not None:
            self.fit_meta = fs.read_meta(root, pid, self.fit_id)  # NotFound for a pinned fit since deleted
            if self.fit_meta.get("sport") != "run":
                raise ValueError(f"fit {self.fit_id} is a {self.fit_meta.get('sport')} fit, not a run fit")

        # the route's road and trail: a found route's from its search, an imported route's from its map labels
        lab = flags = None
        set_all = s.surface != "route"  # the settings say all road or all trail
        self.unknown = None  # why the route's own road and trail are not known, when they are not
        if s.as_searched:
            sr, used = self.searchable, self.route.get("metadata", {}).get("search", {}).get("curves")
            if sr is None or not used:
                raise ValueError("This route was not found by a search, so it cannot be planned as searched.")
            track = Track(lat=sr["lat"], lon=sr["lon"], ele=sr["ele_m"], time=np.full(len(sr["lat"]), np.nan))
            road = np.full(len(sr["lat"]), s.surface == "road") if set_all else sr["road"]
            self.searched = pacing.Searched(elevation=sr["ele_m"], road=road)
        elif set_all:
            flags = np.full(len(track.lat), s.surface == "road")
        elif self.searchable is None:
            lab = labels_store.route_labels(root, pid, rid, n=len(track.lat))
            lab = lab if lab is not None and np.any(lab < surface_core.OFF) else None
            if lab is None:
                self.unknown = labels_store.route_unknown(root, pid, rid)
        elif len(self.searchable["road"]) == len(track.lat):
            flags = np.asarray(self.searchable["road"], bool)
        else:
            self.unknown = "the search's road and trail no longer match its points"

        model = {} if s.as_searched or s.curve or self.fit_id is None else model_curves(root, pid, self.fit_id)
        self.model_gap, self.model_joint = bool(model), "trail" in model
        self.paired = "trail" in model and (lab is not None or flags is not None)
        if self.searched is not None:
            # As table files, which is how the search read them (a built-in's formula can differ slightly).
            specs = {k: used[k] for k in ("road", "trail")}
            ids = {k: c if isinstance(c, str) else None for k, c in specs.items()}  # None: a model's own
            n, what = self._use({k: for_search(search_curve(root, pid, c)) for k, c in specs.items()}, ids)
        elif model:
            pair = ("road", "trail") if self.paired else ("road",)
            n, what = self._use({k: model[k] for k in pair}, dict.fromkeys(pair))
        else:
            cid = s.curve or curve_store.get_current(root, pid)["road"]
            n, what = self._use({"road": curve_store.load_curve(root, pid, cid)}, {"road": cid})
        target = parse_target(s.target, self.unit) if s.target and not s.workout else None
        lim_units = s.limits_units or self.units
        self.limits = [lim for lim in s.limits if lim.text.strip()]
        limits = tuple(parse_limit(lim, lim_units) for lim in self.limits)
        tap_limits = any(q == "tap" for q, _, _ in limits) and not s.workout
        schedule, self.n_steps = (), 0
        if s.workout:
            schedule, self.n_steps, errors = workout_schedule(root, pid, s.workout, self.unit)
            if errors:
                raise ValueError("The workout cannot pace a route:\n" + "\n".join(f"line {n}: {m}" for n, m in errors))
        # map labels, short gaps filled; elsewhere the surface of most of the labelled route
        self.road = self.labels = self.counted = None
        if lab is not None:
            cnt = labels_store.route_labels(root, pid, rid, n=len(track.lat), counted=True)
            d = labels_store.track_distance(np.asarray(track.lat, float), np.asarray(track.lon, float))
            self.own = surface_core.own_of(lab, d)
            self.road = np.where(cnt < surface_core.OFF, cnt == surface_core.ROAD, self.own == surface_core.ROAD)
            self.labels, self.counted = lab, cnt
        elif flags is not None:
            self.road = flags
        by_search = self.searched is not None or flags is not None
        self.road_from = "setting" if set_all else "search" if by_search else "map" if lab is not None else None
        # TAP: trail where the route's flags say, else where the grade adjustment says
        tap, self.tap_why = tap_source(root, pid, self.fit_id)
        if tap is not None:
            tap = dataclasses.replace(tap, surface="segments" if self.road_from else curve_surface(self, root, pid))
        self.tap = tap
        self.interval_label = INTERVAL_LABEL
        if target and target[0] == "tap" and self.tap is None:
            raise ValueError(f"Average TAP is not available: {self.tap_why}.")
        if s.hold == "tap" and self.tap is None:
            raise ValueError(f"Even TAP is not available: {self.tap_why}.")
        if tap_limits and self.tap is None:
            raise ValueError(f"A TAP limit is not available: {self.tap_why}.")
        if ((target and target[0] == "tap") or s.hold == "tap" or tap_limits) and self.tap.n_draws:  # its draws join
            n = min(n, self.tap.n_draws) if n else self.tap.n_draws
            what, self.interval_label = "the plan", TAP_INTERVAL_LABEL
        self.n_draws = n
        self.levels = levels_for(n)
        if n and s.level not in self.levels:
            raise ValueError(
                f"{s.level} % intervals need at least {round(MIN_TAIL_DRAWS / ((1 - s.level / 100) / 2))} "
                f"{'grade-adjustment ' * (self.interval_label == INTERVAL_LABEL)}draws ({MIN_TAIL_DRAWS} in each "
                f"tail); {what} has {n}. Choose 68 %."
            )

        # Technical sections: as written (unit, direction) -> metres along the recorded route.
        D = float(self.route["distance_m"])
        t_unit = s.technical_unit or self.unit
        t_rev = s.reverse if s.technical_reversed is None else s.technical_reversed
        written = pacing.parse_technical(s.technical, t_unit)
        recorded = tuple((D - b, D - a, f) if t_rev else (a, b, f) for a, b, f in written)

        self.settings = pacing.PlanSettings(
            target=target,
            hold=s.hold,
            fatigue_per_h=s.fatigue_pct / 100.0,
            split_pct=s.split_pct,
            split_unit=self.unit,
            split_mode=s.split_mode,
            bias=s.bias,
            technical=recorded,
            smoothing_m=self.smoothing_m,
            reverse=s.reverse,
            level=s.level / 100.0,
            schedule=schedule,
            limits=limits,
            aid_stop_s=60.0 * s.aid_stop_min,
        )
        curve = (self.curves["road"], self.curves["trail"]) if len(self.curves) > 1 else self.curve
        self.plan = pacing.plan(
            track, curve, self.settings, waypoints, searched=self.searched, tap=self.tap, road=self.road
        )
        self.points = track
        self.waypoints = waypoints

        technical = s.technical
        if (t_unit, t_rev) != (self.unit, s.reverse):
            technical = tech_text(self.plan.technical_m, self.unit_m)
        echo_limits = [lim.model_dump() for lim in s.limits]
        if lim_units != self.units:
            for lim in echo_limits:
                if lim["text"].strip():
                    q, _, v = parse_limit(Limit(**lim), lim_units)
                    lim["text"] = limit_text(q, v, self.units)
        self.echo = {
            **s.model_dump(exclude={"range"}),
            "units": s.units,
            "technical": technical,
            "technical_unit": self.unit,
            "technical_reversed": s.reverse,
            "limits": echo_limits,
            "limits_units": self.units,
        }

    def _use(self, curves, ids) -> tuple[int, str]:
        """Plan with ``curves``, {"road": GradeCurve} or a road and trail pair, whose ids are ``ids`` (None for a
        model's own); the road one stands for the plan's curve. (Number of draws, paired by index, and what has
        them.)"""
        self.curves, self.curve_ids = curves, ids
        self.infos = {k: curve_store.describe(ids[k], c) for k, c in curves.items()}
        self.curve_id, self.curve, self.curve_info = ids["road"], curves["road"], self.infos["road"]
        with_draws = [i for i in self.infos.values() if i["n_draws"]]
        n = min(i["n_draws"] for i in with_draws) if with_draws else 0
        what = "the pair" if len(with_draws) > 1 else with_draws[0]["name"] if with_draws else ""
        return n, what

    def x(self, m):
        return np.asarray(m, dtype=float) / self.unit_m

    def stored_elevation(self) -> np.ndarray:
        """The route's stored elevation, unsmoothed, at the plan's points in the planned direction. Exports write
        it, so an exported route is smoothed once, like any other, when it is imported again. A searched route's
        points are its GPX's, one for one."""
        p, ele = self.points, self.stored.ele
        if len(ele) != len(p.lat):
            raise ValueError("This route's GPX and its searched points differ, so it cannot be exported as searched.")
        raw = Track(lat=p.lat, lon=p.lon, ele=ele, time=p.time)
        return pacing.build_profile(raw, smoothing_m=0.0, reverse=self.settings.reverse).elevation


def _range_str(lo, hi, fmt_one) -> str | None:
    a, b = fmt_one(lo), fmt_one(hi)
    return None if a == b else f"{a}–{b}"


def target_note(c: Ctx, s: PlanSettingsIn) -> str:
    """What the plan holds even, and where its target came from; or the workout it is held to."""
    if c.settings.schedule:
        return f"Held to the workout ({HOLD_NAMES[s.hold]}), {c.n_steps} step{'s' * (c.n_steps != 1)}"
    held = f"Even {HOLD_NAMES[s.hold]}"
    if s.target is not None:
        name = TARGET_NAMES[s.target.field]
        source = f"Typed: {name[0].lower()}{name[1:]}"
    elif c.plan.timed:
        source = f"Default: the GPX's elapsed time ({hms(c.plan.default_time_s)})"
    else:
        source = "Default: twice the world-record time for the route's flat-equivalent distance"
    return f"{held} · {source}{stops_note(c)}"


def stops_note(c: Ctx) -> str:
    """How the plan's aid-station stops enter its time, or nothing without stops."""
    st = [x for x in c.plan.stops if x.duration_s > 0]
    if not st:
        return ""
    return (f" · {len(st)} aid-station stop{'s' * (len(st) != 1)} of {fmt.duration(st[0].duration_s)}: the total time "
            "includes them, the average paces are over the moving time")  # fmt: skip


def targets(c: Ctx, s: PlanSettingsIn) -> dict:
    p, u = c.plan, c.units
    workout = bool(c.settings.schedule)  # then every field is a result
    driver = "workout" if workout else s.target.field if s.target else "time"
    ci = {"time": p.time_ci, "gap": p.avg_gap_ci, "pace": p.avg_pace_ci, "tap": None}
    tap = p.avg_tap_s_per_m
    out = {
        "driver": driver,
        "is_default": s.target is None and not workout,
        "note": target_note(c, s),
        "hold": {"value": s.hold, "bias_why": BIAS_IGNORED if s.hold == "pace" else None,
                 "tap_why": None if c.tap else f"Even TAP needs a run fit with road and trail grade curves: {c.tap_why}."},
        "time": {"text": hms(p.time_s), "value": p.time_s},
        "gap": {"text": mmss(p.avg_gap_s_per_m, u), "value": p.avg_gap_s_per_m},
        "pace": {"text": mmss(p.avg_pace_s_per_m, u), "value": p.avg_pace_s_per_m},
        "tap": {"text": mmss(tap, u) if tap else "", "value": tap, "available": c.tap is not None,
                "why": None if c.tap else f"Average TAP needs a run fit with road and trail grade curves: "
                f"{c.tap_why}."},
    }  # fmt: skip
    for k in ("time", "gap", "pace", "tap"):
        rng = None
        if k != driver and ci[k] is not None:
            rng = dur_range(*ci[k]) if k == "time" else pace_range(*ci[k], u)
        out[k]["interval"] = rng
    return out


BIAS_IGNORED = "An even pace shares the time out by distance alone, so the up/down bias has nothing to act on."

METRIC_TIPS = {
    "flat": "Distance weighted by the grade adjustment and technical sections; the up/down bias does not change it",
    "gap": "Time over the flat-equivalent distance",
    "initial_gap": "Where the fatigue trend starts. The trend covers the flat-equivalent distance in the planned time, "
    "so without fatigue it is the average GAP",
    "final_gap": "Where the fatigue trend ends: the initial GAP grown by the fatigue rate for the planned time",
    "initial_pace": "Where the fatigue trend starts. The trend covers the distance, technical sections counted at "
    "their extra effort, in the planned time, so without fatigue it is the average pace",
    "final_pace": "Where the fatigue trend ends: the initial pace grown by the fatigue rate for the planned time",
    "initial_tap": "Where the fatigue trend starts. The trend covers the TAP-equivalent distance (trail counted slower "
    "by δ) in the planned time, so without fatigue it is the average TAP",
    "final_tap": "Where the fatigue trend ends: the initial TAP grown by the fatigue rate for the planned time",
    "tap": "Terrain-adjusted pace, a flat-road-equivalent pace: trail counts at the GAP whose steady heart rate, the "
    "trail offset included, is that of flat road at this pace",
}


STOPS_TIP = (
    "A stop at each passing of a waypoint named as an aid station. A total time target includes them; a pace, "
    "GAP or TAP target sets the moving time, and they add to it"
)
LIMITED_TIP = (
    "The held level on the stretches no limit holds: they speed up or slow down from the even plan to make up "
    "the time the limits take or give"
)
LIMITS_TIP = (
    "Where a limit sets the plan: held back at a fastest pace, GAP or TAP, or a fastest climb or descent; "
    "pushed to a slowest one. The rest keeps one even level and finishes in the target's time"
)


def metrics(c: Ctx) -> list[dict]:
    """The plan's numbers; the recording's are in ``recorded``."""
    p, u = c.plan, c.units
    rows = []

    def add(key, label, value, text, tip=None):
        rows.append({"key": key, "label": label, "value": value, "str": text, "tip": tip or METRIC_TIPS.get(key)})

    def dist_ci(ci):
        return _range_str(*ci, lambda m: f"{m / c.unit_m:.2f}") if ci else None

    def pace_ci(ci):
        return pace_range(*ci, u) if ci else None

    add("distance", "Distance", p.distance_m, fmt.distance(p.distance_m, u))
    add("flat", "Flat-equivalent", p.flat_m, with_range(fmt.distance(p.flat_m, u), dist_ci(p.flat_ci)))
    add("gain", "Total gain", p.gain_m, fmt.elevation(p.gain_m, u))
    add("grades", "Grade range", [p.grade_min, p.grade_max], f"{p.grade_min:+.1f} / {p.grade_max:+.1f} %")
    add("time", "Time", p.time_s, with_range(fmt.duration(p.time_s), dur_range(*p.time_ci) if p.time_ci else None))
    stopped = [x for x in p.stops if x.duration_s > 0]
    moving = " (moving)" if stopped else ""
    if stopped:
        add("moving", "Moving time", p.moving_s, fmt.duration(p.moving_s))
        add("stops", "Aid-station stops", p.time_s - p.moving_s,
            f"{len(stopped)} × {fmt.duration(stopped[0].duration_s)}", STOPS_TIP)  # fmt: skip
    add("pace", f"Average pace{moving}", p.avg_pace_s_per_m,
        with_range(fmt.pace(p.avg_pace_s_per_m, u), pace_ci(p.avg_pace_ci)))  # fmt: skip
    speed = p.avg_speed_m_per_s * 3600
    add("speed", f"Average speed{moving}", p.avg_speed_m_per_s,
        f"{speed / fmt.M_PER_MI:.2f} mph" if u == "imperial" else f"{speed / 1000:.2f} km/h")  # fmt: skip
    add("gap", f"Average GAP{moving}", p.avg_gap_s_per_m,
        with_range(fmt.pace(p.avg_gap_s_per_m, u), pace_ci(p.avg_gap_ci)))  # fmt: skip
    held, name = c.settings.hold, HOLD_NAMES[c.settings.hold]
    bound = p.limited is not None and bool(p.limited.any())
    if held == "tap":  # its trend follows Average TAP
        add("tap", f"Average TAP{moving}", p.avg_tap_s_per_m, fmt.pace(p.avg_tap_s_per_m, u))
    if not c.settings.schedule:  # a workout has no fatigue trend
        tip = LIMITED_TIP if bound else None
        add(f"initial_{held}", f"Initial {name}", p.initial_held_s_per_m, fmt.pace(p.initial_held_s_per_m, u), tip)
        add(f"final_{held}", f"Final {name}", p.final_held_s_per_m, fmt.pace(p.final_held_s_per_m, u), tip)
    if bound:
        ds = np.diff(p.profile.distance)
        back, pushed = float(ds[p.limited > 0].sum()), float(ds[p.limited < 0].sum())
        text = " · ".join(f"{fmt.distance(m, u)} {what}" for m, what in ((back, "held back"), (pushed, "pushed"))
                          if m > 0)  # fmt: skip
        add("limited", "At a limit", back + pushed, text, LIMITS_TIP)
    if p.avg_tap_s_per_m is not None:
        if held != "tap":
            add("tap", f"Average TAP{moving}", p.avg_tap_s_per_m, fmt.pace(p.avg_tap_s_per_m, u))
        add("trail_gap", "Trail GAP at TAP", trail_gap(c), trail_gap_str(c), trail_gap_tip(c))
        rows[-1]["delta"] = p.tap_delta
    return rows


def adjustment_name(c: Ctx) -> str:
    """The plan's grade adjustment, by name."""
    if c.searched is not None:
        return "the search's road and trail grade adjustments"
    if c.paired:
        return f"{c.fit_meta.get('name') or c.fit_id}'s road and trail curves"
    return c.curve_info["name"]


def recorded_out(c: Ctx) -> dict | None:
    """The As recorded group: the GPX's elapsed and moving time, each with its average pace, GAP and TAP (see
    pacing.Recorded); None for a route without timestamps. Neither the target nor the hold changes it."""
    ov = c.plan.overlay
    if ov is None:
        return None
    r, u = ov.recorded, c.units
    stopped = f"{pacing.STOPPED_M_PER_S:g} m/s ({fmt.pace(1 / pacing.STOPPED_M_PER_S, u)})"
    no_tap = None if c.tap else f"TAP needs a run fit with road and trail grade curves: {c.tap_why}."
    if c.tap is None:
        tap_by = f"no TAP: {c.tap_why}"
    else:
        model = (c.fit_meta or {}).get("name") or c.fit_id
        tap_by = f"TAP by the model, {model}" if model else "TAP by the model"

    def cell(value, text, tip=None):
        return {"value": value, "str": text, "tip": tip}

    tips = {"elapsed": "From the first timestamp to the last, stops included",
            "moving": f"Only the stretches covered at {stopped} or faster"}  # fmt: skip
    rows = []
    for key in ("elapsed", "moving"):
        t = r.moving_s if key == "moving" else r.elapsed_s
        pace, gap, tap = r.averages(key == "moving")
        rows.append({"key": key, "label": key.capitalize(), "tip": tips[key], "time": cell(t, fmt.duration(t)),
                     "pace": cell(pace, fmt.pace(pace, u)), "gap": cell(gap, fmt.pace(gap, u)),
                     "tap": cell(tap, fmt.pace(tap, u), no_tap)})  # fmt: skip
    columns = [{"key": "time", "title": "Time"}, {"key": "pace", "title": "Pace"}, {"key": "gap", "title": "GAP"},
               {"key": "tap", "title": "TAP", "tip": no_tap}]  # fmt: skip
    return {
        "title": "As recorded",
        "columns": columns,
        "rows": rows,
        "caption": f"From the GPX's timestamps. GAP by {adjustment_name(c)}; {tap_by}.",
        "tip": f"The route as run, from its GPX's timestamps; the target and Hold constant do not change it. Moving "
        f"counts only the stretches covered at {stopped} or faster. Pace is the time over the distance. GAP is the "
        "time over the flat-equivalent distance, by the plan's grade adjustment with its technical sections. TAP is "
        "the time over the TAP-equivalent distance: each moving stretch counts at the TAP whose GAP on its surface "
        "is the stretch's own (on road its GAP, on trail faster by δ), and stopped stretches count nothing.",
    }


def trail_gap(c: Ctx, delta: float | None = None) -> float | None:
    """Trail GAP (s/m) at the plan's average TAP: slower than the TAP by ``delta`` (m/s), by default the plan's.
    None when delta is the TAP's whole speed or more, so no trail GAP matches it."""
    w = 1.0 / c.plan.avg_tap_s_per_m - (c.plan.tap_delta if delta is None else delta)
    return 1.0 / w if w > 0 else None


def trail_gap_str(c: Ctx) -> str:
    """``16:01 /mi (15:08–17:23)``: the interval is delta's, as trail GAP at the same average TAP."""
    ci = c.plan.tap_delta_ci
    lo, hi = (trail_gap(c, d) for d in ci) if ci else (None, None)
    rng = pace_range(lo, hi, c.units) if lo is not None and hi is not None else None
    return with_range(fmt.pace(trail_gap(c), c.units), rng)


def trail_gap_tip(c: Ctx) -> str:
    p, t = c.plan, c.tap
    found = "the search found" if c.road_from == "search" else "OpenStreetMap shows"
    where = {"segments": f"on the trail {found}", "trail": "on all of it: its grade adjustment is a trail one",
             "road": "nowhere: its grade adjustment is a road one"}[t.surface]  # fmt: skip
    if c.road_from == "setting":
        where = "on all of it, as Road and trail is set" if c.echo["surface"] == "trail" else (
            "nowhere, as Road and trail is set")  # fmt: skip
    ci = p.tap_delta_ci
    delta = f"δ = {p.tap_delta:.2f} m/s" + (f", {ci[0]:.2f}–{ci[1]:.2f}" if ci else "")
    gap = trail_gap(c)
    if gap is None:
        what = ("No trail GAP has the steady heart rate of flat road at the average TAP: the trail offset alone is "
                f"more ({delta}).")  # fmt: skip
    else:
        slower = fmt.pace(gap - p.avg_tap_s_per_m, c.units)
        what = (f"The trail GAP with the steady heart rate of flat road at the average TAP: {slower} slower than the "
                f"TAP ({delta}).")  # fmt: skip
    over = "the fit's draws" if t.fitted else "the fit's draws and the offset's bootstrap"
    lvl = f" Interval: {round(100 * c.settings.level)} % over {over}." if ci else ""
    off = "trail offset Δ, fitted on trail stretches" if t.fitted else "trail offset"
    return (f"{what} δ is the model's {off}, {t.offset:+.1f} bpm, over its heart rate per unit of effort at this "
            f"pace. This plan counts trail {where}.{lvl}")  # fmt: skip


def split_rows(c: Ctx, actual: bool) -> list[dict]:
    """The split table as numbers (seconds, display units), None where a row has no value. With ``actual`` and a
    recorded route, also the recorded time at each mark, and each split's recorded GAP and, with a Tap, TAP over its
    recorded time."""
    ov = c.plan.overlay if actual else None
    rows, prev, prev_tap = [], 0.0, 0.0
    for sp in c.plan.splits:
        x = sp.distance_m / c.unit_m
        whole_unit = f"{round(x)}" if abs(x - round(x)) < 1e-6 else f"{x:.2f}"
        mark = whole_unit if sp.kind == "distance" else "Finish" if sp.kind == "finish" else sp.name
        r = {"kind": sp.kind, "mark": mark, "x": x, "gain": None, "split": None, "split_lo": None, "split_hi": None,
             "pace": None, "gap": None, "tap": None, "cum": sp.elapsed_s, "cum_lo": sp.elapsed_lo,
             "cum_hi": sp.elapsed_hi, "aid": sp.aid, "leave": sp.depart_s,
             "stop": None if sp.depart_s is None else sp.depart_s - sp.elapsed_s,
             "actual": None, "diff": None, "actual_gap": None, "actual_tap": None, "actual_cum": None}  # fmt: skip
        if ov is not None:
            r["actual_cum"] = float(np.interp(sp.distance_m, ov.distance_m, ov.time_s))
        if sp.kind != "passing":
            flat = sp.flat_m if sp.flat_m else None  # a zero-length split has no pace
            r.update(gain=sp.gain_m * c.ele_k, split=sp.duration_s, split_lo=sp.duration_lo, split_hi=sp.duration_hi,
                     pace=sp.pace_s_per_m, gap=sp.moving_s / flat if flat else None,
                     tap=sp.moving_s / sp.tap_flat_m if sp.tap_flat_m else None)  # fmt: skip
            if ov is not None:
                r["actual"] = r["actual_cum"] - prev
                r["diff"] = r["actual"] - sp.duration_s
                r["actual_gap"] = r["actual"] / flat if flat else None
                prev = r["actual_cum"]
                if ov.tap_m is not None:
                    tap_at = float(np.interp(sp.distance_m, ov.distance_m, ov.tap_m))
                    r["actual_tap"] = r["actual"] / (tap_at - prev_tap) if tap_at > prev_tap else None
                    prev_tap = tap_at
        rows.append(r)
    return rows


def tap_column(c: Ctx) -> bool:
    """Splits show TAP where it differs from GAP: a plan with trail."""
    return c.plan.trail_m > 0


def _split_heading(c: Ctx) -> str:
    return "Waypoint" if c.settings.split_mode == "waypoints" else "Km" if c.unit == "km" else "Mile"


def splits(c: Ctx, actual: bool = False) -> dict:
    """The split table as display strings, with each cell's number under ``num`` for sorting."""
    u = c.units
    data = split_rows(c, actual)
    compared = any(r["actual_cum"] is not None for r in data)
    with_tap = tap_column(c) and not compared  # beside the recorded columns it would crowd the table
    actual_tap = compared and c.plan.overlay.tap_m is not None
    stopped = any(r["stop"] for r in data)

    def timed(mid, lo, hi):
        return with_range(fmt.duration(mid), dur_range(lo, hi) if lo is not None else None)

    rows = []
    for r in data:
        x, whole = r["x"], r["split"] is not None
        label = r["mark"] if r["kind"] in ("distance", "finish") else f"{r['mark']} ({x:.2f} {c.unit})"
        row = {
            "kind": r["kind"],
            "x": x,
            "label": label,
            "gain": f"{round(r['gain']):,}" if whole else fmt.MISSING,
            "split": timed(r["split"], r["split_lo"], r["split_hi"]) if whole else fmt.MISSING,
            "pace": mmss(r["pace"], u) if r["pace"] is not None else fmt.MISSING,
            "gap": mmss(r["gap"], u) if r["gap"] is not None else fmt.MISSING,
            "tap": mmss(r["tap"], u) if r["tap"] is not None else fmt.MISSING,
            "cumulative": timed(r["cum"], r["cum_lo"], r["cum_hi"]),
            "num": {k: r[k] for k in ("gain", "split", "pace", "gap", "tap")} | {"label": x, "cumulative": r["cum"]},
            "aid": r["aid"],
        }
        if stopped:
            row["stop"] = fmt.duration(r["stop"]) if r["stop"] else fmt.MISSING
            row["leave"] = fmt.duration(r["leave"]) if r["leave"] is not None else fmt.MISSING
            row["num"].update(stop=r["stop"], leave=r["leave"])
        if compared:
            d = r["diff"]
            row["actual"] = fmt.duration(r["actual"]) if whole else fmt.MISSING
            row["diff"] = fmt.MISSING if d is None else ("+" if d >= 0 else "−") + fmt.duration(abs(d))
            row["actual_gap"] = mmss(r["actual_gap"], u) if r["actual_gap"] is not None else fmt.MISSING
            row["actual_cumulative"] = fmt.duration(r["actual_cum"])
            row["num"].update(actual=r["actual"], diff=d, actual_gap=r["actual_gap"], actual_cumulative=r["actual_cum"])
            if actual_tap:
                row["actual_tap"] = mmss(r["actual_tap"], u) if r["actual_tap"] is not None else fmt.MISSING
                row["num"]["actual_tap"] = r["actual_tap"]
        rows.append(row)
    mode = c.settings.split_mode
    title = "Waypoint splits" if mode == "waypoints" else "Mile splits" if c.unit == "mi" else "Kilometre splits"
    columns = [
        {"key": "label", "title": _split_heading(c)},
        {"key": "gain", "title": f"Gain ({c.ele_unit})", "align": "right"},
        {"key": "split", "title": "Split", "align": "right"},
        {"key": "pace", "title": f"Pace (/{c.unit})", "align": "right"},
        {"key": "gap", "title": f"GAP (/{c.unit})", "align": "right"},
        *([{"key": "tap", "title": f"TAP (/{c.unit})", "align": "right"}] if with_tap else []),
        {"key": "cumulative", "title": "Cumulative", "align": "right"},
    ]
    if stopped:
        columns[-1]["tip"] = "Arriving at the mark; a split runs from leaving the one before"
        columns += [{"key": "stop", "title": "Stop", "align": "right", "tip": "The aid-station stop here"},
                    {"key": "leave", "title": "Leave", "align": "right", "tip": "Leaving the aid station"}]  # fmt: skip
    if compared:
        columns += [
            {"key": "actual", "title": "Actual split", "align": "right"},
            {"key": "diff", "title": "vs plan", "align": "right"},
            {"key": "actual_gap", "title": "Actual GAP", "align": "right"},
            *([{"key": "actual_tap", "title": "Actual TAP", "align": "right"}] if actual_tap else []),
            {"key": "actual_cumulative", "title": "Actual cumulative", "align": "right"},
        ]
    return {"title": title, "columns": columns, "rows": rows}


def splits_csv(c: Ctx, actual: bool, level: int) -> str:
    """The split table for a spreadsheet: times as h:mm:ss, interval bounds in columns of their own."""
    data = split_rows(c, actual)
    banded = any(r["cum_lo"] is not None for r in data)
    compared = any(r["actual_cum"] is not None for r in data)

    def t(s):
        return "" if s is None else ("-" if s < 0 else "") + hms(abs(s))

    def per_unit(s_per_m):
        return t(None if s_per_m is None else s_per_m * c.unit_m)

    def bounds(name):
        return [f"{name} low ({level} %)", f"{name} high ({level} %)"] if banded else []

    head = [_split_heading(c), f"Distance ({c.unit})", f"Gain ({c.ele_unit})", "Split", *bounds("Split")]
    with_tap = tap_column(c)
    stopped = any(r["stop"] for r in data)
    head += [f"Pace (/{c.unit})", f"GAP (/{c.unit})", *([f"TAP (/{c.unit})"] if with_tap else []), "Cumulative",
             *bounds("Cumulative"), *(["Stop", "Leave"] if stopped else [])]  # fmt: skip
    actual_tap = compared and c.plan.overlay.tap_m is not None
    if compared:
        head += ["Actual split", "Actual - plan", f"Actual GAP (/{c.unit})",
                 *([f"Actual TAP (/{c.unit})"] if actual_tap else []), "Actual cumulative"]  # fmt: skip
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(head)
    for r in data:
        row = [r["mark"], f"{r['x']:.2f}", "" if r["gain"] is None else round(r["gain"]), t(r["split"])]
        row += [t(r["split_lo"]), t(r["split_hi"])] if banded else []
        row += [per_unit(r["pace"]), per_unit(r["gap"]), *([per_unit(r["tap"])] if with_tap else []), t(r["cum"])]
        row += [t(r["cum_lo"]), t(r["cum_hi"])] if banded else []
        row += [t(r["stop"]), t(r["leave"])] if stopped else []
        if compared:
            row += [t(r["actual"]), t(r["diff"]), per_unit(r["actual_gap"]),
                    *([per_unit(r["actual_tap"])] if actual_tap else []), t(r["actual_cum"])]  # fmt: skip
        w.writerow(row)
    return out.getvalue()


def _on_grid(x, px, py, log=False):
    """Series (px, py), px non-decreasing, at the points x: its own value where x is one of its points (the last of
    tied ones), else on the straight line its chart draws between its neighbours (straight in log y on a log axis).
    NaN outside its span and between neighbours of which one is NaN, so its gaps stay gaps."""
    keep = np.r_[px[1:] > px[:-1], True]
    px, py = np.asarray(px, float)[keep], np.asarray(py, float)[keep]
    j = np.clip(np.searchsorted(px, x, side="right") - 1, 0, len(px) - 1)
    k = np.minimum(j + 1, len(px) - 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        v = np.log(py) if log else py
        w = (x - px[j]) / (px[k] - px[j])
        between = v[j] + w * (v[k] - v[j])
    between = np.exp(between) if log else between
    inside = (x >= px[0]) & (x <= px[-1])
    return np.where(px[j] == x, py[j], np.where(inside, between, np.nan))


def _join(parts, log=False):
    """Series on different x grids -> one sorted x grid with every series at every point of it (see _on_grid), so
    the cursor finds each series' value wherever that series covers the route."""
    if len(parts) == 1:
        return parts[0][0], [parts[0][1]]
    x = np.unique(np.concatenate([px for px, _ in parts]))
    return x, [_on_grid(x, px, py, log) for px, py in parts]


def _finite_range(arrays, cap_lo=-np.inf, cap_hi=np.inf):
    vals = np.concatenate([np.asarray(a, float).ravel() for a in arrays])
    vals = vals[np.isfinite(vals)]
    if not len(vals):
        return None
    return [float(max(vals.min(), cap_lo)), float(min(vals.max(), cap_hi))]


def _pace_y(arrays, unit: str) -> dict:
    """pace_axis, snapped to finer round paces when the values span too few of its round ones (an even pace)."""
    axis = pace_axis(arrays, unit)
    return axis if axis.get("ticks") or "range" not in axis else pace_axis(arrays, unit, least=3)


def paused(ov) -> np.ndarray:
    """Per overlay grid point: inside a pause, a recording gap longer than the session loader's GAP_S."""
    t = ov.time_s
    tg = t[0] + pacing.OVERLAY_GRID_S * np.arange(len(ov.grid_distance_m))
    k = np.clip(np.searchsorted(t, tg, "right") - 1, 0, len(t) - 2)
    return (t[k + 1] - t[k] > GAP_S) & (tg > t[k]) & (tg < t[k + 1])


def strips(c: Ctx, s: PlanSettingsIn) -> list[dict]:
    p = c.plan
    prof = p.profile
    x = c.x(prof.distance)
    ov = p.overlay if s.overlay else None
    step = s.step_averages
    edges = c.x(p.steps.edges_m)
    pace_k = c.unit_m / 60.0  # s/m -> min per unit
    vs_k = 3600.0 * c.ele_k  # m/s -> unit per hour

    def stepped(v):
        return np.r_[v, v[-1:]]  # a stepped line needs a value at the last edge too

    # band, step_band: (lo, hi) per point and per step; a step chart without a step band has none
    def strip(key, label, model, steps=None, actual=None, actual_steps=None, y=None, band=None, fmt_y=None,
              step_band=None):  # fmt: skip
        is_step = bool(step and steps is not None)
        if is_step:
            band = step_band
            xs, ys = edges, [stepped(steps)] + ([stepped(actual_steps)] if actual_steps is not None else [])
            ys += [stepped(band[0]), stepped(band[1])] if band is not None else []
        else:
            parts = [(x, model)] + ([actual] if actual is not None else [])
            xs, ys = _join(
                parts + ([(x, band[0]), (x, band[1])] if band is not None else []), (y or {}).get("log", False)
            )
            idx = thin_index(len(xs))
            if idx is not None:
                xs, ys = np.asarray(xs)[idx], [np.asarray(v)[idx] for v in ys]
        series = [{"label": "Plan", "y": ys[0], "step": is_step}]
        if actual is not None or (is_step and actual_steps is not None):
            series.append({"label": "Actual (GPX)", "y": ys[1], "step": is_step})
        out = {"key": key, "label": label, "x": xs, "series": series, "band": None, "y": y or {},
               "x_format": fmt.hint("num", c.unit, 2), "y_format": fmt_y}  # fmt: skip
        if band is not None:
            out["band"] = {"lo": ys[-2], "hi": ys[-1], "level": s.level, "label": f"{s.level} %, {c.interval_label}"}
        return out

    out = []
    out.append(strip("grade", "Grade (%)", prof.grade, fmt_y=fmt.hint("num", "%", 1)))
    out.append(strip("effort", "Effort (× flat)", p.factor, steps=p.steps.factor, fmt_y=fmt.hint("num", "× flat", 2)))

    def per_unit(s_per_m):  # the plan's pace, min per unit: drawn however slow
        return s_per_m * pace_k

    stopped = paused(ov) if ov else None

    def recorded(s_per_m, grid=True):  # the recording's: a break only where it was stopped
        p = moving_pace(s_per_m * pace_k, c.unit)
        return np.where(stopped, np.nan, p) if grid else p

    pace = per_unit(p.pace_s_per_m)
    a_pace = (c.x(ov.grid_distance_m), recorded(ov.pace_s_per_m)) if ov else None
    p_band = (per_unit(p.pace_lo), per_unit(p.pace_hi)) if p.pace_lo is not None else None
    p_steps = (per_unit(p.step_pace_lo), per_unit(p.step_pace_hi)) if p.step_pace_lo is not None else None
    shown = [pace] + ([a_pace[1]] if ov else []) + list((p_steps if step else p_band) or ())
    out.append(strip("pace", f"Pace (min/{c.unit})", pace, per_unit(p.steps.pace_s_per_m), a_pace,
                     recorded(ov.step_pace_s_per_m, False) if ov else None, band=p_band, step_band=p_steps,
                     y=_pace_y(shown, c.unit), fmt_y=fmt.hint("pace", f"/{c.unit}")))  # fmt: skip

    band = (p.elapsed_lo / 3600.0, p.elapsed_hi / 3600.0) if p.elapsed_lo is not None else None
    a_el = (c.x(ov.distance_m), ov.time_s / 3600.0) if ov else None
    top = _finite_range([p.elapsed_s / 3600.0] + ([band[1]] if band else []) + ([a_el[1]] if ov else []))[1]
    hstep = next((st for st in (0.25, 0.5, 1, 2, 3, 4, 6, 12, 24, 48) if top / st <= 5), 96)
    ticks = [[k * hstep, fmt.duration(k * hstep * 3600, seconds=False)] for k in range(int(top / hstep) + 1)]
    out.append(strip("elapsed", "Elapsed (h:mm)", p.elapsed_s / 3600.0, actual=a_el, band=band, y={"ticks": ticks},
                     fmt_y=fmt.hint("clock", scale=3600.0)))  # fmt: skip

    vs = p.vspeed_m_per_s * vs_k
    a_vs = (c.x(ov.grid_distance_m), ov.vspeed_m_per_s * vs_k) if ov else None
    cap = VSPEED_CAP[c.ele_unit]
    vs_range = _finite_range([vs] + ([a_vs[1]] if ov else []), -cap, cap)
    out.append(strip("vspeed", f"Vert. speed ({c.ele_unit}/h)", vs, p.steps.vspeed_m_per_s * vs_k, a_vs,
                     ov.step_vspeed_m_per_s * vs_k if ov else None, y={"range": vs_range},
                     fmt_y=fmt.hint("num", f"{c.ele_unit}/h", 0)))  # fmt: skip

    gap = per_unit(p.gap_pace_s_per_m)
    a_gap = (c.x(ov.grid_distance_m), recorded(ov.gap_pace_s_per_m)) if ov else None
    # per unit, with a Tap, the recording's TAP beside its GAP
    a_tap = recorded(ov.step_tap_pace_s_per_m, False) if step and ov and ov.tap_m is not None else None
    out.append(strip("gap", f"GAP (min/{c.unit})", gap, per_unit(p.steps.gap_pace_s_per_m), a_gap,
                     recorded(ov.step_gap_pace_s_per_m, False) if ov else None,
                     y=_pace_y([gap] + ([a_gap[1]] if ov else []) + ([a_tap] if a_tap is not None else []), c.unit),
                     fmt_y=fmt.hint("pace", f"/{c.unit}")))  # fmt: skip
    if a_tap is not None:
        out[-1]["series"].append({"label": "Actual TAP (GPX)", "y": stepped(a_tap), "step": True})
    return out


def map_colour(c: Ctx, mode: str) -> dict | None:
    p = c.plan
    if mode == "grade":
        stops = [[v, col] for v, col in GRADE_STOPS]
        legend = [{"color": col, "label": f"{v:+d}%" if v else "0%"} for v, col in GRADE_STOPS]
        return {"label": "Grade", "scalar": p.profile.grade, "stops": stops, "legend": legend}
    if mode == "pace":
        pace = p.pace_s_per_m * c.unit_m / 60.0
        q = np.quantile(pace[np.isfinite(pace)], PACE_QUANTILES)
        stops, legend = [], []
        for v, col in zip(q, PACE_COLOURS):
            if stops and v <= stops[-1][0]:
                continue  # interpolation stops must increase
            stops.append([float(v), col])
            legend.append({"color": col, "label": mmss(v * 60.0 / c.unit_m, c.units)})
        return {"label": f"Planned pace (/{c.unit})", "scalar": pace, "stops": stops, "legend": legend}
    return None


def _thin_colour(colour: dict | None) -> dict | None:
    """The colouring's per-point values, thinned the same way as the track they colour."""
    return colour and thin(colour, len(colour["scalar"]))


def _interp_segment(dist, values, a, b):
    """values on [a, b] with the ends interpolated: (distances, values)."""
    inside = (dist > a) & (dist < b)
    return np.r_[a, dist[inside], b], np.r_[np.interp(a, dist, values), values[inside], np.interp(b, dist, values)]


def segment(c: Ctx, x0: float, x1: float) -> dict | None:
    p, u = c.plan, c.units
    dist, D = p.profile.distance, p.distance_m
    a, b = sorted((float(x0) * c.unit_m, float(x1) * c.unit_m))
    a, b = max(a, 0.0), min(b, D)
    if b - a <= 0:
        return None
    d, z = _interp_segment(dist, p.profile.elevation, a, b)
    dz = np.diff(z)
    _, g = _interp_segment(dist, p.profile.grade, a, b)
    _, f = _interp_segment(dist, p.factor, a, b)
    flat = float(np.sum(0.5 * (f[1:] + f[:-1]) * np.diff(d)))
    t0, t1 = (float(p.arrival(v)) for v in (a, b))
    dur = t1 - t0
    moving = float(np.interp(b, dist, p.moving_elapsed_s) - np.interp(a, dist, p.moving_elapsed_s))
    dur_rng = arrive_rng = None
    if p.elapsed_draws is not None:
        k = np.array([p.arrival([a, b], el) for el in p.elapsed_draws])
        lo, hi = np.quantile(k[:, 1] - k[:, 0], [(1 - c.settings.level) / 2, (1 + c.settings.level) / 2])
        dur_rng = dur_range(lo, hi)
        lo, hi = np.quantile(k[:, 1], [(1 - c.settings.level) / 2, (1 + c.settings.level) / 2])
        arrive_rng = dur_range(lo, hi)
    xa, xb = a / c.unit_m, b / c.unit_m
    loss = -float(np.sum(np.minimum(dz, 0.0)))
    rows = [
        ("Stretch", f"{xa:.2f}–{xb:.2f} {c.unit}"),
        ("Length", fmt.distance(b - a, u)),
        ("Gain / loss", f"{fmt.elevation(float(np.sum(np.maximum(dz, 0.0))), u)} / {fmt.elevation(loss, u)}"),
        ("Average grade", f"{(z[-1] - z[0]) / (b - a) * 100:+.1f} %"),
        ("Steepest", f"{g.max():+.1f} % / {g.min():+.1f} %"),
        ("Flat-equivalent", fmt.distance(flat, u)),
        ("Planned time", with_range(fmt.duration(dur), dur_rng)),
        *([("Moving time", fmt.duration(moving))] if dur - moving >= 0.5 else []),
        ("Arrive at end", with_range(fmt.duration(t1), arrive_rng)),
        ("Average pace", fmt.pace(moving / (b - a), u)),
        ("Average GAP", fmt.pace(moving / flat, u) if flat > 0 else fmt.MISSING),
    ]
    return {
        "x0": xa,
        "x1": xb,
        "rows": [{"label": k, "value": v} for k, v in rows],
        "technical_range": f"{xa:.2f}-{xb:.2f}",
    }


def workout_note(c: Ctx) -> str | None:
    """Where a workout ends against the route: how far before the finish, or how much of it lies past."""
    f, u = c.plan.followed, c.units
    if f is None:
        return None
    if f.left_m >= 0.5:
        n = f.left_steps
        unused = f"its last {n} steps are not used" if n > 1 else "its last step is not used" if n else (
            "its last step is cut short")  # fmt: skip
        return f"The workout runs {fmt.distance(f.left_m, u)} past the finish; {unused}."
    if f.carried_m >= 0.5:
        return f"The workout ends {fmt.distance(f.carried_m, u)} before the finish; its last step carries on to it."
    return None


def limits_note(c: Ctx) -> str | None:
    """Why the limits change nothing, when they do not."""
    if not c.limits:
        return None
    if c.settings.schedule:
        return "The limits are not used: a workout sets each step's pace."
    if not c.plan.limited.any():
        return "No limit binds: the plan keeps within them all."
    return None


def limit_bands(c: Ctx) -> list[list]:
    """[[from, to, "back" | "pushed"], ...] in display units: where a limit holds the plan back or pushes it."""
    lim = c.plan.limited
    if lim is None or not lim.any():
        return []
    x = c.x(c.plan.profile.distance)
    edges = np.flatnonzero(np.diff(np.r_[0, lim, 0]))  # where runs of one value start and end, by segment
    out = []
    for i, j in itertools.pairwise(edges):
        if lim[i]:
            out.append([float(x[i]), float(x[j]), "back" if lim[i] > 0 else "pushed"])
    return out


def aid_note(c: Ctx) -> str:
    """Which aid stations the plan stops at."""
    st = c.plan.stops
    if not st:
        return "No waypoint on the route is named as an aid station, so the plan has no stops."
    n = len({x.name for x in st})
    return (f"{n} aid station{'s' * (n != 1)} by their waypoint names, passed {len(st)} "
            f"time{'s' * (len(st) != 1)}: a stop at each passing.")  # fmt: skip


def notes(c: Ctx, s: PlanSettingsIn) -> dict:
    out = {**_notes(c, s), "model": model_note(c), "bias": None, "workout": workout_note(c), "surface": surface_note(c),
           "limits": limits_note(c), "aid": aid_note(c)}  # fmt: skip
    if s.hold == "pace" and s.bias:
        out["bias"] = f"The up/down bias ({s.bias:+.3f}) is not used: an even pace shares time by distance alone."
    if c.interval_label == TAP_INTERVAL_LABEL:
        out["uncertainty"] = (f"Intervals: {s.level} % over {c.n_draws} draws, {TAP_INTERVAL_LABEL}. Each pairs a "
                              "grade-adjustment draw (the adjustment itself, when it has none) with a draw of the "
                              "model and a bootstrap replicate of its trail offset.")  # fmt: skip
    return out


def _notes(c: Ctx, s: PlanSettingsIn) -> dict:
    p = c.plan
    pct = p.outside_support * 100.0
    share = "<0.1" if pct < 0.05 else f"{pct:.1f}"
    if c.searched or c.paired:
        if pct == 0:
            support = "The whole route lies within the grades its road and trail grade adjustments cover."
        else:
            support = (
                f"{share} % of the route lies at grades outside its grade adjustments' support; there each carries on "
                f"by its own form{', as in the search' if c.searched else ''}."
            )
        if not c.n_draws:
            unc = "Neither grade adjustment has draws, so the plan has no intervals."
        else:
            none = [i["name"] for i in c.infos.values() if not i["n_draws"]]
            unc = (
                f"Intervals: {s.level} % over {c.n_draws} draws of the road and trail grade adjustments, paired, "
                f"{INTERVAL_LABEL}."
            )
            if none:
                unc += f" {none[0]} has no draws and adds no spread."
        return {"support": support, "uncertainty": unc, "outside_support": p.outside_support}
    info = c.curve_info
    sup = support_str(*c.curve.support)
    if c.curve_id in ("strava", "garmin"):
        beyond = "it is extended linearly"
    elif c.curve_id == "minetti":
        beyond = "the polynomial is extrapolated"
    elif info["kind"] == "fitted":
        beyond = "the fit's own grade factor is extrapolated"
    else:
        beyond = "a quadratic fitted to its table carries it on, scaled to meet it"
    if pct == 0:
        support = f"The whole route lies within the grades {info['name']} covers ({sup})."
    else:
        support = f"{share} % of the route lies at grades outside {info['name']}'s support ({sup}); there {beyond}."
    if not info["n_draws"]:
        unc = f"{info['name']} has no draws, so the plan has no intervals."
    else:
        unc = f"Intervals: {s.level} % over {info['n_draws']} draws, {INTERVAL_LABEL}."
        if 95 not in c.levels:
            unc += f" 95 % needs at least {round(MIN_TAIL_DRAWS / 0.025)} draws."
    return {"support": support, "uncertainty": unc, "outside_support": p.outside_support}


def surface_out(c: Ctx) -> list[list] | None:
    """[[from, to, "road" | "trail" | "dirt", assumed], ...]: where a route's map labels put it, in the plan's
    direction and display units, gaps in the map as the plan counts them (``core.surface.band``); all of it, when the
    settings set one surface; None without labels."""
    if c.road_from == "setting":
        return [[0.0, float(c.plan.profile.distance[-1]) / c.unit_m, c.echo["surface"], False]]
    if c.labels is None:
        return None
    d = labels_store.track_distance(np.asarray(c.points.lat, float), np.asarray(c.points.lon, float))
    total = float(d[-1])
    out = []
    for a, b, k, assumed in surface_core.band(c.labels, c.counted, d, c.own):
        a, b = (total - b, total - a) if c.settings.reverse else (a, b)
        out.append([a / c.unit_m, b / c.unit_m, k, assumed])
    return out


def as_searched_out(c: Ctx) -> dict | None:
    """What the panel says about an as-searched plan; None for an ordinary one."""
    if not c.searched:
        return None
    road, trail = c.infos["road"]["name"], c.infos["trail"]["name"]
    curves = f"road {road}, trail {trail}" if road != trail else f"{road} on roads and trails"
    return {
        "road": road,
        "trail": trail,
        "note": f"Planned as searched: the elevation and grade adjustments the search used ({curves}), so the time "
        "matches the search's budget.",
    }


def model_out(c: Ctx) -> dict | None:
    """The plan's run fit: id, name, whether the settings pin it and whether it is joint; None without one."""
    if c.fit_id is None:
        return None
    m = c.fit_meta
    joint = _fits().is_joint((m.get("model") or {}).get("name"))
    return {"id": c.fit_id, "name": m.get("name") or c.fit_id, "pinned": c.fit_pinned, "joint": joint}


def model_note(c: Ctx) -> str | None:
    """Which model the plan uses, and for what."""
    if c.fit_id is None:
        return None
    name = c.fit_meta.get("name") or c.fit_id
    if c.searched is not None:
        return f"GAP: the search's grade adjustments; TAP and heart rate: {name}."
    if not c.model_gap:
        return f"GAP: {c.curve_info['name']}; TAP and heart rate: {name}."
    how = ", its road and trail curves by stretch" if c.paired else ", its road curve" if c.model_joint else ""
    if c.paired and c.road_from == "setting":
        how = f", its {c.echo['surface']} curve"
    return f"GAP, TAP and heart rate: {name}{how}."


def surface_note(c: Ctx) -> dict:
    """What the plan counts as road and trail, and where that comes from: {"text", "unknown"}, ``unknown`` true when
    the route's own road and trail are not known, so the plan goes by its grade adjustment."""
    if c.road_from == "setting":
        return {"text": f"All {c.echo['surface']}, as set here: the route's own road and trail are not used.",
                "unknown": False}  # fmt: skip
    if c.road_from is not None:
        prof = c.plan.profile
        ds = np.diff(prof.distance)
        trail = 100 * ds[~prof.road].sum() / max(ds.sum(), 1e-9) if prof.road is not None else 0.0
        how = "as the search found it" if c.road_from == "search" else "by OpenStreetMap"
        text = f"Trail {trail:.0f} %, road {100 - trail:.0f} %, {how}."
        if c.labels is not None:
            d = np.diff(labels_store.track_distance(np.asarray(c.points.lat, float), np.asarray(c.points.lon, float)))
            gap = d[c.labels[:-1] >= surface_core.OFF].sum() / max(d.sum(), 1e-9)
            if gap >= 0.005:
                own = surface_core.NAMES[c.own]
                text += f" {100 * gap:.0f} % has no way on the map and counts as its neighbours' surface or {own}."
        return {"text": text, "unknown": False}
    as_ = curve_surface(c, c.root, c.pid)
    why = c.unknown or "the route has no map labels"
    what = "" if c.tap is None else ", so TAP is GAP" if as_ == "road" else ", so TAP runs all of it as trail"
    return {"text": f"Not known: {why}. The plan counts all of it as {as_}, as its grade adjustment is{what}. "
                    "Choose All road or All trail to set it.", "unknown": True}  # fmt: skip


def _plan(request: Request, pid: str, rid: str, s: PlanSettingsIn) -> Ctx:
    return Ctx(request.app.state.root, pid, rid, s)


def _saved_plan(request: Request, pid: str, rid: str) -> Ctx:
    """The plan the panel shows for the route: its saved settings, else the defaults. Saved settings that no longer
    plan (a deleted curve) also give the defaults, as in the panel."""
    root = request.app.state.root
    if SAVED in route_store.list_plans(root, pid, rid):
        try:
            return Ctx(root, pid, rid, PlanSettingsIn(**route_store.load_plan(root, pid, rid, SAVED)))
        except (ValueError, NotFound, OSError):
            pass
    return Ctx(root, pid, rid, PlanSettingsIn())


@router.post("/api/p/{pid}/routes/{rid}/plan")
def plan_route(pid: str, rid: str, body: PlanRequest, request: Request):
    c = _plan(request, pid, rid, body)
    p = c.plan
    prof = p.profile
    return NumpyJSONResponse({
        "settings": c.echo,
        "units": c.units,
        "dist_unit": c.unit,
        "ele_unit": c.ele_unit,
        "curve": curve_out(c.curve_info),
        "levels": c.levels,
        "level": body.level,
        "interval_label": c.interval_label if p.n_draws else None,
        "smoothing_m": c.smoothing_m,
        "smoothing_str": f"{c.smoothing_m:g} m",
        "as_searched": as_searched_out(c),
        "model": model_out(c),
        "searchable": c.searchable is not None and bool(c.route.get("metadata", {}).get("search")),
        "has_times": p.timed,
        "targets": targets(c, body),
        "default_target": {"field": "time", "text": hms(p.default_time_s)},
        "metrics": metrics(c),
        "recorded": recorded_out(c),
        "notes": notes(c, body),
        "surface": surface_out(c),
        "track": thin({
            "lat": prof.lat,
            "lon": prof.lon,
            "dist_disp": c.x(prof.distance),
            "ele_disp": prof.elevation * c.ele_k,
            "dist_unit": c.unit,
            "ele_unit": c.ele_unit,
            "x_format": fmt.hint("num", c.unit, 2),
            "y_format": fmt.hint("num", c.ele_unit, 0),
        }, len(prof.distance)),
        "technical_bands": [[a / c.unit_m, b / c.unit_m] for a, b, _ in p.technical_m],
        "limit_bands": limit_bands(c),
        "strips": strips(c, body),
        "splits": splits(c, body.overlay),
        "map_colour": _thin_colour(map_colour(c, body.colour)),
        "segment": segment(c, *body.range) if body.range else None,
    })  # fmt: skip


@router.get("/api/p/{pid}/routes/{rid}/plan/settings")
def get_settings(pid: str, rid: str, request: Request):
    root = request.app.state.root
    if SAVED not in route_store.list_plans(root, pid, rid):
        return {"settings": None}
    return {"settings": PlanSettingsIn(**route_store.load_plan(root, pid, rid, SAVED)).model_dump()}


@router.put("/api/p/{pid}/routes/{rid}/plan/settings")
def put_settings(pid: str, rid: str, body: PlanSettingsIn, request: Request):
    settings = body.model_dump()
    route_store.save_plan(request.app.state.root, pid, rid, SAVED, settings)
    return {"settings": settings}


class WorkoutText(BaseModel):
    text: str


@router.post("/api/p/{pid}/routes/{rid}/plan/workout")
def check_workout(pid: str, rid: str, body: WorkoutText, request: Request):
    """Whether a workout can pace the route: its errors by line, its number of steps, and why the model of the
    route's saved plan cannot hold TAP (None when it can)."""
    root = request.app.state.root
    route_store.get_route(root, pid, rid)
    saved = route_store.load_plan(root, pid, rid, SAVED) if SAVED in route_store.list_plans(root, pid, rid) else {}
    units = saved.get("units") or get_profile(root, pid)["units"]
    _, n, errors = workout_schedule(root, pid, body.text, "mi" if units == "imperial" else "km")
    try:
        tap, why = tap_source(root, pid, saved.get("fit"))
    except NotFound:  # the plan's fit was deleted: it takes the current one
        tap, why = tap_source(root, pid)
    return {"ok": not errors, "steps": n, "errors": [{"line": k, "message": m} for k, m in errors],
            "tap_why": None if tap else f"Even TAP needs a run fit with road and trail grade curves: {why}."}  # fmt: skip


def _filename(name: str, ext: str) -> str:
    return (re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip() or "route") + ext


def _download(data: bytes, media_type: str, filename: str) -> Response:
    return Response(data, media_type=media_type,
                    headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"})  # fmt: skip


# The plan's exports: POST plans with the body's settings (an empty object: the defaults); GET with the route's
# saved settings, for exporting without the Pacing Plan panel.


@router.post("/api/p/{pid}/routes/{rid}/course.fit")
def course_file(pid: str, rid: str, body: PlanSettingsIn, request: Request):
    return _course(_plan(request, pid, rid, body))


@router.get("/api/p/{pid}/routes/{rid}/course.fit")
def saved_course_file(pid: str, rid: str, request: Request):
    return _course(_saved_plan(request, pid, rid))


def _course(c: Ctx) -> Response:
    """The route as a course in the planned direction with its stored elevation, timed by the plan."""
    prof = c.plan.profile
    name = c.route["name"]
    data = course_fit(name, prof.lat, prof.lon, c.stored_elevation(), prof.distance, c.plan.elapsed_s)
    return _download(data, "application/vnd.ant.fit", _filename(name, ".fit"))


@router.post("/api/p/{pid}/routes/{rid}/splits.csv")
def splits_file(pid: str, rid: str, body: PlanSettingsIn, request: Request):
    c = _plan(request, pid, rid, body)
    data = splits_csv(c, body.overlay, body.level).encode()
    return _download(data, "text/csv; charset=utf-8", _filename(c.route["name"] + " splits", ".csv"))


@router.post("/api/p/{pid}/routes/{rid}/plan.gpx")
def plan_gpx(pid: str, rid: str, body: PlanSettingsIn, request: Request):
    return _timed_gpx(_plan(request, pid, rid, body))


@router.get("/api/p/{pid}/routes/{rid}/plan.gpx")
def saved_plan_gpx(pid: str, rid: str, request: Request):
    return _timed_gpx(_saved_plan(request, pid, rid))


def _timed_gpx(c: Ctx) -> Response:
    """The route in the planned direction with its stored elevation, its points timed by the plan from now."""
    prof = c.plan.profile
    name = c.route["name"]
    start = float(int(time.time()))
    track = Track(lat=prof.lat, lon=prof.lon, ele=c.stored_elevation(), time=start + c.plan.elapsed_s, name=name)
    return _download(write_gpx(track, c.waypoints), "application/gpx+xml", _filename(name + " plan", ".gpx"))
