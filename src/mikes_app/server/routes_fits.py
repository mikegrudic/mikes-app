"""Stored fits: list, summary, the series behind each result view, per-session inspection, publishing the
grade curve, which fit is current, refitting one and adding sessions to one; and the models a fit can use."""

import dataclasses
from datetime import datetime

import numpy as np
from fastapi import APIRouter, Request
from hrmodel.fit import Fit
from hrmodel.sessions import GAP_S
from pydantic import BaseModel

from mikes_app.core import intervals as I
from mikes_app.core import offset as O
from mikes_app.core import surface as S
from mikes_app.core.curves import TABLE_GRADES, GradeCurve
from mikes_app.core.trend import fit_trend
from mikes_app.server import fmt
from mikes_app.server.equations import STEEP_LABEL, display_order, equations, param_colors
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.server.pace import pace_axis, pace_from_speed
from mikes_app.server.routes_activities import (
    activity_out,
    bad_out,
    bad_str,
    date_str,
    forecast_out,
    hr_source_tip,
    hr_str,
    place_tip,
    speed_disp,
)
from mikes_app.server.routes_meta import SPEED_STR
from mikes_app.server.routes_workouts import pace_unit
from mikes_app.store import activities as A
from mikes_app.store import curves as curve_store
from mikes_app.store import fits as F
from mikes_app.store import session_stats as SS
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import get_profile, get_settings

router = APIRouter()

APPROX = "Bands are approximate: with a few dozen sessions their width is itself uncertain by 15–20 %."
DELTA_STR = "delta method, centred on the estimate"  # how a jackknife's derived intervals are made
LABELS = {
    "HR_10": ("Steady HR at 10:00 /mi GAP", "bpm"),
    "HR_8": ("Steady HR at 8:00 /mi GAP", "bpm"),
    "rise": ("Rise between the two", "bpm"),
    "fast": ("Fraction of the rise on the fast timescale", ""),
    "f_up5": ("f(+5 %)", ""),
    "f_dn5": ("f(−5 %)", ""),
    "f_up10": ("f(+10 %)", ""),
    "f_dn10": ("f(−10 %)", ""),
    "trail_offset": ("Trail offset: trail baselines − the road trend at their dates", "bpm"),
    "HR_150": ("Steady HR at 150 W", "bpm"),
    "HR_200": ("Steady HR at 200 W", "bpm"),
    "HR_250": ("Steady HR at 250 W", "bpm"),
}
PARAM_LABELS = {
    "k": "HR per unit effort",
    "tau": "Fast time constant (s)",
    "tau_dn": "Fast time constant, falling (s)",
    "d": "Slow-stage gain",
    "p_d": "Slow-stage threshold",
    "tau_w": "Slow time constant (s)",
    "a": "Grade, linear term",
    "b": "Grade, uphill curvature",
    "c": "Grade, downhill curvature",
    "a_t": "Trail grade, linear term",
    "b_t": "Trail grade, uphill curvature",
    "c_t": "Trail grade, downhill curvature",
    "c_cad": "Cadence cost (W per rpm)",
    "c_cad2": "Cadence cost, quadratic",
    "beta_tau": "HR dependence of τ (per 10 bpm)",
    "delta_t": "Trail offset Δ on trail stretches (bpm)",
}
BY_DATE_LABEL = "Trail offset: typical trail baseline − typical road baseline"  # the fallback, and old rolling fits
# Under trail_delta, the time-matched offset is what trail runs' baselines add beyond delta_t: a remainder by the day
REMAINDER_LABEL = "↳ beyond Δ, by the day: trail runs' baselines − the road trend at their dates"
DELTA_NOTE = (
    "Δ is the trail offset on trail stretches, fitted from the runs that switch between road and trail on "
    "the map. The line under it is what trail runs' baselines add beyond Δ, a day-level remainder. "
)
Z = {68: 1.0, 95: 1.959964}
ROAD_KEYS = ("HR_10", "HR_8", "rise", "fast", "f_up5", "f_dn5", "f_up10", "f_dn10")


def param_labels(options: dict) -> dict:
    """PARAM_LABELS for a fit with these model options: with tau_hr, tau is its value at 145 bpm."""
    return {**PARAM_LABELS, "tau": "Fast time constant at 145 bpm (s)"} if options.get("tau_hr") else PARAM_LABELS


def remainder_row(params: list[dict], derived: list[dict]) -> None:
    """Under trail_delta, the time-matched trail offset moves from the derived quantities to a line under delta_t
    among the parameters: what trail runs' baselines add beyond it."""
    j = next((i for i, p in enumerate(params) if p["name"] == "delta_t"), None)
    k = next((i for i, d in enumerate(derived) if d["key"] == "trail_offset"), None)
    if j is None or k is None:
        return
    d = derived.pop(k)
    value = d["value_str"].removesuffix(" bpm")  # the unit is in the label, as for the parameters
    params.insert(j + 1, {"name": "", "label": REMAINDER_LABEL + " (bpm)", "value": None, "value_str": value,
                          "sd_str": d["sd_str"], "interval_str": d["interval_str"], "free": True, "color": None,
                          "secondary": True})  # fmt: skip


def derived_labels(values: dict) -> dict:
    """LABELS, with ", road" on the road quantities when trail ones are reported beside them (a joint fit)."""
    if not any(k.endswith("_trail") for k in values):
        return LABELS
    return {**LABELS, **{f"{k}{t}": (LABELS[k][0] + g, LABELS[k][1]) for k in ROAD_KEYS
                         for t, g in (("", ", road"), ("_trail", ", trail"))}}  # fmt: skip


def label_unit(name: str, labels: dict, builtin: dict) -> tuple[str, str]:
    """(label, unit) of a parameter or derived quantity: the model's own ``labels``, else the app's, else the bare
    name."""
    v = labels.get(name) or builtin.get(name) or (name, "")
    return (v, "") if isinstance(v, str) else (str(v[0]), str(v[1] or ""))


def model_labels(model) -> dict:
    """A model's optional ``labels`` attribute: {name: (label, unit)} for quantities the app has no label for."""
    return dict(getattr(model, "labels", None) or {})


class CurrentPut(BaseModel):
    sport: str
    fid: str


class Grow(BaseModel):
    ids: list[str]


class Publish(BaseModel):
    name: str
    surface: str | None = None
    make_current: bool = False
    curve: str = "road"  # which of a joint fit's curves


def _root(request):
    return request.app.state.root


def _units(request, pid):
    return get_profile(_root(request), pid)["units"]


def num(v, spec=".4g", unit="") -> str:
    if v is None or not np.isfinite(v):
        return fmt.MISSING
    return f"{v:{spec}}" + (f" {unit}" if unit else "")


def bpm(v, spec=".1f") -> str:
    return num(v, spec, "bpm")


def window_str(w: dict, kind_of_fit: str = "fit") -> str:
    days = f"{w['days']:g}"
    kind = {"single": "every session", "boxcar": f"{days}-day boxcar", "exp": f"exponential, τ = {days} d"}
    if kind_of_fit == "rolling":
        return f"{kind[w['kind']]}, windows ending {w.get('from') or '?'} through {w['until']}"
    return f"{kind[w['kind']]} through {w['until']}" + (f", sessions from {w['from']}" if w.get("from") else "")


def grade_window_out(m: dict, setting: float) -> dict:
    """The grade window a run fit was made with, and whether the profile's setting has moved since."""
    g = F.grade_window(m.get("params") or {})
    if g is None:
        return {"grade_half_m": None, "grade_str": "", "grade_differs": False, "grade_note": None}
    differs = abs(g - setting) > 1e-9
    note = f"made with a ±{g:g} m grade window; the setting is now ±{setting:g} m" if differs else None
    return {"grade_half_m": g, "grade_str": f"±{g:g} m", "grade_differs": differs, "grade_note": note}


def speed_out(m: dict, setting: str) -> dict:
    """The speed source a run fit was made with, and whether the profile's setting has moved since."""
    v = F.run_speed(m.get("params") or {})
    if v is None:
        return {"speed": None, "speed_str": "", "speed_differs": False, "speed_note": None}
    differs = v != setting
    note = f"made with {SPEED_STR[v]}; the setting is now {SPEED_STR[setting]}" if differs else None
    return {"speed": v, "speed_str": SPEED_STR[v], "speed_differs": differs, "speed_note": note}


