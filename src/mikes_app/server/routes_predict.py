"""HR prediction for a workout or a route's pacing plan, from a stored fit; the per-profile prediction settings; the
same forecast as a strip of the Pacing Plan."""

import datetime as dt
import re
from typing import Literal

import numpy as np
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from mikes_app.core import predict as pr
from mikes_app.core import workouts as wk
from mikes_app.core.trend import fit_trend
from mikes_app.server import fmt
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.server.routes_plan import SAVED, Ctx, PlanSettingsIn, plan_surface
from mikes_app.server.routes_workouts import (
    intensity,
    pace_unit,
    records,
    step_rows,
    subsample,
    totals,
    units_of,
    with_records,
)
from mikes_app.store import routes as route_store
from mikes_app.store import workouts as store
from mikes_app.store.fs import read_json

router = APIRouter()

EXCLUDED = "Not modeled: heat, altitude, and how the session is actually executed."
TABLE_LEVEL = 68


class SettingsIn(BaseModel):
    easy_pace: str | None = None  # m:ss per mile or km, the profile's unit
    recovery_pace: str | None = None  # "" for easy pace
    threshold_pace: str | None = None
    pace_3k: str | None = None  # "" for the default (store.race_defaults)
    pace_5k: str | None = None
    pace_10k: str | None = None
    ftp_w: float | None = Field(None, gt=0, le=2000)
    cadence_rpm: float | None = Field(None, gt=0, le=250)


class Source(BaseModel):
    kind: Literal["workout", "route"]
    text: str | None = None  # workout text
    sport: Literal["run", "ride"] = "run"
    rid: str | None = None  # route id
    surface: Literal["road", "trail"] = "road"  # a route's, under a joint fit; workouts are road


class BaselineIn(BaseModel):
    mode: Literal["forecast", "manual"] = "forecast"
    bpm: float | None = Field(None, gt=20, lt=230)


class PredictIn(BaseModel):
    source: Source
    fit: str | None = None  # None: the profile's current fit for the sport
    date: dt.date | None = None  # None: today
    baseline: BaselineIn = BaselineIn()
    threshold_bpm: float | None = Field(None, gt=20, lt=250)
    outer: bool = False  # add the fit's held-out scatter as an outer band
    records_in: Literal["gap", "tap"] = "gap"  # a workout's personal records: the GAP or TAP Best efforts curve


# ---------------------------------------------------------------- settings


def _mmss(s: float) -> str:
    s = round(s)
    return f"{s // 60}:{s % 60:02d}"


def _pace(text: str, unit: str, what: str) -> float:
    m = re.fullmatch(r"\s*(\d+):([0-5]\d)\s*", text or "")
    if not m or not int(m[1]) * 60 + int(m[2]) > 0:
        raise ValueError(f"{what} must be m:ss per {unit}, e.g. 9:30, not {text!r}")
    return (int(m[1]) * 60 + int(m[2])) / wk.UNIT_M[unit]


def settings_out(s: wk.Settings, units: str, defaults: dict) -> dict:
    """Paces as m:ss in the profile's unit. A race pace is "" when unset; ``pace_<race>_derived`` is the pace it then
    takes, from ``defaults`` (``store.race_defaults``), and ``pace_<race>_source`` where that comes from. Recovery
    pace is "" when unset, and ``recovery_pace_derived`` (easy pace) is the pace it then takes."""
    unit = pace_unit(units)
    race = {}
    for k in wk.RACE_M:
        p = getattr(s, f"pace_{k}")
        race[f"pace_{k}"] = "" if p is None else _mmss(p * wk.UNIT_M[unit])
        race[f"pace_{k}_derived"] = _mmss(defaults[k][0] * wk.UNIT_M[unit])
        race[f"pace_{k}_source"] = defaults[k][1]
    return {
        "easy_pace": _mmss(s.easy_pace * wk.UNIT_M[unit]),
        "recovery_pace": "" if s.recovery_pace is None else _mmss(s.recovery_pace * wk.UNIT_M[unit]),
        "recovery_pace_derived": _mmss(s.easy_pace * wk.UNIT_M[unit]),
        "threshold_pace": _mmss(s.threshold_pace * wk.UNIT_M[unit]),
        **race,
        "pace_unit": unit,
        "ftp_w": s.ftp,
        "cadence_rpm": s.cadence,
        "easy_ride_str": f"Easy riding is {100 * wk.EASY_FTP:.0f} % of FTP, {wk.EASY_FTP * s.ftp:.0f} W",
        "today": dt.date.today().isoformat(),
    }