def made_with_out(m: dict, settings: dict) -> dict:
    """The grade window and speed source of a fit, with one mark and one note for whichever the profile's
    settings no longer match."""
    gw, sp = grade_window_out(m, settings["grade_half_m"]), speed_out(m, settings["speed"])
    what = ([f"grade window {gw['grade_str']}"] if gw["grade_differs"] else []) + (
        [sp["speed_str"]] if sp["speed_differs"] else []
    )
    mark = f"{' and '.join(what)}, {'settings differ' if len(what) > 1 else 'setting differs'}" if what else None
    notes = [n for n in (gw["grade_note"], sp["speed_note"]) if n]
    return {**gw, **sp, "settings_differ": bool(what), "settings_mark": mark, "settings_note": "; ".join(notes) or None}


STRAP_ONLY_STR = "chest strap only"


def strap_out(m: dict) -> dict:
    """Whether a fit kept only runs with chest-strap heart rate, and what that left out."""
    if not (m.get("params") or {}).get("strap_only"):
        return {"strap_only": False, "strap_str": "", "strap_note": None}
    n = len(m.get("strap_left_out") or [])
    note = (f"Only runs with the chest strap on at least {100 * A.STRAP_MIN:.0f} % of heart-rate records; "
            f"{n} {'run' if n == 1 else 'runs'} in the window left out (wrist, mixed or unknown source).")  # fmt: skip
    return {"strap_only": True, "strap_str": STRAP_ONLY_STR, "strap_note": note}


def fit_row(m: dict, current: dict, settings: dict) -> dict:
    return {
        **made_with_out(m, settings),
        **strap_out(m),
        "id": m["id"],
        "name": m["name"],
        "sport": m["sport"],
        "kind": m.get("kind", "fit"),
        "created": m["created"],
        "created_str": date_str(m["created"]),
        "n_sessions": m["n_sessions"],
        "heldout_rms": m["heldout_rms"],
        "heldout_str": bpm(m["heldout_rms"], ".2f"),
        "window_str": window_str(m["window"], m.get("kind", "fit")),
        "estimator": m.get("estimator"),
        "current": current.get(m["sport"]) == m["id"],
        "no_grow": F.no_grow(m),  # why sessions cannot be added to it; None when they can
        "no_refit": F.no_remake(m),  # why it cannot be refitted in its place; None when it can
    }


def _current(root, pid):
    return {s: F.get_current(root, pid, s) for s in F.SPORTS}


@router.get("/api/models")
def models(request: Request):
    return {"models": F.list_models(_root(request))}


@router.get("/api/p/{pid}/fit-defaults")
def fit_defaults(pid: str, request: Request):
    """The Fit form's defaults that depend on the library: strap_only, with the note saying why."""
    d = F.strap_default(_root(request), pid)
    return {"strap_only": d["on"], "strap_note": d["note"]}


@router.get("/api/p/{pid}/fits")
def list_fits(pid: str, request: Request, sport: str | None = None):
    root = _root(request)
    cur = _current(root, pid)
    st = get_settings(root, pid)
    return {"fits": [fit_row(m, cur, st) for m in F.list_fits(root, pid, sport)], "current": cur}


@router.put("/api/p/{pid}/fits/current")
def set_current(pid: str, body: CurrentPut, request: Request):
    F.set_current(_root(request), pid, body.sport, body.fid)
    return _current(_root(request), pid)


@router.patch("/api/p/{pid}/fits/{fid}")
def rename_fit(pid: str, fid: str, body: dict, request: Request):
    """{"name": text}: rename the fit; an empty name gives it its automatic name back. The fit's row, as listed."""
    if set(body) != {"name"}:
        raise ValueError('send {"name": "..."}; an empty name restores the automatic one')
    root = _root(request)
    m = F.rename_fit(root, pid, fid, body["name"])
    return fit_row(m, _current(root, pid), get_settings(root, pid))


IN_PLACE = "It keeps its name and takes the place of the stored fit, which cannot be brought back."


def window_note(root, pid: str, p: dict, new=()) -> list[str]:
    """For a request of ticked sessions, how many of them its window gives no weight (it holds for ticked sessions
    too), ``new`` being those just added: one sentence, or nothing."""
    at = F.window_end(p["window"]["until"])
    since = F.window_span(p["window"], at)
    if not p.get("ids") or (since is None and not p["window"]["until"]):
        return []
    lo = -np.inf if since is None else since.timestamp()
    starts = {r["id"]: r["start"] for r in A.list_activities(root, pid)}
    when = {i: datetime.fromisoformat(starts[i]).timestamp() for i in p["ids"] if starts.get(i)}
    out = [i for i, x in when.items() if not lo <= x < at.timestamp()]
    if not out:
        return []
    k = sum(i in new for i in out)
    window = window_str({**p["window"], "until": p["window"]["until"] or "today"})
    return [
        f"Its window is {window}: {len(out)} of the {len(p['ids'])} ticked sessions fall outside it and get no "
        + f"weight{f', {k} of them new' if k else ''}."
    ]


def grow_question(root, pid: str, meta: dict, p: dict, new: list) -> str:
    """What adding sessions ``new`` to a fit with request ``p`` does, as the question to confirm it with."""
    n = len(new)
    out = [
        f"Add {n} {'session' if n == 1 else 'sessions'} to “{meta['name']}”?",
        f"The fit is made again with {'it' if n == 1 else 'them'}, with its own settings and checks and starting "
        + f"from its parameters. {IN_PLACE}",
    ]
    return "\n\n".join(out + window_note(root, pid, p, new))


def refit_question(root, pid: str, meta: dict, p: dict) -> str:
    """What making a fit again in its place with request ``p`` does, as the question to confirm it with."""
    n = len(p["ids"] or [])
    sessions = f"its {n} ticked sessions" if n else "the sessions the selection rules choose now"
    out = [
        f"Refit “{meta['name']}”?",
        f"The fit is made again from {sessions}, with its own settings and checks and starting from its parameters. "
        + f"Flagged stretches and map labels are taken as they are now. {IN_PLACE}",
    ]
    return "\n\n".join(out + window_note(root, pid, p))


@router.post("/api/p/{pid}/fits/{fid}/grow")
def grow(pid: str, fid: str, body: Grow, request: Request):
    """The fit request that adds activities to a fit made from ticked sessions and stores the result in its place
    (``F.grow_request``), the ids it adds, and the question to confirm it with. Nothing is started: the request
    goes to the fit job."""
    root = _root(request)
    meta = F.read_meta(root, pid, fid)
    p = F.grow_request(root, pid, meta, body.ids)
    new = p["ids"][len(meta["params"]["ids"]) :]
    return {"params": p, "added": new, "question": grow_question(root, pid, meta, p, new)}


@router.post("/api/p/{pid}/fits/{fid}/refit")
def refit(pid: str, fid: str, request: Request):
    """The fit request that makes a fit again in its place (``F.remake_request``) and the question to confirm it
    with. Nothing is started: the request goes to the fit job."""
    root = _root(request)
    meta = F.read_meta(root, pid, fid)
    p = F.remake_request(meta)
    return {"params": p, "question": refit_question(root, pid, meta, p)}


@router.delete("/api/p/{pid}/fits")
def delete_all_fits(pid: str, request: Request):
    """Every fit of the profile (Profile > Delete all fits…). {"deleted": n}."""
    return {"deleted": F.delete_all_fits(_root(request), pid)}


@router.delete("/api/p/{pid}/fits/{fid}")
def delete_fit(pid: str, fid: str, request: Request):
    F.delete_fit(_root(request), pid, fid)
    return {"ok": True}


def _levels(ens) -> list[int]:
    out = []
    for level in (68, 95):
        try:
            ens.band(np.zeros((len(ens.draws), 1)), level / 100)
            out.append(level)
        except ValueError:
            pass
    return out


def _band(ens, samples, level):
    """(lo, hi) or (None, None) when the ensemble cannot support the level."""
    try:
        return ens.band(samples, level / 100)
    except ValueError:
        return None, None


def _load(request, pid, fid):
    root = _root(request)
    d = F.fit_dir(root, pid, fid)
    return d, Fit.load(d), read_json(d / "meta.json")


def response_curve(model, fit: Fit, units: str):
    """Steady-state HR against effort (flat-ground pace for runs, power for rides) at the typical baseline,
    with ensemble bands (``I.intervals``); built-in dynamics only. Runs are computed in speed, fastest first, so
    pace ascends. A joint fit's is on road, at the road runs' typical baseline (trail's sits the trail offset
    higher)."""
    if fit.model_name not in F.BUILTIN_NAMES:
        return None
    ens = fit.ensemble
    run = fit.model_name != "ride_power"
    P = np.linspace(5.0, 1.5, 71) if run else np.linspace(0.5, 3.5, 61)

    def ss(th, h):
        k, _, d, p_d, tau_w = th[:5]
        return h + k * P + d * tau_w * np.maximum(0.0, P - p_d)

    h_typ, title = fit.h_typ, "Steady-state heart rate at the typical baseline"
    if ens is not None and I.by_surface(model, ens):
        ok = np.isfinite(ens.h_typ_by["road"])
        h_typ, title = ens.h_typ_by_hat["road"], "Steady-state heart rate on road, at the road runs' typical baseline"
        ens = dataclasses.replace(ens, draws=ens.draws[ok], h_typ=ens.h_typ_by["road"][ok], h_typ_hat=h_typ)
    out = {"mid": ss(fit.theta, h_typ), "title": title}
    if run:
        unit = pace_unit(units)
        out["x"] = pace_from_speed(P, unit, recorded=False)
        out["x_label"] = f"Flat-ground pace (GAP), min/{unit}"
        out["x_format"] = fmt.hint("pace", f"/{unit}")
        out["x_axis"] = pace_axis([out["x"]], unit)
    else:
        out["x"], out["x_label"] = P * 100, "Power, W (cadence 80 rpm)"
        out["x_format"] = fmt.hint("num", "W", 0)
    out["y_format"] = fmt.hint("num", "bpm", 1)
    if ens is not None:
        _, b = I.intervals(ens, ss)
        for level in (68, 95):
            out[f"lo{level}"], out[f"hi{level}"] = b.get(level, (None, None))
    return out


CHECK_NAMES = {"cv": "cross-validation", "compare": "the comparison", "bootstrap": "the bootstrap",
               "runs": "the sessions' own fits"}  # fmt: skip


def checks_str(meta: dict) -> str:
    """Where a rolling fit's checks ran, and which checks a Stop cut short; empty for a complete regular fit."""
    parts = []
    if meta.get("kind") == "rolling":
        parts.append(f"on the newest window, as a fit through {meta['window']['until']} with no From date would run "
                     "them")  # fmt: skip
    if meta.get("checks_not_run"):
        parts.append("Stop cut short " + ", ".join(CHECK_NAMES.get(k, k) for k in meta["checks_not_run"]))
    return "; ".join(parts)


@router.get("/api/p/{pid}/fits/{fid}")
def summary(pid: str, fid: str, request: Request):
    """Parameters ± ensemble sd with a 68 % interval, derived quantities, held-out error and the fixed-curve
    comparison, the steady-state response, and facts about the fit."""
    d, fit, meta = _load(request, pid, fid)
    units = _units(request, pid)
    model = F.model_for(fit)
    ens = fit.ensemble
    F.load_h_typ_by(d, ens)
    levels = _levels(ens) if ens is not None else []
    sd = ens.draws.std(0) if ens is not None else np.full(len(fit.names), np.nan)
    lo, hi = _band(ens, ens.draws, 68) if 68 in levels else (None, None)
    labels = model_labels(model)
    h_band = _band(ens, ens.h_typ, 68) if 68 in levels and ens.h_typ is not None else None  # of the typical baseline
    colors = param_colors(fit.names)
    plabels = param_labels(fit.model_options)
    params = []
    for j in display_order(fit.names):
        name = fit.names[j]
        free = name in fit.free
        label, unit = label_unit(name, labels, plabels)
        params.append({
            "name": name,
            "label": "" if label == name else label + (f" ({unit})" if unit else ""),
            "value": fit.theta[j],
            "value_str": num(fit.theta[j]),
            "sd_str": "held" if not free else num(sd[j], ".2g"),
            "interval_str": f"{num(lo[j])} – {num(hi[j])}" if lo is not None and free else "",
            "free": free,
            "color": colors.get(name),
        })  # fmt: skip
    derived = []
    off = O.of_fit(fit, F.fit_surfaces(meta)) if ens is not None and I.by_surface(model, ens) else None
    values = I.derived_values(model, ens, fit.derived, off) if hasattr(model, "derived") else fit.derived
    if values:
        der = I.derived_intervals(model, ens, levels, off) if ens is not None and hasattr(model, "derived") else {}
        builtin = derived_labels(values)
        if off is not None and not off.matched:
            builtin = {**builtin, "trail_offset": (BY_DATE_LABEL, "bpm")}
        for k, v in values.items():
            label, unit = label_unit(k, labels, builtin)
            spec = ".1f" if unit == "bpm" else ".3f"
            dsd, db = der.get(k, (None, {}))
            dl, dh = db.get(68, (None, None))
            derived.append({
                "key": k,
                "label": label,
                "value_str": num(v, spec, unit),
                "sd_str": num(dsd, ".2g") if k in der else fmt.MISSING,
                "interval_str": f"{num(dl, spec)} – {num(dh, spec)}" if dl is not None else "",
                "interval": [dl, dh] if dl is not None else None,
            })  # fmt: skip
    note = off.note if off is not None else None
    if fit.model_options.get("trail_delta"):
        remainder_row(params, derived)
        note = DELTA_NOTE + (note or "")
    comp = meta.get("comparison") or []
    base = comp[0]["rms"] if comp else None
    gw = made_with_out(meta, get_settings(_root(request), pid))
    comparison = [
        {
            "label": c["label"],
            "rms_str": bpm(c["rms"], ".2f"),
            "median_str": bpm(c["median_abs"], ".2f"),
            "delta_str": "" if i == 0 else f"{c['rms'] - base:+.2f} bpm",
            **{f"{g}_str": bpm(v["rms"], ".2f") for g, v in (c.get("by_surface") or {}).items()},
        }
        for i, c in enumerate(comp)
    ]
    by_surface = meta.get("heldout_by_surface") or {}
    per = ", ".join(f"{g} {v['rms']:.2f}" for g, v in by_surface.items())
    surface = meta.get("surface")
    if surface == "both":
        surface = "road + trail, " + ("a grade curve each" if F.is_joint(fit.model_name) else "one grade curve")
    info = [
        {"label": "Name", "value": meta["name"]},
        {"label": "Model", "value": f"{fit.model_name} v{fit.model_version}"
         + (", τ depends on HR" if fit.model_options.get("tau_hr") else "")
         + (f", {STEEP_LABEL.lower()}" if F.grade_form(fit) != "quad" else "")},
        {"label": "Sport", "value": "Runs" + (f" ({surface})" if surface else "")
         if meta["sport"] == "run" else "Rides"},
        {"label": "Window", "value": window_str(meta["window"], meta.get("kind", "fit"))},
        *([{"label": "Grade window", "value": gw["grade_str"] + (f" ({gw['grade_note']})" if gw["grade_note"] else "")}]
          if gw["grade_half_m"] else []),
        *([{"label": "Running speed", "value": gw["speed_str"] + (f" ({gw['speed_note']})" if gw["speed_note"] else "")}]
          if gw["speed"] else []),
        *([{"label": "Heart rate", "value": strap_out(meta)["strap_note"] or "any source"}]
          if meta["sport"] == "run" else []),
        {"label": "Sessions", "value": f"{fit.n_sessions} ({meta['first'][:10]} to {meta['last'][:10]})"
         + (", in the newest window" if meta.get("kind") == "rolling" else "")},
        {"label": "Effective sessions", "value": f"{fit.ess:.1f}"},
        {"label": "Loss", "value": "soft-L1 (robust)" if fit.options.get("robust") else "least squares"},
        {"label": "Held fixed", "value": ", ".join(f"{k} = {v:g}" for k, v in fit.options.get("fix", {}).items())
         or "nothing"},
        {"label": "Ensemble", "value": f"{meta.get('estimator')}, {meta.get('n_draws', 0)} draws"
         + (f"; derived quantities and the response by the {DELTA_STR}" if ens.method == "jackknife" else "")
         if ens is not None else "none"},
        {"label": "Held-out error", "value": bpm(meta.get("heldout_rms"), ".2f") + " RMS"
         + (f" ({per})" if per else "") if meta.get("heldout_rms") is not None else "not cross-validated"},
    ]  # fmt: skip
    if checks := checks_str(meta):
        info.append({"label": "Checks", "value": checks})
    if meta.get("skipped"):
        info.append({"label": "Skipped", "value": "; ".join(f"{s['id']}: {s['reason']}" for s in meta["skipped"])})
    return NumpyJSONResponse({
        "id": fid,
        "meta": meta,
        "params": params,
        "derived": derived,
        "derived_note": note,
        "comparison": comparison,
        "heldout_str": bpm(meta.get("heldout_rms"), ".2f"),
        "info": info,
        "levels": levels,
        "band_note": APPROX if levels else "The ensemble is too small for a band.",
        "response": response_curve(model, fit, units),
        "colors": colors,
        "equations": equations(fit, model, lo, hi, h_band, units, colors,
                               lambda n: label_unit(n, labels, plabels)),
        "has_curve": any((d / F.curve_file(g)).is_file() for g in F.SURFACES),
        "has_rolling": (d / "rolling.json").is_file(),
        "current": _current(_root(request), pid).get(meta["sport"]) == fid,
    })  # fmt: skip