@router.get("/api/p/{pid}/predict/settings")
def get_settings(pid: str, request: Request):
    """The settings, with the race paces' defaults computed afresh (workouts read before the next call use these)."""
    root = request.app.state.root
    s = store.get_settings(root, pid)
    return settings_out(s, units_of(request, pid), store.race_defaults(root, pid, s.threshold_pace, refresh=True))


@router.put("/api/p/{pid}/predict/settings")
def put_settings(pid: str, body: SettingsIn, request: Request):
    units = units_of(request, pid)
    unit = pace_unit(units)
    changes = {k: v for k, v in (("ftp", body.ftp_w), ("cadence", body.cadence_rpm)) if v is not None}
    if body.easy_pace is not None:
        changes["easy_pace"] = _pace(body.easy_pace, unit, "Easy pace")
    if body.recovery_pace is not None:
        text = body.recovery_pace
        changes["recovery_pace"] = _pace(text, unit, "Recovery pace") if text.strip() else None
    if body.threshold_pace is not None:
        changes["threshold_pace"] = _pace(body.threshold_pace, unit, "Threshold pace")
    for k in wk.RACE_M:
        text = getattr(body, f"pace_{k}")
        if text is not None:
            changes[f"pace_{k}"] = _pace(text, unit, f"{k} pace") if text.strip() else None
    root = request.app.state.root
    s = store.set_settings(root, pid, **changes)
    return settings_out(s, units, store.race_defaults(root, pid, s.threshold_pace))


# ---------------------------------------------------------------- fits


def _fits():
    from mikes_app.store import fits

    return fits


def fit_label(meta: dict) -> str:
    when = str(meta.get("created") or "")[:16].replace("T", " ")
    parts = [meta.get("name") or when, f"{meta['n_sessions']} sessions" if meta.get("n_sessions") else None]
    return " · ".join(p for p in parts if p)


def fit_detail(meta: dict, joint: bool) -> str:
    """What tells fits apart in a list: ``45 runs (24 road, 21 trail) · held-out 3.9 bpm · made 2026-12-07 10:12``."""
    n, sport = meta.get("n_sessions"), meta.get("sport", "run")
    parts = []
    if n:
        what = f"{n} {'run' if sport == 'run' else 'ride'}{'s' * (n != 1)}"
        surf = list((meta.get("surfaces") or {}).values())
        if joint and surf:
            what += f" ({surf.count('road')} road, {surf.count('trail')} trail)"
        parts.append(what)
    if meta.get("heldout_rms") is not None:
        parts.append(f"held-out {meta['heldout_rms']:.1f} bpm")
    if meta.get("created"):
        parts.append("made " + str(meta["created"])[:16].replace("T", " "))
    return " · ".join(parts)


def no_fit(sport: str) -> str:
    return f"There is no {sport} fit yet. Fit the model on Data and Modeling first."


class NoTrend(ValueError):
    """A joint fit with fewer than three runs on the surface whose baseline trend a forecast needs."""

    def __init__(self, surface, n, total):
        self.surface, self.n, self.total = surface, n, total
        super().__init__(f"A baseline forecast on {surface} needs at least three {surface} runs in the fit, which has "
                         f"{n or 'none'} among its {total} sessions. Enter the baseline by hand, or fit with "
                         f"{surface} runs.")  # fmt: skip