def trend_out(dates, h, tau):
    if len(h) < 3:
        return None, "A trend needs at least three sessions."
    tr = fit_trend(dates, h, None if tau in (None, "auto") else float(tau))
    x = tr.t * 86400
    sd = np.sqrt(tr.smooth_var)
    out = {"x": x, "mid": tr.smooth_mean, "tau_days": tr.tau_days,
           "tau_str": f"{tr.tau_days:.1f} days" + (" (maximum likelihood)" if tau in (None, "auto") else ""),
           "scatter_str": f"{np.sqrt(tr.s2):.1f} bpm per session"}  # fmt: skip
    for level in (68, 95):
        out[f"lo{level}"], out[f"hi{level}"] = tr.smooth_mean - Z[level] * sd, tr.smooth_mean + Z[level] * sd
    m, v = tr.forecast(datetime.now().astimezone())
    out["forecast_str"] = f"{m:.1f} ± {np.sqrt(v):.1f} bpm"
    return (out, tr), None


def merge_x(xs: dict) -> tuple[np.ndarray, dict]:
    """(the values of several x arrays together, sorted; {key: each array's positions in it})."""
    allx = np.concatenate([np.asarray(v, float) for v in xs.values()])
    o = np.argsort(allx, kind="stable")
    pos = np.empty(len(o), int)
    pos[o] = np.arange(len(o))
    cuts = np.cumsum([0, *map(len, xs.values())])
    return allx[o], {k: pos[a:b] for k, a, b in zip(xs, cuts[:-1], cuts[1:])}


def placed(n: int, pos, values) -> np.ndarray:
    """values at positions pos of n, NaN (sent as null) elsewhere."""
    out = np.full(n, np.nan)
    out[pos] = values
    return out


def too_few(n: int) -> str:
    return f"{n} session{'s' * (n != 1)}, too few for a trend (it needs three)"


def surface_trends(dates, h, rows, tau) -> dict:
    """A joint fit's baselines and their trends by surface (rows: ``F.surface_rows``), on all its session times:
    each surface's baselines, null at the other's, and its own trend, straight between its sessions as drawn and
    null outside them."""
    x, pos = merge_x({g: [dates[i].timestamp() for i in k] for g, k in rows.items()})
    series = []
    for g, k in rows.items():
        s = {"surface": g, "label": g.capitalize(), "h": placed(len(x), pos[g], h[k]), "trend": None,
             "note": too_few(len(k)) if len(k) < 3 else None}  # fmt: skip
        tr, _ = trend_out([dates[i] for i in k], h[k], tau)
        if tr:
            t = tr[0]
            inside = (x >= t["x"][0]) & (x <= t["x"][-1])
            s["trend"] = {**t, "x": x, **{c: np.where(inside, np.interp(x, t["x"], t[c]), np.nan)
                                         for c in ("mid", "lo68", "hi68", "lo95", "hi95")}}  # fmt: skip
        series.append(s)
    return {"x": x, "series": series}


def surface_calibration(dates, h, rows, tau) -> tuple[dict | None, str | None]:
    """(calibration, note) of a joint fit: each session's one-step-ahead z-score from its own surface's trend, with
    the pooled statistics and each surface's; (None, why) when no surface has enough sessions for a trend."""
    trends, taus = {}, []
    for g, k in rows.items():
        tr, _ = trend_out([dates[i] for i in k], h[k], tau)
        if tr:
            trends[g] = tr[1]
        taus.append(f"{g} {tr[0]['tau_str']}" if tr else f"{g}: {too_few(len(k))}")
    if not trends:
        return None, f"A trend needs at least three sessions of a surface; {'; '.join(taus)}."
    x, pos = merge_x({g: t.t[1:] * 86400 for g, t in trends.items()})
    z = np.full(len(x), np.nan)
    for g, t in trends.items():
        z[pos[g]] = t.z

    def by(f):  # each surface's, after the pooled value
        return "; " + ", ".join(f"{g} {f(t.z)}" for g, t in trends.items()) if len(trends) > 1 else ""

    def spread(zz):
        return f"{np.std(zz):.2f}"

    def cover(zz):
        return f"{100 * np.mean(np.abs(zz) < 1.0):.0f} % of {len(zz)}"

    return {
        "x": x,
        "z": z,
        "z_sd_str": f"{spread(z)} (1 if calibrated)" + by(spread),
        "coverage_str": f"{cover(z)} sessions inside their 68 % interval" + by(cover),
        "tau_str": "; ".join(taus),
        "surfaces": [{"surface": g, "z": placed(len(x), pos[g], t.z)} for g, t in trends.items()],
    }, None


@router.get("/api/p/{pid}/fits/{fid}/trends")
def trends(pid: str, fid: str, request: Request, tau: str = "auto"):
    """Rolling windows (derived quantities and raw parameters, 68 and 95 % jackknife bands where the window
    has enough sessions, as the rolling fit stored them), each session's own fit where the fit has them (``runs``,
    see ``runs_out``), and per-session baselines with their smoothed trend. tau: "auto" or days."""
    d, fit, meta = _load(request, pid, fid)
    colors = param_colors(fit.names)
    try:
        labels = model_labels(F.model_for(fit))
    except Exception:  # a model file since removed or broken still leaves its stored results readable
        labels = {}
    rolling = None
    if (d / "rolling.json").is_file():
        rj = read_json(d / "rolling.json")
        wins = rj["windows"]
        x = [datetime.fromisoformat(w["date"]).timestamp() + 43200 for w in wins]

        def series(get_mid, get_band):
            s = {"mid": [get_mid(w) for w in wins]}
            for level in ("68", "95"):
                b = [get_band(w["bands"][level]) if w["bands"] and level in w["bands"] else None for w in wins]
                s[f"lo{level}"] = [v[0] if v else None for v in b]
                s[f"hi{level}"] = [v[1] if v else None for v in b]
            return s

        def quantity(k, builtin, digits):
            label, unit = label_unit(k, labels, builtin)
            return {"key": k, "label": label, "unit": unit, "format": fmt.hint("num", unit, digits(unit))}

        # every quantity any window has: a window with runs of one surface only has that surface's alone
        keys = list(max((w["derived"] for w in wins), key=len, default={}))
        keys += [k for w in wins for k in w["derived"] if k not in keys]
        keys = list(dict.fromkeys(keys))
        dlabels = derived_labels(dict.fromkeys(keys))
        if not rj.get("offset_matched"):  # stored before the offset was time-matched
            dlabels = {**dlabels, "trail_offset": (BY_DATE_LABEL, "bpm")}
        elif fit.model_options.get("trail_delta"):
            dlabels = {**dlabels, "trail_offset": (REMAINDER_LABEL.removeprefix("↳ ").capitalize(), "bpm")}
        derived = [
            {**quantity(k, dlabels, lambda u: 1 if u == "bpm" else 3),
             **series(lambda w, k=k: w["derived"].get(k), lambda b, k=k: b["derived"].get(k))}
            for k in keys
        ]  # fmt: skip
        names = wins[0]["names"] if wins else []
        params = [
            {**quantity(n, param_labels(fit.model_options), lambda u: 4), "color": colors.get(n),
             **series(lambda w, j=j: w["theta"][j], lambda b, j=j: (b["theta_lo"][j], b["theta_hi"][j]))}
            for j, n in ((j, names[j]) for j in display_order(names))
        ]  # fmt: skip
        note = ("Jackknife bands, drawn only where a window holds at least 10 effective sessions: derived quantities "
                f"by the {DELTA_STR}; raw parameters, the draws' percentiles. ")  # fmt: skip
        if rj.get("bands_version", 1) < I.BANDS_VERSION and any(w["bands"] for w in wins):
            span = meta["window"]
            note = ("Jackknife bands, drawn only where a window holds at least 10 effective sessions. The derived "
                    "quantities' bands are the draws' percentiles, made before they were centred on each window's "
                    f"estimate. To refresh them, rerun the rolling fit with From {span.get('from')} and Through "
                    f"{span['until']}; every window then comes from the cache. ")  # fmt: skip
        if any("trail_offset" in w["derived"] for w in wins):
            note += ("The trail offset's band is a bootstrap over sessions. " if rj.get("offset_matched") else
                     "The trail offset here is the difference of the typical baselines; rerun the rolling fit for the "
                     "time-matched one (every window then comes from the cache). ")  # fmt: skip
        rolling = {
            "x": x,
            "derived": derived,
            "params": params,
            "ess": [w["ess"] for w in wins],
            "note": note + APPROX,
        }
    b = read_json(d / "baselines.json")
    dates = [datetime.fromisoformat(s) for s in b["dates"]]
    surfaces = None
    if rows := F.surface_rows(meta, b["ids"]):  # a joint fit: trail baselines run higher, so a trend each
        tr, surfaces = None, surface_trends(dates, np.array(b["h"]), rows, tau)
        note = ("Smoothed level of each surface's baselines, each by its own local-level model; bands from the "
                "smoother, approximate.")  # fmt: skip
    else:
        tr, note = trend_out(dates, np.array(b["h"]), tau)
    return NumpyJSONResponse({
        "rolling": rolling,
        "runs": runs_out(d, meta, fit, b["ids"], dates, tau, labels) if rolling is None else None,
        "baselines": {"x": [t.timestamp() for t in dates], "h": b["h"], "ids": b["ids"]},
        "surfaces": surfaces,
        "x_format": fmt.hint("date"),
        "y_format": fmt.hint("num", "bpm", 1),
        "trend": tr[0] if tr else None,
        "colors": colors,
        "trend_note": note or "Smoothed level of the per-session baselines (local-level model); "
        "band from the smoother, approximate.",
    })  # fmt: skip


CURVE_Y_HAIR = 0.005  # of the y span, so the extreme lines are not clipped by the frame


def curve_limits(out: dict, g, more=()) -> tuple[list | None, list | None]:
    """The grade curve chart's axes: x exactly the grades with data; y from the lowest to the highest value drawn
    there (the fit, its widest band, and the reference curves over that range). ``more``: other fitted curves
    drawn with it (a joint fit's), whose grades are within ``g``'s span."""
    if len(g) < 2:
        return None, None
    lo_g, hi_g = float(g[0]), float(g[-1])
    vals = [c[k] for c in (out, *more) for k in ("f", "lo95", "hi95", "lo68", "hi68") if c.get(k) is not None]
    cg = out["comparators"]["grade"]
    inside = (cg >= lo_g) & (cg <= hi_g)
    vals += [out["comparators"][c][inside] for c in ("strava", "garmin", "minetti")]
    v = np.concatenate([np.asarray(x, float) for x in vals])
    v = v[np.isfinite(v)]
    ymin, ymax = float(v.min()), float(v.max())
    hair = CURVE_Y_HAIR * (ymax - ymin)
    return [lo_g, hi_g], [ymin - hair, ymax + hair]


def curve_table(d, fit, surface: str) -> dict | None:
    """One of the fit's stored grade curves (``F.curve_file``) with its 68 / 95 % bands; None when not stored."""
    p = d / F.curve_file(surface)
    if not p.is_file():
        return None
    with np.load(p) as z:
        tab = {k: z[k] for k in z.files}
    g = tab["grade_pct"]
    out = {"grade": g, "f": tab["f"], "f_sd": tab["f_sd"], "minutes": tab["minutes"]}
    for level in (68, 95):
        out[f"lo{level}"], out[f"hi{level}"] = _band(fit.ensemble, tab["draws"], level) if len(g) else (None, None)
    return out


@router.get("/api/p/{pid}/fits/{fid}/curve")
def curve(pid: str, fid: str, request: Request):
    """The fitted grade curve with 68 / 95 % bands over the ensemble, the minutes of data per grade, the
    built-in curves for comparison, where it has been published, and its form when not the quadratic (form_str). A joint fit's road and trail curves are
    both in ``curves``, each over its own runs' grades, the first of them also at the top level as any fit's."""
    root = _root(request)
    d, fit, meta = _load(request, pid, fid)
    tabs = {g: t for g in F.SURFACES if (t := curve_table(d, fit, g)) is not None}
    if not tabs:
        raise ValueError("this fit's model has no grade factor")
    out = dict(next(iter(tabs.values())))
    g = np.unique(np.concatenate([t["grade"] for t in tabs.values()]))  # every grade a curve covers
    # the published curves for comparison, a few grades past the fitted range
    lo, hi = TABLE_GRADES[0], TABLE_GRADES[-1]
    gg = np.arange(max(lo, (g[0] if len(g) else 0) - 8), min(hi, (g[-1] if len(g) else 0) + 8) + 1, 1.0)
    out["comparators"] = {"grade": gg, **{c: GradeCurve.load(c)(gg) for c in ("strava", "garmin", "minetti")}}
    joint = F.is_joint(fit.model_name)
    if joint:
        out["curves"] = {k: {**t, "support_str": support_of(t["grade"])} for k, t in tabs.items()}
    out["x_range"], out["y_range"] = curve_limits(out, g, out["curves"].values() if joint else ())
    out["x_format"], out["y_format"] = fmt.hint("num", "%", 0), fmt.hint("num", "× flat", 3)
    out["minutes_format"] = fmt.hint("num", "min", 1)
    out["support_str"] = support_of(out["grade"])
    out["form_str"] = "Linear past ±25 %." if F.grade_form(fit) != "quad" else ""
    out["estimator_str"] = f"{meta.get('estimator')}, {meta.get('n_draws')} draws. {APPROX}"
    out["published"] = meta.get("published", [])
    out["current"] = curve_store.get_current(root, pid)
    out["surface"] = meta.get("surface") if meta.get("surface") in ("road", "trail") else None
    return NumpyJSONResponse(out)


def published_curve(fit, tab: dict, surface: str) -> GradeCurve:
    """A fit's grade curve as Publish stores it: the fit's own grade factor at its parameters and under each draw,
    over TABLE_GRADES and the grades of its stored table ``tab``; minutes of data as in ``tab``, 0 elsewhere."""
    model = F.model_for(fit)
    g = np.union1d(TABLE_GRADES, tab["grade_pct"])

    def gf(th):
        return np.asarray(F.grade_factor(model, th, g, surface), float)

    draws = fit.ensemble.map(gf) if fit.ensemble is not None and len(fit.ensemble.draws) else None
    minutes = np.zeros(len(g))
    minutes[np.searchsorted(g, tab["grade_pct"])] = tab["minutes"]
    sd = None if draws is None else draws.std(axis=0)
    return GradeCurve(grade=g, f=gf(fit.theta), sd=sd, minutes=minutes, draws=draws)


def support_of(g) -> str:
    return f"{g[0]:+.0f}% to {g[-1]:+.0f}%" if len(g) else "no grade with enough data"


@router.post("/api/p/{pid}/fits/{fid}/publish")
def publish(pid: str, fid: str, body: Publish, request: Request):
    """Store the fit's grade curve (``curve``: a joint fit's road or trail one), with its ensemble draws, in the
    curve library; optionally make it the profile's current curve for its surface."""
    root = _root(request)
    d, fit, meta = _load(request, pid, fid)
    if body.curve not in F.SURFACES:
        raise ValueError("curve must be road or trail")
    p = d / F.curve_file(body.curve)
    if not p.is_file():
        raise ValueError(
            "this fit has no trail curve" if body.curve == "trail" else "this fit's model has no grade factor"
        )
    with np.load(p) as z:
        tab = {k: z[k] for k in z.files}
    if len(tab["grade_pct"]) < 2:
        raise ValueError("too few grades have enough data for a grade adjustment")
    if body.surface not in (None, "road", "trail"):
        raise ValueError("surface must be road, trail or empty")
    gc = published_curve(fit, tab, body.curve)
    form = F.curve_form(fit, body.curve)
    gc.meta = {"athlete": pid, "surface": body.surface, "model": fit.model_name, "model_version": fit.model_version,
               "fit_id": fid, "fit_name": meta["name"], "window": meta["window"], "n_sessions": fit.n_sessions,
               "estimator": meta.get("estimator"), **({"fit_curve": body.curve} if F.is_joint(fit.model_name) else {}),
               "support": [float(tab["grade_pct"][0]), float(tab["grade_pct"][-1])],
               **({"form": form} if form else {})}  # fmt: skip
    c = curve_store.add_curve(root, pid, gc, body.name, "fitted", surface=body.surface)
    pub = {"id": c["id"], "name": c["name"], "surface": body.surface}
    if F.is_joint(fit.model_name):
        pub["curve"] = body.curve
    meta["published"] = [*meta.get("published", []), pub]
    write_json(d / "meta.json", meta)
    cur = curve_store.get_current(root, pid)
    if body.make_current and body.surface:
        cur = curve_store.set_current(root, pid, **{body.surface: c["id"]})
    return {"curve": c, "current": cur}