class FitCtx:
    """A stored fit with its model, meta.json and the trend of its baselines: under a joint road + trail fit, of
    the baselines of the runs on ``surface``, which a planned session is then marked with (``mark``)."""

    def __init__(self, root, pid, sport, fid=None, surface="road"):
        fs = _fits()
        self.fid = fid or fs.get_current(root, pid, sport)
        if self.fid is None:
            raise ValueError(no_fit(sport))
        d = fs.fit_dir(root, pid, self.fid)
        self.meta = read_json(d / "meta.json")
        if self.meta.get("sport", sport) != sport:
            raise ValueError(f"fit {self.fid} is a {self.meta['sport']} fit, not a {sport} fit")
        self.fit = fs.load_fit(root, pid, self.fid)
        self.model = fs.model_for(self.fit)
        self.joint, self.surface = fs.is_joint(self.model), surface
        if self.fit.ensemble is None or not len(self.fit.ensemble.draws):
            raise ValueError("This fit has no parameter draws (bootstrap or jackknife), so it gives no intervals.")
        self.heldout_rms = self.meta.get("heldout_rms")
        # baselines.json covers every session in a rolling fit's span, under the fit's parameters
        try:
            dates, h = fs.baselines_on(d, self.meta, surface if self.joint else None)
        except (LookupError, ValueError):
            keep = [i for i, x in enumerate(self.fit.dates) if x is not None]
            dates, h = [self.fit.dates[i] for i in keep], [float(np.mean(self.fit.h[i])) for i in keep]
        self.last = max(dates).date() if dates else None
        self.n_trend = len(h)
        self.trend = fit_trend(dates, h) if len(h) >= 3 else None

    def mark(self, session):
        """The planned session on this fit's surface, when the fit is joint."""
        return _fits().mark_surface(session, self.surface) if self.joint else session

    def graded_m(self, session) -> float | None:
        """A planned run's grade-adjusted distance (m) under the fit's grade factor at its fitted parameters, on
        its surface; None for a model without one."""
        if not hasattr(self.model, "grade_factor"):
            return None
        f = _fits().grade_factor(self.model, self.fit.theta, session.channels["g"], self.surface)
        return pr.graded_distance(session, f)

    def info(self) -> dict:
        ens = self.fit.ensemble
        rms = self.heldout_rms
        return {
            "id": self.fid,
            "label": fit_label(self.meta),
            "n_draws": len(ens.draws),
            "method": ens.method,
            "heldout_rms": rms,
            "heldout_str": f"{rms:.1f} bpm" if rms is not None else "not cross-validated",
        }

    def forecast(self, when: dt.date) -> dict:
        if self.trend is None:
            if not self.joint:
                raise ValueError(
                    "A baseline forecast needs at least three fitted sessions; enter the baseline by hand."
                )
            raise NoTrend(self.surface, self.n_trend, self.meta.get("n_sessions"))
        mean, var = self.trend.forecast(pr.as_datetime(when))
        days = (when - self.last).days
        ago = f"{abs(days)} day{'s' * (abs(days) != 1)} {'after' if days >= 0 else 'before'}"
        of = f"{self.surface} " if self.joint else ""
        return {
            "mean": mean,
            "sd": float(np.sqrt(var)),
            "str": f"{mean:.0f} ± {np.sqrt(var):.0f} bpm",
            "detail": f"{of}trend forecast for {when.isoformat()}, {ago} the last fitted {of}session "
            f"({self.last.isoformat()})",
        }


@router.get("/api/p/{pid}/predict/fits")
def list_fits(pid: str, request: Request, sport: Literal["run", "ride"] = "run"):
    root = request.app.state.root
    try:
        fs = _fits()
    except ImportError:
        return {"fits": [], "current": None, "message": "Stored fits are not available in this version."}
    rows = fs.list_fits(root, pid, sport)
    cur = fs.get_current(root, pid, sport)
    return {
        "fits": [
            {
                "id": m["id"],
                "name": m.get("name") or fit_label(m),
                "label": fit_label(m),
                "current": m["id"] == cur,
                "joint": (joint := fs.is_joint((m.get("model") or {}).get("name"))),
                "detail": fit_detail(m, joint),
            }
            for m in rows
        ],
        "current": cur,
        "message": None if rows else no_fit(sport),
    }


@router.get("/api/p/{pid}/predict/baseline")
def baseline(pid: str, request: Request, sport: Literal["run", "ride"] = "run", fit: str | None = None,
             date: dt.date | None = None, surface: Literal["road", "trail"] = "road"):  # fmt: skip
    """The trend forecast of the baseline on a date under a fit (a joint fit's on ``surface``), for showing before
    predicting."""
    when = date or dt.date.today()
    return FitCtx(request.app.state.root, pid, sport, fit or None, surface).forecast(when)