# --- per-session inspection ---------------------------------------------------------------------------------


@router.get("/api/p/{pid}/fits/{fid}/sessions")
def sessions(pid: str, fid: str, request: Request):
    """Every session of the fit's sport under the fit: its own sessions (in-sample, with the held-out error
    where cross-validation ran and the error of the session fitted alone, ``rms_own``, where the fit has that)
    and every other eligible activity (baseline fitted with the parameters held: out-of-sample); how many stretches
    each has flagged as bad data, and whether those of a session in the fit differ from the ones the fit left
    out."""
    units = _units(request, pid)
    rows = []
    own = (F.read_own(F.fit_dir(_root(request), pid, fid)) or {}).get("sessions", {})
    for p in F.performance(_root(request), pid, fid):
        a = activity_out(p["row"], units)
        rms_own = own.get(p["id"], {}).get("rms")
        rows.append({
            "id": p["id"],
            "start": a["start"],
            "date_str": a["date_str"],
            "type_str": a["type_str"],
            "place_str": a["place_str"],
            "place_tip": a["place_tip"],
            "timer_s": a["timer_s"],
            "duration_str": a["duration_str"],
            "rms": p["rms"],
            "rms_str": num(p["rms"], ".2f"),
            "rms_heldout": p["rms_heldout"],
            "rms_heldout_str": num(p["rms_heldout"], ".2f") if p["rms_heldout"] is not None else "",
            "rms_own": rms_own,
            "rms_own_str": num(rms_own, ".2f") if rms_own is not None else "",
            "mean": p["mean"],
            "mean_str": num(p["mean"], "+.2f"),
            "baseline": p["baseline"],
            "baseline_str": num(p["baseline"], ".1f"),
            "weight": p["weight"],
            "status": "in-sample" if p["in_fit"] else "out-of-sample",
            "n_bad": p["n_bad"],
            "bad_str": bad_str(p["row"]["bad"] + p["auto"]),
            "bad_differs": p["bad_differs"],
            "bad_mark": "flags differ" if p["bad_differs"] else "",
        })  # fmt: skip
    names = read_json(F.fit_dir(_root(request), pid, fid) / "result.json")["params"]["names"]
    return NumpyJSONResponse({"sessions": rows, "colors": param_colors(names)})


def spans_str(sp) -> str:
    return ", ".join(f"{fmt.duration(a)}–{fmt.duration(b)}" for a, b in sp) or "nothing"


@router.get("/api/p/{pid}/fits/{fid}/sessions/{aid}")
def session(pid: str, fid: str, aid: str, request: Request):
    """One activity under the fit: measured HR, modeled HR (in-sample if the session was in the fit, else with
    its baseline fitted under the fit's parameters: out-of-sample), the held-out prediction from cross-
    validation, the session fitted alone where the fit has that (``own``, with ``own_numbers``: its own gain,
    slow-stage gain and baseline, the rest held at the fit's), residuals, the model's inputs, and the errors. Every
    series covers every record; the modeled
    ones are null across the stretches left out. ``bad`` lists the stretches flagged now and those detected
    (``auto``, see ``A.detect``); ``bad_note`` says when they are not the ones the fit left out of this session."""
    units = _units(request, pid)
    v = F.session_under_fit(_root(request), pid, fid, A.check_aid(aid))
    full, keep, model, fit = v["full"], v["keep"], v["model"], v["fit"]
    row = activity_out(A.get_activity(_root(request), pid, aid), units)
    status = "in-sample" if v["in_fit"] else "out-of-sample"

    def spread(x):
        """Values on the modeled samples, onto every record (null between)."""
        if x is None or len(x) != keep.sum():
            return None
        out = np.full(len(keep), np.nan)
        out[keep] = x
        return out

    pred, held = spread(v["pred"]), spread(v["heldout"])
    alone = F.own_of(F.fit_dir(_root(request), pid, fid), aid) if v["in_fit"] else None
    own = spread(alone[2]) if alone else None
    bad_note = None
    if v["in_fit"] and v["bad"] != v["bad_used"]:
        bad_note = (f"Flags differ from the fit's: it left out {spans_str(v['bad_used'])}; flagged now: "
                    f"{spans_str(v['bad'])}. The model shown is the fit's; Refit… under Result applies the flags.")  # fmt: skip
    out = {
        "id": aid,
        "date_str": row["date_str"],
        "type_str": row["type_str"],
        "status": status,
        "status_str": {
            "in-sample": "In the fit: modeled with its own fitted baseline (in-sample)"
            + ("; the held-out line refits the parameters without this session (cross-validation)."
               if v["heldout"] is not None else "."),
            "out-of-sample": "Not in the fit: only its baseline was fitted, with the fit's parameters held "
            "(out-of-sample).",
        }[status],
        "t_min": full.t / 60,
        "hr": full.hr,
        "model": pred,
        "heldout": held,
        "residual": pred - full.hr,
        "residual_heldout": held - full.hr if held is not None else None,
        "own": own,
        "residual_own": own - full.hr if own is not None else None,
        "own_numbers": own_numbers(alone[0], alone[1], fit, model) if own is not None else None,
        "bad": bad_out(row["bad"] + v["auto"]),
        "bad_note": bad_note,
        "t_format": fmt.hint("clock", scale=60.0),
        "hr_format": fmt.hint("num", "bpm", 0),
        "residual_format": fmt.hint("num", "bpm", 1),
    }  # fmt: skip
    inputs = []
    ch = full.channels
    out["inputs_axis"] = None  # the pace and GAP plot's y axis (runs)
    if "v" in ch:
        unit = pace_unit(units)
        pace_hint = fmt.hint("pace", f"/{unit}")
        resumed = full.reset & (np.arange(len(full.t)) > 0)  # the first record after a pause: a break before it

        def recorded(v):
            return np.where(resumed, np.nan, pace_from_speed(v, unit))

        inputs.append({"key": "pace", "label": f"Pace, /{unit}", "values": recorded(ch["v"]), "format": pace_hint})
        if hasattr(model, "grade_factor"):
            f = F.grade_factor(model, fit.theta, ch["g"], v["surface"] or "road")
            if v["labels"]:  # each sample's surface's curve
                f = np.where(ch["trail"] > 0.5, F.grade_factor(model, fit.theta, ch["g"], "trail"), f)
            gap = recorded(ch["v"] * f)
            inputs.append({"key": "gap", "label": f"GAP, /{unit}", "values": gap, "format": pace_hint})
        out["inputs_axis"] = pace_axis([i["values"] for i in inputs], unit, least=3)
        inputs.append({"key": "grade", "label": "Grade, %", "values": ch["g"], "format": fmt.hint("num", "%", 1)})
    if "w" in ch:
        inputs.append({"key": "power", "label": "Power, W", "values": ch["w"], "format": fmt.hint("num", "W", 0)})
        inputs.append({"key": "cadence", "label": "Cadence, rpm", "values": ch["cad"],
                       "format": fmt.hint("num", "rpm", 0)})  # fmt: skip
    out["inputs"] = inputs
    rms, mean = v["errors"]
    h = v["h"]
    numbers = [
        {"label": "Status", "value": status},
        {"label": "RMS error", "value": bpm(rms, ".2f")},
        {"label": "Mean error (model − measured)", "value": num(mean, "+.2f", "bpm")},
    ]
    if v["heldout_errors"]:
        numbers += [
            {"label": "Held-out RMS error", "value": bpm(v["heldout_errors"][0], ".2f")},
            {"label": "Held-out mean error", "value": num(v["heldout_errors"][1], "+.2f", "bpm")},
        ]
    numbers += [
        {"label": "Baseline" if len(h) == 1 else "Baselines (per hour)", "value": ", ".join(f"{x:.1f}" for x in h)
         + " bpm", "color": param_colors(fit.names)["h"]},
        {"label": "Weight in the fit", "value": f"{v['weight']:.3g}"},
        {"label": "Scored", "value": "after the first 2 min"
         + (f", without {spans_str(v['bad_used'])}" if v["bad_used"] else "")},
    ]  # fmt: skip
    out["numbers"] = numbers
    out["colors"] = param_colors(fit.names)
    out["surface_band"] = surface_band(v["labels"], full.t) if v["labels"] else None
    return NumpyJSONResponse(out)