# ---------------------------------------------------------------- prediction


def _hr(iv: dict) -> str:
    mid = f"{iv['mid']:.0f}"
    if TABLE_LEVEL not in iv:
        return mid
    lo, hi = (f"{x:.0f}" for x in iv[TABLE_LEVEL])
    return mid if lo == hi == mid else f"{mid} ({lo}–{hi})"


def _num(iv: dict) -> dict:
    lo, hi = iv.get(TABLE_LEVEL, (None, None))
    return {"mid": float(iv["mid"]), "lo": None if lo is None else float(lo), "hi": None if hi is None else float(hi)}


def forecast_hr(fc: FitCtx, session, when: dt.date, baseline: BaselineIn, extra=None) -> tuple[dict, pr.Prediction]:
    """(the baseline as shown, the prediction) of a planned session under every draw of the fit; ``extra`` as
    ``pr.predict_hr``'s."""
    if baseline.mode == "manual":
        if baseline.bpm is None:
            raise ValueError("Enter the baseline in bpm, or use the trend forecast.")
        base = {"mean": baseline.bpm, "sd": 0.0, "str": f"{baseline.bpm:.0f} bpm",
                "detail": "entered by hand; the same for every parameter draw"}  # fmt: skip
        return base, pr.predict_hr(fc.model, fc.fit, session, when, baseline=baseline.bpm, extra=extra)
    return fc.forecast(when), pr.predict_hr(fc.model, fc.fit, session, when, trend=fc.trend, extra=extra)


def hr_chart(pred: pr.Prediction) -> tuple[np.ndarray, dict]:
    """(sample indices, {"mid": median, level: (lo, hi)}) of the chart: the prediction subsampled for drawing."""
    idx = subsample(len(pred.t))
    return idx, pr.interval(pred.draws[:, idx], pred.levels)


def bands_note(pred: pr.Prediction, info: dict) -> str:
    K, lv = len(pred.draws), pred.levels
    if not lv:
        return f"The fit has {K} parameter draws, too few for intervals; medians only."
    return (f"Bands: {' and '.join(f'{k} %' for k in lv)} over {K} {info['method']} draws of the fit's parameters, "
            "each with its own baseline.")  # fmt: skip


def saved_plan(root, pid, rid):
    """(Ctx, saved): the route planned with the settings last saved for it, or the defaults when there are none."""
    saved = SAVED in route_store.list_plans(root, pid, rid)
    s = PlanSettingsIn(**route_store.load_plan(root, pid, rid, SAVED)) if saved else PlanSettingsIn()
    return Ctx(root, pid, rid, s), saved


def _route_plan(c, saved, units):
    session, bounds = pr.plan_from_route(c.plan)
    p = c.plan
    rows = []
    for j, sp in enumerate([sp for sp in p.splits if sp.kind != "passing"]):
        label = sp.name if sp.kind == "waypoint" else f"to {fmt.distance(sp.distance_m, units)}"
        rows.append({
            "n": j + 1, "label": label, "rep": None, "start_min": float(session.t[bounds[j]] / 60.0),
            "duration_s": sp.duration_s, "duration_str": fmt.duration(sp.duration_s),
            "distance_str": fmt.distance(sp.distance_m, units),
            "target_str": fmt.pace(sp.pace_s_per_m, units) if sp.pace_s_per_m else fmt.MISSING,
        })  # fmt: skip
    how = "the plan settings last saved for this route" if saved else "default plan settings (none saved for it)"
    avg = "moving average, with aid-station stops" if p.moving_s < p.time_s else "average"
    note = f"Pacing: {fmt.duration(p.time_s)} at {fmt.pace(p.avg_pace_s_per_m, units)} {avg}, from {how}."
    tot = {"duration_s": p.time_s, "duration_str": fmt.duration(p.time_s), "distance_m": p.distance_m,
           "distance_str": fmt.distance(p.distance_m, units)}  # fmt: skip
    return session, bounds, rows, tot, c.route["name"], note