OWN_LABELS = {"h": ("Baseline", "bpm")}


def own_label(key: str, fit: Fit, labels: dict) -> tuple[str, str]:
    """(label, unit) of a quantity of a session's own fit: a parameter, the baseline or a derived quantity."""
    return label_unit(key, labels, {**LABELS, **param_labels(fit.model_options), **OWN_LABELS})


def pm(q: dict, digits: str, unit: str) -> str:
    """value ± sd of a stored quantity; the value alone without an sd."""
    sd = q.get("sd")
    return num(q["value"], digits) + (f" ± {num(sd, '.2g')}" if sd else "") + (f" {unit}" if unit else "")


def own_numbers(own: dict, rec: dict, fit: Fit, model) -> list[dict]:
    """The Sessions view's lines for a session fitted alone: its error, then each quantity with its sd, the
    parameters beside the fit's values."""
    labels, colors = model_labels(model), param_colors(fit.names)
    theirs = dict(zip(fit.names, fit.theta))
    out = [{"label": "RMS error", "value": bpm(rec["rms"], ".2f")}]
    for key, q in rec["quantities"].items():
        label, unit = own_label(key, fit, labels)
        raw = key in own["free"]
        value = pm(q, ".4g" if raw else ".1f" if unit == "bpm" else ".3g", unit)
        if raw:
            value += f" (the fit's {num(theirs[key], '.4g')})"
        out.append({"label": label + (f" ({key})" if raw else ""), "value": value, "color": colors.get(key)})
    return out


def runs_out(d, meta: dict, fit: Fit, ids: list, dates: list, tau: str, labels: dict) -> dict | None:
    """Each session's own fit over the fit's sessions, for the Trends view: per quantity (``derived`` ones, then
    the raw ``params`` and the baseline) and per surface of a joint fit, the values with their 68 and 95 %
    intervals at the session times ``x`` (null where a session has none) and the smoothed trend of the values,
    each session counting the same. ``labels``: the model's own (``model_labels``). None for a fit without own
    fits."""
    own = F.read_own(d)
    if own is None:
        return None
    recs = [own["sessions"].get(a, {}).get("quantities", {}) for a in ids]
    groups = F.surface_rows(meta, ids) or {None: list(range(len(ids)))}
    x = np.array([t.timestamp() for t in dates])
    colors = param_colors(fit.names)

    def series(key):
        out = []
        for g, rows in groups.items():
            have = [int(i) for i in rows if key in recs[i]]
            s = {"surface": g, "label": g.capitalize() if g else "Session", "trend": None,
                 **{f: placed(len(ids), have, [recs[i][key].get(f, np.nan) for i in have])
                    for f in ("value", "lo68", "hi68", "lo95", "hi95")}}  # fmt: skip
            tr, _ = trend_out([dates[i] for i in have], np.array([recs[i][key]["value"] for i in have]), tau)
            if tr:
                t = tr[0]
                inside = (x >= t["x"][0]) & (x <= t["x"][-1])
                s["trend"] = {c: np.where(inside, np.interp(x, t["x"], t[c]), np.nan)
                              for c in ("mid", "lo68", "hi68", "lo95", "hi95")}  # fmt: skip
            out.append(s)
        return out

    def quantity(key, digits):
        label, unit = own_label(key, fit, labels)
        return {"key": key, "label": label, "unit": unit, "format": fmt.hint("num", unit, digits(unit)),
                "color": colors.get(key), "series": series(key)}  # fmt: skip

    keys = list(dict.fromkeys(k for r in recs for k in r))
    raw = [k for k in keys if k in own["free"] or k == "h"]
    names = ", ".join(own["free"])
    return {
        "x": x,
        "ids": ids,
        "derived": [quantity(k, lambda u: 1 if u == "bpm" else 3) for k in keys if k not in raw],
        "params": [quantity(k, lambda u: 1 if u == "bpm" else 4) for k in raw],
        "note": f"Each session fitted alone: its own {names} and baseline, every other parameter held at the fit's. "
        f"Whiskers are intervals from a jackknife over blocks of {own['block_s'] / 60:g} minutes within the session, "
        "and approximate: a session of a few blocks determines them poorly, and one with under "
        f"{F.OWN_MIN_BLOCKS * own['block_s'] / 60:g} minutes of heart rate is not fitted alone. The trend is the "
        "smoothed level of the values, each session counting the same.",
    }


def surface_band(rec: dict, t) -> list[list]:
    """[[from_min, to_min, "road" | "trail" | "dirt", assumed], ...]: where a trail run's map labels put it, for a
    band under its plots, gaps in the map as the fit counts them (``core.surface.band``, the run's own surface trail)."""
    t = np.asarray(t, float)
    return S.band(S.expand(rec["stretches"], t), S.expand(rec["counted"], t), t / 60, S.TRAIL)


def pair(a: str, b: str) -> str:
    """``148 / 171 bpm`` from ``148 bpm`` and ``171 bpm``: the unit once."""
    if a == fmt.MISSING or b == fmt.MISSING or " " not in a:
        return f"{a} / {b}"
    return f"{a.rsplit(' ', 1)[0]} / {b}"


def watts(v) -> str:
    return num(v, ".0f", "W")


def stats_rows(st: dict, units: str) -> list[dict]:
    """The activity box of the Sessions view: label, value and tooltip of each row."""
    moving = ("Recording time without pauses and without the stretches flagged as bad data or found automatically, "
              "except those found for heart rate alone. "
              f"A pause is a gap of more than {GAP_S:.0f} s between records, as in the model.")  # fmt: skip
    rows = []
    if st["place_state"] not in (None, "none"):  # an activity with no GPS start has no row, as without distance
        rows.append({"label": "Place", "value": st["place"] or fmt.MISSING, "tip": place_tip(st)})
    if st["sport"] == "run" or st["distance_m"] is not None:
        rows.append({"label": "Distance", "value": fmt.distance(st["distance_m"], units),
                     "tip": "Recorded distance over the moving time."})  # fmt: skip
    rows += [
        {"label": "Moving time", "value": fmt.duration(st["moving_s"]), "tip": moving},
        {"label": "Elapsed time", "value": fmt.duration(st["elapsed_s"]),
         "tip": "Clock time from the first record to the last, pauses and flagged stretches included."},
    ]  # fmt: skip
    if st["sport"] == "run":
        speed, gap = st["speed"], st["gap_speed"]
        if st["gap_fit"]:
            g = st["gap_fit"]
            gap_tip = ("Time-average over the moving time of speed × the grade factor, as Best efforts computes it, "
                       "but with the grade fitted within each lap, so a turnaround at a lap press is not smoothed over.\n"
                       f"Grade factor of the fit “{g['name']}” ({date_str(g['created'])}).")  # fmt: skip
        else:
            gap_tip = f"No grade-adjusted pace: {st['gap_missing']}."
        rows += [
            {"label": "Avg pace", "value": fmt.pace(1 / speed if speed else None, units),
             "tip": "Distance ÷ moving time."},
            {"label": "Avg GAP", "value": fmt.pace(1 / gap if gap else None, units), "tip": gap_tip},
            {"label": "Gain / loss",
             "value": pair(fmt.elevation(st["gain_m"], units), fmt.elevation(st["loss_m"], units)),
             "tip": "From the same recorded altitude as the grade, over the moving time. A climb or descent "
                    f"counts once the altitude turns back by {SS.GAIN_THRESHOLD_M:g} m, so smaller wobbles (altimeter "
                    "noise) do not add up."},
        ]  # fmt: skip
    else:
        rows += [
            {"label": "Power avg / max", "value": pair(watts(st["power_avg"]), watts(st["power_max"])),
             "tip": "Time-average over the moving time, zeros included; the highest record."},
            {"label": "Work", "value": num(st["work_kj"], ",.0f", "kJ"), "tip": "Power × time over the moving time."},
        ]  # fmt: skip
        if st["speed"] is not None:
            sp, unit = speed_disp(st["speed"], units)
            rows.append({"label": "Avg speed", "value": num(float(sp), ".1f", unit), "tip": "Distance ÷ moving time."})
    rows.append({"label": "HR avg / max", "value": pair(hr_str(st["hr_avg"]), hr_str(st["hr_max"])),
                 "tip": "Time-average over the moving time, without the stretches found for heart rate alone too; "
                        "the highest record."})  # fmt: skip
    if st["sport"] == "run":
        src = {"sport": "run", "strap_frac": st["strap_frac"]}
        rows.append({"label": "HR source", "value": st["hr_source"] or fmt.MISSING, "tip": hr_source_tip(src)
                     + f" Strap at or above {100 * A.STRAP_MIN:.0f} %, wrist at or below {100 * A.WRIST_MAX:.0f} %,"
                     " mixed between; over the whole file."})  # fmt: skip
    if st["cadence"] is not None or st["sport"] == "ride":
        unit = "spm" if st["sport"] == "run" else "rpm"
        rows.append({"label": "Avg cadence", "value": num(st["cadence"], ".0f", unit),
                     "tip": "Time-average over the moving time while above zero"
                     + (" (steps per minute, both feet)." if unit == "spm" else ".")})  # fmt: skip
    if st["sport"] == "run":
        rows.append({"label": "Surface", "value": st["surface"] or fmt.MISSING,
                     "tip": "From the watch's activity type, unless set by hand in the library."})  # fmt: skip
    return rows