@router.post("/api/p/{pid}/predict")
def predict(pid: str, body: PredictIn, request: Request):
    root = request.app.state.root
    units = units_of(request, pid)
    src = body.source
    notes = []
    if src.kind == "workout":
        sport = src.sport
        w, errors = wk.parse_workout(src.text or "", sport)
        if errors:
            raise ValueError("The workout has errors:\n" + "\n".join(f"line {n}: {m}" for n, m in errors))
        settings = store.resolved_settings(root, pid)
        session, flat = pr.plan_from_workout(w, settings)
        bounds, rows, tot, title = flat.bounds, step_rows(flat, sport, units), totals(flat, sport, units), "Workout"
        warnings = []  # a ride breaks no records
        if sport == "run":
            warnings = records(root, pid, w, flat, src.text or "", units, body.fit, body.records_in)[0]
        with_records(rows, warnings)
    else:
        if not src.rid:
            raise ValueError("Choose a route.")
        sport = "run"
        session, bounds, rows, tot, title, note = _route_plan(*saved_plan(root, pid, src.rid), units)
        notes.append(note)
        warnings = []

    fc = FitCtx(root, pid, sport, body.fit or None, src.surface if src.kind == "route" else "road")
    graded = fc.graded_m(session) if sport == "run" else None
    if graded is not None:
        tot.update(
            graded_m=graded,
            graded_str=fmt.distance(graded, units),
            gap_str=fmt.pace(tot["duration_s"] / graded if graded > 0 else None, units),
        )  # average GAP
    if fc.joint:
        on = fc.surface
        notes.append(f"Run on {on}: the fit's {on} grade curve, and the trend of its {on} runs' baselines.")
    base, pred = forecast_hr(fc, fc.mark(session), body.date or dt.date.today(), body.baseline)

    lv = pred.levels
    idx, band = hr_chart(pred)
    rms = fc.heldout_rms
    outer = None
    if body.outer and rms and lv:
        outer = {str(k): list(v) for k, v in pr.outer_band(pred.draws[:, idx], rms, lv).items()}

    for row, st in zip(rows, pr.step_stats(pred, bounds)):
        row.update(mean_str=_hr(st["mean"]) if st else fmt.MISSING, peak_str=_hr(st["peak"]) if st else fmt.MISSING,
                   mean=_num(st["mean"]) if st else None, peak=_num(st["peak"]) if st else None)  # fmt: skip
    (whole,) = pr.step_stats(pred, np.array([0, len(pred.t)]))
    threshold = None
    if body.threshold_bpm is not None:
        iv = pr.time_above(pred, body.threshold_bpm)
        lo, hi = iv.get(TABLE_LEVEL, (np.nan, np.nan))
        same = fmt.duration(lo) == fmt.duration(hi) == fmt.duration(iv["mid"])
        text = fmt.duration(iv["mid"]) if same else fmt.duration_interval(iv["mid"], lo, hi)
        threshold = {"bpm": body.threshold_bpm, "seconds": _num(iv), "str": text}

    info = fc.info()
    notes.insert(0, bands_note(pred, info) + (f" Intervals in the table: {TABLE_LEVEL} %." if lv else ""))
    if outer:
        notes.append(f"Outer band: adds the fit's held-out scatter (sd {rms:.1f} bpm); it is where a single reading "
                     "is expected to fall.")  # fmt: skip
    elif body.outer:
        notes.append("No outer band: the fit was not cross-validated.")
    notes.append(EXCLUDED)

    return NumpyJSONResponse({
        "source": src.kind,
        "sport": sport,
        "title": title,
        "fit": info,
        "baseline": {"mode": body.baseline.mode, **base},
        "levels": lv,
        "chart": {"t": pred.t[idx] / 60.0, "median": band["mid"], "bands": {str(k): list(band[k]) for k in lv},
                  "outer": outer, "x_format": fmt.hint("clock", scale=60.0), "y_format": fmt.hint("num", "bpm", 0)},
        "intensity": intensity(session.t, session.channels, sport, units),
        "steps": rows,
        "warnings": warnings,
        "whole": {"mean_str": _hr(whole["mean"]), "peak_str": _hr(whole["peak"])},
        "threshold": threshold,
        "totals": tot,
        "excluded": EXCLUDED,
        "notes": notes,
    })  # fmt: skip