# A lap's colour by its GAP, slowest to fastest of the activity's laps: matplotlib's plasma (perceptually uniform)
# from 0 to 0.566, where text in it still has 3.7:1 contrast on white and 3:1 on the share image's grey rows; nine
# evenly spaced samples, within 3/255 of the map between them.
GAP_RAMP = tuple(tuple(int(h[i : i + 2], 16) for i in (1, 3, 5)) for h in (
    "#0d0887", "#350498", "#5302a3", "#6f00a8", "#8a09a5", "#a21d9a", "#b7318a", "#ca457a", "#da5a6a"))  # fmt: skip


def ramp_color(u: float) -> str:
    """``#rrggbb`` at u in [0, 1] along GAP_RAMP."""
    u = min(1.0, max(0.0, u)) * (len(GAP_RAMP) - 1)
    i = min(int(u), len(GAP_RAMP) - 2)
    return "#" + "".join(
        f"{round(a + (b - a) * (u - i)):02x}" for a, b in zip(GAP_RAMP[i], GAP_RAMP[i + 1], strict=True)
    )


def gap_colors(speeds: list) -> list:
    """Each lap's colour by its GAP speed, linear between the slowest and the fastest; None without GAP."""
    ok = [v for v in speeds if v is not None and np.isfinite(v)]
    lo, hi = (min(ok), max(ok)) if ok else (0.0, 0.0)
    return [None if v is None or not np.isfinite(v) else ramp_color((v - lo) / (hi - lo) if hi > lo else 0.5)
            for v in speeds]  # fmt: skip


def laps_table(st: dict, units: str) -> dict | None:
    """The laps of ``SS.session_stats`` as a table: columns {"label", "unit", "tip"} and rows {"cells", "from_min",
    "to_min", "tip", "color"}, every cell a string without its unit (the column has it), ``color`` the lap's by its
    GAP (``gap_colors``). None for fewer than two laps."""
    if len(st.get("laps") or []) < 2:
        return None
    imperial = units == "imperial"

    def bare(text: str) -> str:
        return text.split(" ")[0]

    def grade(v):
        return fmt.MISSING if v is None or not np.isfinite(v) else f"{v:+.1f}".replace("-", "−")

    run = st["sport"] == "run"
    cols = [
        ("Lap", "", "Laps as the watch recorded them (lap button or auto lap)."),
        ("Time", "", "Moving time: without pauses and the stretches left out, as for the activity."),
        ("Dist", "mi" if imperial else "km", "Recorded distance over the moving time."),
    ]
    if run:
        pu = "/mi" if imperial else "/km"
        cols += [("Pace", pu, "Distance ÷ moving time."),
                 ("GAP", pu, "Time-average of speed × the grade factor, the grade fitted within the lap."),
                 ("Grade", "%", "Net climb ÷ distance.")]  # fmt: skip
    else:
        cols += [("Speed", "mph" if imperial else "km/h", "Distance ÷ moving time."),
                 ("Power", "W", "Time-average over the moving time, zeros included.")]  # fmt: skip
    cols += [
        ("HR", "bpm", "Time-average over the moving time, without the stretches found for heart rate alone too."),
        ("Gain", "ft" if imperial else "m", "Climb within the lap, counted as for the activity."),
    ]
    rows = []
    colors = gap_colors([lap["gap_speed"] for lap in st["laps"]])
    for k, lap in enumerate(st["laps"]):
        cells = [str(k + 1), fmt.duration(lap["moving_s"]), bare(fmt.distance(lap["distance_m"], units))]
        if run:
            cells += [bare(fmt.pace(1 / lap["speed"] if lap["speed"] else None, units)),
                      bare(fmt.pace(1 / lap["gap_speed"] if lap["gap_speed"] else None, units)),
                      grade(lap["grade_pct"])]  # fmt: skip
        else:
            sp = None if lap["speed"] is None else f"{float(speed_disp(lap['speed'], units)[0]):.1f}"
            cells += [sp or fmt.MISSING, bare(watts(lap["power_avg"]))]
        cells += [bare(hr_str(lap["hr_avg"])), bare(fmt.elevation(lap["gain_m"], units))]
        rows.append({"cells": cells, "from_min": lap["from_s"] / 60, "to_min": lap["to_s"] / 60,
                     "tip": f"Lap {k + 1}: {fmt.duration(lap['moving_s'])} moving", "color": colors[k]})  # fmt: skip
    # the Sessions view's narrow column leaves out Time (the row's tooltip has it); the share image shows it
    return {"columns": [{"label": a, "unit": b, "tip": c, "panel": a != "Time"} for a, b, c in cols], "rows": rows}


@router.get("/api/p/{pid}/fits/{fid}/sessions/{aid}/stats")
def session_stats(pid: str, fid: str, aid: str, request: Request):
    """Basic statistics of one activity, of either sport, as the Sessions view loads it (see
    ``mikes_app.store.session_stats``); GAP under the fit when it is a run fit with a grade factor."""
    st = SS.session_stats(_root(request), pid, fid, A.check_aid(aid))
    parts = [f"Excludes {fmt.duration(st['excluded_s'])} flagged as bad data."] if st["excluded_s"] > 0 else []
    if st["hr_excluded_s"] > 0:
        parts.append(f"Heart rate also excludes {fmt.duration(st['hr_excluded_s'])} found bad for heart rate alone.")
    note = " ".join(parts) or None
    units = _units(request, pid)
    return NumpyJSONResponse({"id": aid, "values": st, "rows": stats_rows(st, units), "note": note,
                              "laps": laps_table(st, units)})  # fmt: skip


@router.get("/api/p/{pid}/fits/{fid}/calibration")
def calibration(pid: str, fid: str, request: Request, tau: str = "auto"):
    """How well the baseline trend forecast each session before seeing it (one-step-ahead z-scores and 68 %
    coverage), and the forecast errors recorded when new activities arrived."""
    d, fit, meta = _load(request, pid, fid)
    b = read_json(d / "baselines.json")
    dates = [datetime.fromisoformat(s) for s in b["dates"]]
    h = np.array(b["h"])
    out = {"trend": None, "note": None, "forecasts": []}
    if rows := F.surface_rows(meta, b["ids"]):
        out["trend"], out["note"] = surface_calibration(dates, h, rows, tau)
    else:
        tr, out["note"] = trend_out(dates, h, tau)
        if tr:
            t = tr[1]
            z = t.z
            out["trend"] = {
                "x": (t.t[1:] * 86400),
                "z": z,
                "z_sd_str": f"{t.z_sd:.2f} (1 if calibrated)",
                "coverage_str": f"{100 * t.coverage68:.0f} % of {len(z)} sessions inside their 68 % interval",
                "tau_str": tr[0]["tau_str"],
            }
    out["x_format"], out["y_format"] = fmt.hint("date"), fmt.hint("num", "", 2)
    out["forecasts"] = [forecast_out(r) for r in F.list_forecasts(_root(request), pid, meta["sport"])]
    out["colors"] = param_colors(fit.names)
    return NumpyJSONResponse(out)