@router.post("/api/p/{pid}/routes/{rid}/plan/hr")
def plan_hr(pid: str, rid: str, body: PlanSettingsIn, request: Request):
    """The Predict tab's forecast with its defaults (today, trend baseline) under the plan's model (``fit``, by
    default the current run fit) along the plan these settings give, against distance. A fit that cannot predict
    comes back as ok false with the reason.

    Under a joint fit, a plan on one surface is Predict's on that surface. A route with road flags (a search's, or
    map labels) is each surface where they put it, on one baseline: the road runs' trend, with the trail offset
    added on trail as Average TAP has it: a fit's own delta_t, which its model adds, else the time-matched offset
    (``core.offset``, under each draw a bootstrap replicate)."""
    root = request.app.state.root
    c = Ctx(root, pid, rid, body)
    if c.fit_id is None:
        return {"ok": False, "message": no_fit("run")}
    mixed = c.tap is not None and c.tap.surface == "segments"
    try:
        if mixed:
            fc = FitCtx(root, pid, "run", c.fit_id, surface="road")
            session, _ = pr.plan_from_route(c.plan, trail=c.tap.trail_mask(c.plan.profile))
            K, on = len(fc.fit.ensemble.draws), session.channels["trail"]
            offs = c.tap.draws[:, 0] if c.tap.n_draws == K else np.full(K, c.tap.offset)
            extra = None if c.tap.fitted else np.outer(offs, on)  # the model adds its delta_t on trail itself
            base, pred = forecast_hr(fc, session, dt.date.today(), BaselineIn(), extra=extra)
        else:
            session, _ = pr.plan_from_route(c.plan)
            fc = FitCtx(root, pid, "run", c.fit_id, surface=plan_surface(c, root, pid))
            base, pred = forecast_hr(fc, fc.mark(session), dt.date.today(), BaselineIn())
    except NoTrend as e:
        return {"ok": False, "message": f"The plan's run fit cannot forecast heart rate for this plan: a baseline "
                                        f"trend on {e.surface} needs at least three {e.surface} runs in the fit, which "
                                        f"has {e.n or 'none'} among its {e.total} sessions. Fit again with {e.surface} "
                                        f"runs, or choose a fit that has them as the plan's Model."}  # fmt: skip
    except ValueError as e:
        why = str(e).rstrip(".")
        return {"ok": False, "message": f"The plan's run fit cannot forecast heart rate for this plan. "
                                        f"{why[:1].upper() + why[1:]}. "
                                        "Fit the model again on Data and Modeling."}  # fmt: skip
    idx, band = hr_chart(pred)
    info = fc.info()
    notes = [
        f"Baseline {base['str']}, the Predict tab's default: the {base['detail']}.",
        f"Fit: {info['label']}, {'chosen for this plan' if c.fit_pinned else 'the current run fit'}.",
        bands_note(pred, info),
        EXCLUDED,
    ]
    if mixed:
        pct = 100 * c.plan.trail_m / c.plan.distance_m
        found = {"search": "the search found it", "setting": "Road and trail is set"}
        found = found.get(c.road_from, "OpenStreetMap shows it")
        off = "the fit's trail offset Δ" if c.tap.fitted else "the trail offset"
        how = "" if c.tap.fitted else ", time-matched"
        notes.insert(2, f"Run on trail on {pct:.0f} % of the route, road elsewhere, as {found}: each surface's grade "
                        f"curve, and the road runs' baseline trend with {off} ({c.tap.offset:+.1f} bpm{how}) added on "
                        "trail.")  # fmt: skip
    elif fc.joint:
        on = fc.surface
        notes.insert(2, f"Run on {on}, as the plan's grade adjustment is: the fit's {on} grade curve, and the trend "
                        f"of its {on} runs' baselines.")  # fmt: skip
    return NumpyJSONResponse({
        "ok": True,
        "label": "Heart rate (bpm)",
        "t": pred.t[idx] / 60.0,
        "x": c.x(np.interp(pred.t[idx], *c.plan.clock())),
        "median": band["mid"],
        "levels": pred.levels,
        "bands": {str(k): list(band[k]) for k in pred.levels},
        "x_format": fmt.hint("num", c.unit, 2),
        "y_format": fmt.hint("num", "bpm", 0),
        "notes": notes,
    })  # fmt: skip
