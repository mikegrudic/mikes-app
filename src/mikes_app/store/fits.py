"""Stored fits, ``profiles/<pid>/fits/``, and what the fit jobs, the upload path and the server share.

One directory per fit, ``fits/<fid>/``:

- ``result.json``, ``samples.npz``  written by ``hrmodel.fit.Fit.save``
- ``meta.json``       id, sport, created, name, window, surface, heldout_rms, model, params (the job's request,
                      with the grade window ``grade_half_m`` and speed source ``speed`` its runs were loaded
                      with), n_sessions, estimator, comparison, bad ({aid: [[from, to], ...]}, the stretches
                      flagged as bad data or detected (``A.detect``) that the fit left out; absent in fits made
                      before flags existed), strap_left_out (ids of the runs the strap-only rule left out; absent
                      in older fits), surfaces ({aid: "road" | "trail"} of every session a joint fit loaded, the
                      run's own surface), labels ({aid: digest} of the map labels of the trail runs a fit with
                      trail_delta loaded with them, see ``store.surface_labels``) and heldout_by_surface (joint
                      fits); written last, so a directory without it is incomplete
- ``baselines.json``  {"ids", "dates", "h"}: one baseline per session (mean over its segments) under the fit's
                      parameters; for a rolling fit, every session in the grid's span
- ``heldout.npz``     cross-validated modeled HR per fit session (``pred``, ``offsets``), when CV ran
- ``curve.npz``       ``hrmodel.fit.grade_curve_table`` output, for models with a grade factor; a joint road + trail
                      fit's road curve over its road runs, and ``curve_trail.npz`` its trail curve over its trail runs
- ``h_typ_by.npz``    joint fits with both surfaces: each surface's typical baseline (``road_hat``, ``trail_hat``)
                      and its value under each ensemble draw (``road``, ``trail``)
- ``rolling.json``    rolling fits only: one entry per window
- ``own.json``, ``own.npz``  each session fitted alone under the fit (``write_own``): its own gain, slow-stage gain
                      and baseline with their intervals, and its modeled HR; absent in rolling fits and in fits
                      made before this existed
- ``perf.json``       cache of per-session errors under this fit, keyed by file and flagged stretches (deletable)

``fits/current.json`` = {"run": fid, "ride": fid}; ``fits/forecasts.json`` = {aid: record} holds each new
activity's forecast error under the fit that was current when it arrived. ``fits/.staging/`` holds fits being
built to take a stored fit's place (``replace_fit``); what a killed job leaves there is deletable.
"""

import fcntl
import json
import os
import re
import shutil
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
from hrmodel.fit import EXP_CUT, Fit, baselines, kernel_weights, scored
from hrmodel.models import (
    CAD_FORMS,
    GRADE_FORMS,
    HRModel,
    RidePowerModel,
    RunGapModel,
    RunGapSurfacesModel,
    check_model,
    load_model,
)
from hrmodel.sessions import GRADE_HALF_M, SPEEDS, split_segments

from mikes_app.core.curves import FLOOR
from mikes_app.store import activities as A
from mikes_app.store import surface_labels as L
from mikes_app.store.fs import NotFound, check_id, make_unique_dir, now_iso, profile_dir, read_json, write_json
from mikes_app.store.profiles import SETTINGS, get_settings

SPORTS = ("run", "ride")
WINDOWS = ("single", "boxcar", "exp")
DEFAULT_DAYS = {"run": 90.0, "ride": 120.0}  # runs: within noise of the best window in a forecast backtest
SPORT_CHANNELS = {"run": ("v", "g"), "ride": ("w", "cad")}
JOINT = RunGapSurfacesModel.name  # road + trail, one grade curve each; a "both" request with separate_curves
BUILTIN_NAMES = ("run_gap", "ride_power", JOINT)
SURFACES = ("road", "trail")
F_SCALE = 4.0  # bpm, soft-L1 scale of the robust loss
STRIDE = 5
LEGACY_SPEED = "watch"  # the speed source of run fits stored before fits recorded theirs
STRAP_DEFAULT_SHARE = 0.5  # strap-only is the default when at least this share of the runs are strap runs
_MODEL_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.py")
_lock = threading.Lock()


# --- layout -------------------------------------------------------------------------------------------------


def fits_dir(root: Path, pid: str) -> Path:
    return profile_dir(root, pid) / "fits"


def fit_dir(root: Path, pid: str, fid: str) -> Path:
    d = fits_dir(root, pid) / check_id(fid, "fit id")
    if not (d / "meta.json").is_file():
        raise NotFound(f"no fit {fid!r}")
    return d


def read_meta(root: Path, pid: str, fid: str) -> dict:
    return read_json(fit_dir(root, pid, fid) / "meta.json")


def list_fits(root: Path, pid: str, sport: str | None = None) -> list[dict]:
    """meta.json of every complete fit, newest first."""
    d = fits_dir(root, pid)
    out = []
    for sub in sorted(d.iterdir(), reverse=True) if d.is_dir() else []:
        if (sub / "meta.json").is_file():
            m = read_json(sub / "meta.json")
            if sport is None or m.get("sport") == sport:
                out.append(m)
    return out


def load_fit(root: Path, pid: str, fid: str) -> Fit:
    return Fit.load(fit_dir(root, pid, fid))


def new_fit_dir(root: Path, pid: str) -> tuple[str, Path]:
    return make_unique_dir(fits_dir(root, pid))


def auto_name(p: dict, until: str, kind: str = "fit") -> str:
    """The name a fit job gives a fit when its request names none: ``Run road, 91-day window to 2026-12-05``."""
    w = p["window"]
    days = f"{w['days']:g}"
    what = {"single": "all sessions", "boxcar": f"{days}-day window", "exp": f"exp. window, τ = {days} d"}[w["kind"]]
    surface = f" {p['surface']}" if p["sport"] == "run" and p["surface"] != "both" else ""
    label = f"{p['sport'].capitalize()}{surface}, {what} to {until}"
    return "Rolling: " + label if kind == "rolling" else label


NAME_MAX = 100
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def rename_fit(root: Path, pid: str, fid: str, name: str | None) -> dict:
    """Give a stored fit a new name, or with an empty one its automatic name back. Nothing else changes."""
    if name is not None and not isinstance(name, str):
        raise ValueError("a fit's name must be text")
    name = (name or "").strip()
    if len(name) > NAME_MAX:
        raise ValueError(f"a fit's name can be at most {NAME_MAX} characters, not {len(name)}")
    if _CONTROL.search(name):
        raise ValueError("a fit's name cannot contain control characters such as tabs or line breaks")
    d = fit_dir(root, pid, fid)
    with _locked(fits_dir(root, pid) / ".meta.lock"):
        meta = read_json(d / "meta.json")
        meta["name"] = name or auto_name(meta["params"], meta["window"]["until"], meta.get("kind", "fit"))
        write_json(d / "meta.json", meta)
    return meta


def given_name(meta: dict) -> str | None:
    """A stored fit's name when it was given one, else None: it has its automatic name."""
    auto = auto_name(meta["params"], meta["window"]["until"], meta.get("kind", "fit"))
    return None if meta["name"] == auto else meta["name"]


STAGING = ".staging"  # fits/.staging/<id>: fits being built to take another's place, which no listing sees


def staging_dir(root: Path, pid: str) -> Path:
    """A new directory to build a fit in for ``replace_fit``."""
    return make_unique_dir(fits_dir(root, pid) / STAGING)[1]


def replace_fit(root: Path, pid: str, fid: str, new: Path) -> None:
    """Move the complete fit in ``new`` (a ``staging_dir``, its meta.json naming ``fid``) to id ``fid`` and delete
    the fit that was there. Whatever names the id stays with it: the current fit, plans pinned to it, its recorded
    forecasts."""
    parent = fits_dir(root, pid)
    target = parent / check_id(fid, "fit id")
    old = new.with_name(new.name + "-old")
    with _locked(parent / ".meta.lock"):
        if target.exists():
            os.rename(target, old)
        os.rename(new, target)
    shutil.rmtree(old, ignore_errors=True)


def delete_fit(root: Path, pid: str, fid: str) -> None:
    d = fit_dir(root, pid, fid)
    (d / "meta.json").unlink()
    shutil.rmtree(d)
    cur = _read_current(root, pid)
    if fid in cur.values():
        write_json(fits_dir(root, pid) / "current.json", {k: v for k, v in cur.items() if v != fid})


def delete_all_fits(root: Path, pid: str) -> int:
    """Delete every stored fit of the profile, leaving none current; the number deleted. Published grade
    adjustments are copies and stay."""
    ids = [m["id"] for m in list_fits(root, pid)]
    for fid in ids:
        delete_fit(root, pid, fid)
    return len(ids)


def _read_current(root, pid):
    try:
        return read_json(fits_dir(root, pid) / "current.json")
    except NotFound:
        return {}


def get_current(root: Path, pid: str, sport: str) -> str | None:
    fid = _read_current(root, pid).get(sport)
    try:
        return fid if fid and fit_dir(root, pid, fid) else None
    except NotFound:
        return None


def set_current(root: Path, pid: str, sport: str, fid: str) -> None:
    if sport not in SPORTS:
        raise ValueError(f"sport must be one of {SPORTS}")
    if read_meta(root, pid, fid)["sport"] != sport:
        raise ValueError(f"fit {fid} is not a {sport} fit")
    with _locked(fits_dir(root, pid) / ".current.lock"):
        cur = _read_current(root, pid)
        cur[sport] = fid
        write_json(fits_dir(root, pid) / "current.json", cur)


@contextmanager
def _locked(path: Path):
    """Exclusive lock across threads and processes (the server and job workers write the same files)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock, open(path, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# --- models -------------------------------------------------------------------------------------------------


def models_dir(root: Path) -> Path:
    return Path(root) / "models"


def list_models(root: Path) -> list[dict]:
    """Built-ins, then the .py files in the data root's models/ with check_model's verdict."""
    out = [
        {"id": "builtin", "name": "Built-in (running GAP / cycling power)", "sport": None, "problems": []},
    ]
    d = models_dir(root)
    for p in sorted(d.glob("*.py")) if d.is_dir() else []:
        try:
            m = load_model(p)
            problems = check_model(m)
            sport = next((s for s, ch in SPORT_CHANNELS.items() if set(m.channels) <= set(ch)), None)
            if sport is None:
                problems.append(f"channels {m.channels} match neither runs {SPORT_CHANNELS['run']} nor rides")
            out.append(
                {"id": p.name, "name": f"{p.name} ({m.name} v{m.version})", "sport": sport, "problems": problems}
            )
        except Exception as e:
            out.append({"id": p.name, "name": p.name, "sport": None, "problems": [f"{type(e).__name__}: {e}"]})
    return out


def build_model(root: Path, params: dict) -> HRModel:
    """The model a (normalized) fit request names: for runs, one grade curve, or with separate_curves the joint
    road + trail model (with trail_delta, trail's offset delta_t), its grade curves of grade_form; with tau_hr, the
    fast time constant a function of HR (on rides in place of tau_dn)."""
    sport = params["sport"]
    tau_hr = params["tau_hr"]
    if params["model"] == "builtin":
        if sport == "run":
            form = params.get("grade_form") or "quad"
            if params["separate_curves"]:
                return RunGapSurfacesModel(tau_hr=tau_hr, grade_form=form, trail_delta=bool(params.get("trail_delta")))
            return RunGapModel(tau_hr=tau_hr, grade_form=form)
        cad = params["cad_form"]
        return RidePowerModel(cad_form=None if cad in (None, "none") else cad, threshold=params["threshold"],
                              tau_hr=tau_hr)  # fmt: skip
    name = params["model"]
    if not _MODEL_FILE.fullmatch(name) or not (models_dir(root) / name).is_file():
        raise ValueError(f"no model file {name!r} in {models_dir(root)}")
    m = load_model(models_dir(root) / name)
    problems = check_model(m)
    if problems:
        raise ValueError(f"{name}: " + "; ".join(problems))
    if not set(m.channels) <= set(SPORT_CHANNELS[sport]):
        raise ValueError(f"{name} reads {m.channels}; a {sport} has {SPORT_CHANNELS[sport]}")
    return m


def model_for(fit: Fit) -> HRModel:
    """Rebuilds the model a fit was made with; ValueError when that model is gone or its version changed."""
    if fit.model_name == "run_gap":
        m = RunGapModel(**fit.model_options)
    elif fit.model_name == JOINT:
        m = RunGapSurfacesModel(**fit.model_options)
    elif fit.model_name == "ride_power":
        m = RidePowerModel(**fit.model_options)
    elif fit.options.get("model_path"):
        m = load_model(fit.options["model_path"])
    else:
        raise ValueError(f"cannot rebuild model {fit.model_name!r}")
    if m.name != fit.model_name or m.version != fit.model_version:
        raise ValueError(f"the fit used {fit.model_name} v{fit.model_version}; the model is now {m.name} v{m.version}")
    return m


def is_joint(model) -> bool:
    """Whether a model (or a model name) is the joint road + trail model."""
    return (model if isinstance(model, str) else getattr(model, "name", None)) == JOINT


def mark_surface(session, surface: str | None, labels: dict | None = None):
    """Mark a run with its own surface (``surface_of``) and set the ``trail`` channel the joint model reads: 1 on
    trail, 0 on road, throughout; for a trail run with map ``labels`` (a ``surface_labels`` record), per sample. A
    run of unknown surface counts as road. ``labels_digest`` names the labels used, None without."""
    surface = "trail" if surface == "trail" else "road"
    session.surface = surface
    use = labels if surface == "trail" and labels else None
    session.labels_digest = L.digest(use)
    if use:
        session.channels["trail"] = L.trail_channel(use, session.t)
    else:
        session.channels["trail"] = np.full(len(session.t), 1.0 if surface == "trail" else 0.0)
    return session


def surface_of(session) -> str:
    """A loaded run's own surface (``mark_surface``), whatever its samples' labels; else trail when any sample is,
    and road when unmarked."""
    if getattr(session, "surface", None) in SURFACES:
        return session.surface
    tr = session.channels.get("trail")
    return "trail" if tr is not None and np.any(np.asarray(tr) > 0.5) else "road"


def labels_for(root: Path, pid: str, aid: str, params: dict, surface: str | None) -> dict | None:
    """The map labels a fit with these params reads for a run: a trail run's, under trail_delta; else None."""
    return L.run_labels(root, pid, aid) if params.get("trail_delta") and surface == "trail" else None


def grade_factor(model, theta, grade_pct, surface: str = "road"):
    """The model's grade factor on a surface: a joint fit's road or trail curve, any other model's only one."""
    return model.grade_factor(theta, grade_pct, surface) if is_joint(model) else model.grade_factor(theta, grade_pct)


CURVE_PARAMS = {"run_gap": {"road": ("a", "b", "c")}, JOINT: {"road": ("a", "b", "c"), "trail": ("a_t", "b_t", "c_t")}}


def grade_form(fit: Fit) -> str:
    """The form of a built-in run fit's grade curves; "quad" for fits made before the option."""
    return fit.model_options.get("grade_form", "quad")


def curve_form(fit: Fit, surface: str = "road") -> dict | None:
    """A fit's grade curve on a surface as its formula (``core.curves.form_values``): its type (hrmodel's grade
    form) and a, b, c at the fit and under each draw; None for a model whose curve is not one of those."""
    names = CURVE_PARAMS.get(fit.model_name, {}).get(surface)
    if names is None:
        return None
    i = [list(fit.names).index(n) for n in names]
    a, b, c = (float(x) for x in np.asarray(fit.theta)[i])
    out = {"type": grade_form(fit), "model": fit.model_name, "params": list(names), "a": a, "b": b, "c": c,
           "floor": FLOOR}  # fmt: skip
    if fit.ensemble is not None and len(fit.ensemble.draws):
        out["draws"] = np.asarray(fit.ensemble.draws)[:, i].tolist()
    return out


def curve_file(surface: str) -> str:
    """The grade table of a fit's curve on a surface (a joint fit's trail curve has its own)."""
    return "curve_trail.npz" if surface == "trail" else "curve.npz"


def fit_surfaces(meta: dict) -> dict:
    """{aid: surface} of the sessions a joint fit loaded, as it fitted them; empty for any other fit."""
    return meta.get("surfaces") or {}


def surface_rows(meta: dict, ids) -> dict[str, list[int]]:
    """{surface: positions in ``ids``} of a joint fit's sessions, for each surface it fitted any on; {} for any
    other fit."""
    sf = fit_surfaces(meta)
    rows = {g: [i for i, a in enumerate(ids) if sf.get(a, "road") == g] for g in SURFACES} if sf else {}
    return {g: k for g, k in rows.items() if k}


def save_h_typ_by(d: Path, ens) -> None:
    """A joint fit's per-surface typical baselines and their draws (h_typ_by.npz), when it has both surfaces."""
    by = ens.h_typ_by or {}
    if set(SURFACES) <= set(by):
        np.savez(d / "h_typ_by.npz", **{k: by[k] for k in SURFACES},
                 **{f"{k}_hat": ens.h_typ_by_hat[k] for k in SURFACES})  # fmt: skip


def load_h_typ_by(d: Path, ens) -> None:
    """Attach h_typ_by.npz, when there is one, to a loaded fit's ensemble."""
    p = d / "h_typ_by.npz"
    if ens is None or not p.is_file():
        return
    with np.load(p) as z:
        ens.h_typ_by = {k: z[k] for k in SURFACES}
        ens.h_typ_by_hat = {k: float(z[f"{k}_hat"]) for k in SURFACES}


# --- fit requests -------------------------------------------------------------------------------------------


def strap_default(root: Path, pid: str) -> dict:
    """Whether a fit request leaves out runs without chest-strap HR when it does not say: yes when at least
    STRAP_DEFAULT_SHARE of the runs a fit could draw on (``A.eligible``, any surface and date, not excluded) are
    strap runs, the others (mixed, wrist, unknown) counting against; no with no runs. {"on", "n_strap", "n_runs",
    "note"}."""
    runs = A.eligible(A.list_activities(root, pid, sport="run"), "run", "both")
    n_strap = sum(A.hr_source(r) == "strap" for r in runs)
    on = bool(runs) and n_strap >= STRAP_DEFAULT_SHARE * len(runs)
    have = f"{n_strap} of {len(runs)} {'run has' if len(runs) == 1 else 'runs have'} chest-strap heart rate"
    note = (f"On by default: {have}, at least {100 * STRAP_DEFAULT_SHARE:.0f} %." if on else
            f"Off by default: {have}, under {100 * STRAP_DEFAULT_SHARE:.0f} %." if runs else "Off by default: no runs.")  # fmt: skip
    return {"on": on, "n_strap": n_strap, "n_runs": len(runs), "note": note}


def normalize_for(root: Path, pid: str, params: dict) -> dict:
    """``normalize`` with the profile's settings and its strap-only default."""
    return normalize(params, get_settings(root, pid), strap_default(root, pid)["on"])


def normalize(params: dict, settings: dict | None = None, strap_only_default: bool = False) -> dict:
    """A fit request with defaults filled in and values checked. Keys: sport, model, ids, surface, window
    {kind, days, until, from}, robust, hourly, slow, cad_form, threshold (rides: fit p_d, else hold it at 0; false
    for runs), fit_p_d (built-in run models, else None: fit p_d, else hold it at 0; true when the request leaves it
    out, as run fits did before the option, whose stored requests carry ``threshold: false``), tau_hr (built-in
    models; false when the request leaves it out, as before the option), grade_form (built-in run models, else None;
    "quad" when the request leaves it out, as before the option), n_boot, cv, compare, workers, start_from, replaces
    (only when the request has it: the id of a stored fit this one takes the place of, see ``grow_request``), name,
    grade_half_m and speed (runs; the request's, else the profile ``settings``, else their defaults), strap_only (the
    request's, else ``strap_only_default``; only for runs chosen by the selection rules, not by ids, else false),
    separate_curves (runs of both surfaces: the joint model; else false) and trail_delta (with separate_curves: trail
    runs' map labels per sample and trail's fitted offset delta_t; false when the request leaves it out, as joint
    fits had run-level surfaces and no delta_t before the option). A stored request's trail_scale (the dropped trail
    effort factor s_t) may be false and is left out; true is refused."""
    p = dict(params or {})
    st = {**SETTINGS, **(settings or {})}
    sport = p.get("sport", "run")
    if sport not in SPORTS:
        raise ValueError(f"sport must be one of {SPORTS}")
    win = dict(p.get("window") or {})
    kind = win.get("kind", "boxcar")
    if kind not in WINDOWS:
        raise ValueError(f"window kind must be one of {WINDOWS}")
    days = win.get("days") or DEFAULT_DAYS[sport]
    if not float(days) > 0:
        raise ValueError("window days must be positive")
    until = win.get("until") or None
    start = win.get("from") or None
    for d in (until, start):
        if d is not None:
            date.fromisoformat(d)
    if until and start and start > until:
        raise ValueError("the From date is after the Through date")
    cad = p.get("cad_form", "linear")
    if cad not in (*CAD_FORMS, None, "none"):
        raise ValueError(f"cad_form must be one of {CAD_FORMS} or none")
    ids = p.get("ids")
    if ids is not None and (not isinstance(ids, list) or not ids):
        raise ValueError("ids must be a non-empty list of activity ids, or null")
    surface = p.get("surface") or "road"  # a stored ride request has None
    if sport == "run" and surface not in ("road", "trail", "both"):
        raise ValueError("surface must be road, trail or both")
    speed = p.get("speed") or st["speed"]
    if speed not in SPEEDS:
        raise ValueError(f"speed must be one of {', '.join(SPEEDS)}, not {speed!r}")
    n_boot = int(p.get("n_boot", 200))
    if not 0 <= n_boot <= 2000:
        raise ValueError("n_boot must be between 0 and 2000")
    strap_only = p.get("strap_only", strap_only_default)
    if strap_only is not True and strap_only is not False:
        raise ValueError(f"strap_only must be true or false, not {strap_only!r}")
    separate = sport == "run" and surface == "both" and bool(p.get("separate_curves", False))
    if p.get("trail_scale"):
        raise ValueError("the trail effort factor s_t (trail_scale) is no longer offered: send the request without it")
    model = p.get("model") or "builtin"
    builtin_run = sport == "run" and model == "builtin"
    form = (p.get("grade_form") or "quad") if builtin_run else None
    if form is not None and form not in GRADE_FORMS:
        raise ValueError(f"grade_form must be one of {', '.join(GRADE_FORMS)}, not {form!r}")
    fit_p_d = (p.get("fit_p_d") is None or bool(p["fit_p_d"])) if builtin_run else None
    return {
        "sport": sport,
        "model": model,
        "ids": [A.check_aid(str(i)) for i in ids] if ids else None,
        "surface": surface if sport == "run" else None,
        "window": {"kind": kind, "days": float(days), "until": until, "from": start},
        "robust": bool(p.get("robust", False)),
        "hourly": bool(p.get("hourly", False)),
        "slow": bool(p.get("slow", True)),
        "cad_form": cad if sport == "ride" else None,
        "threshold": bool(p.get("threshold", False)) if sport == "ride" else False,
        "fit_p_d": fit_p_d,
        "separate_curves": separate,
        "trail_delta": separate and model == "builtin" and bool(p.get("trail_delta", False)),
        "tau_hr": model == "builtin" and bool(p.get("tau_hr", False)),
        "grade_form": form,
        "n_boot": n_boot,
        "cv": bool(p.get("cv", True)),
        "compare": bool(p.get("compare", True)),
        "workers": p.get("workers"),
        "start_from": p.get("start_from"),
        **({"replaces": check_id(p["replaces"], "fit id")} if p.get("replaces") else {}),
        "name": (p.get("name") or "").strip() or None,
        "grade_half_m": float(p.get("grade_half_m") or st["grade_half_m"]) if sport == "run" else None,
        "speed": speed if sport == "run" else None,
        # a selection rule: ticked activities are fitted whatever their source, as whatever their surface
        "strap_only": strap_only and sport == "run" and not ids,
    }


def window_end(until: str | None) -> datetime:
    """The (exclusive) end of a window that runs through local date ``until`` (default today)."""
    d = date.fromisoformat(until) if until else datetime.now().astimezone().date()
    return datetime(d.year, d.month, d.day).astimezone() + timedelta(days=1)


def window_span(window: dict, at: datetime) -> datetime | None:
    """Oldest start time a window ending at ``at`` gives any weight."""
    if window["kind"] == "boxcar":
        return at - timedelta(days=window["days"])
    if window["kind"] == "exp":
        return at - timedelta(days=EXP_CUT * window["days"])
    return None


def eligible_since(window: dict, at: datetime) -> datetime | None:
    """Oldest start time a single fit admits: the window's span, cut at the From date (local midnight)."""
    span = window_span(window, at)
    if not window.get("from"):
        return span
    d = date.fromisoformat(window["from"])
    lo = datetime(d.year, d.month, d.day).astimezone()
    return lo if span is None else max(span, lo)


def window_weights(dates, window: dict, at: datetime) -> np.ndarray:
    if window["kind"] == "single":
        return (np.array([d.timestamp() for d in dates], float) < at.timestamp()).astype(float)
    return kernel_weights(dates, at, window["kind"], window["days"])


def fix_for(model: HRModel, params: dict) -> dict:
    """Held parameters: the slow stage off means d = 0 with p_d and tau_w, then unidentified, at x0; else a
    built-in run model holds p_d = 0 unless the request fits it (the ride model holds it itself)."""
    if params["slow"]:
        return {"p_d": 0.0} if params.get("fit_p_d") is False else {}
    x0 = {p.name: p.x0 for p in model.params}
    if "d" not in x0:
        raise ValueError(f"model {model.name} has no slow stage (no parameter d) to switch off")
    return {"d": 0.0, **{k: x0[k] for k in ("p_d", "tau_w") if k in x0}}


def fit_kwargs(model: HRModel, params: dict) -> dict:
    return dict(robust=params["robust"], f_scale=F_SCALE, stride=STRIDE, fix=fix_for(model, params))


def candidate_rows(root: Path, pid: str, params: dict, since: datetime | None, at: datetime) -> list[dict]:
    """Activity rows a request covers, oldest first: its explicit ids, or the rows the selection rules admit
    with since <= start < at."""
    rows = A.list_activities(root, pid)
    if params["ids"]:
        by_id = {r["id"]: r for r in rows}
        missing = [i for i in params["ids"] if i not in by_id]
        if missing:
            raise ValueError(f"no activities {missing}")
        out = [by_id[i] for i in params["ids"]]
        wrong = [r["id"] for r in out if r["sport"] != params["sport"]]
        if wrong:
            raise ValueError(f"activities {wrong} are not {params['sport']}s")
        return sorted(out, key=lambda r: r["start"] or "")
    out = A.eligible(rows, params["sport"], params["surface"] or "both", params.get("strap_only", False))
    lo = since.timestamp() if since else -np.inf
    return [r for r in out if lo <= datetime.fromisoformat(r["start"]).timestamp() < at.timestamp()]


def strap_left_out(root: Path, pid: str, params: dict, since: datetime | None, at: datetime) -> list[str]:
    """Ids of the runs the strap-only rule leaves out of a request's selection (wrist, mixed or unknown source)."""
    if not params.get("strap_only"):
        return []
    kept = {r["id"] for r in candidate_rows(root, pid, params, since, at)}
    every = candidate_rows(root, pid, {**params, "strap_only": False}, since, at)
    return [r["id"] for r in every if r["id"] not in kept]


def grade_window(params: dict) -> float | None:
    """The grade window a fit's runs are loaded with; fits from before it was recorded used hrmodel's default."""
    return (params.get("grade_half_m") or GRADE_HALF_M) if params.get("sport", "run") == "run" else None


def run_speed(params: dict) -> str | None:
    """The speed source a fit's runs are loaded with."""
    return (params.get("speed") or LEGACY_SPEED) if params.get("sport", "run") == "run" else None


def load_for(root: Path, pid: str, aid: str, params: dict, bad=None, surface=None):
    """A session as a fit with these params sees it: its grade window and speed source, the stretches ``bad``
    ([[from, to], ...]; by default those flagged now and those detected, see ``A.detect``) dropped, prepared, and
    a run marked with its ``surface`` and, under trail_delta, a trail run's map labels (``mark_surface``).
    ``flagged`` on the result holds the stretches dropped."""
    full = A.load_session(root, pid, aid, grade_window(params), run_speed(params))
    if bad is None:
        bad = A.all_spans(A.bad_spans(root, pid).get(aid, []), A.detect(full))
    s = prepare(A.drop_bad(full, bad), params)
    s.flagged = [list(x) for x in bad]
    if "v" not in s.channels:
        return s
    return mark_surface(s, surface, labels_for(root, pid, aid, params, surface))


def flagged_now(root: Path, pid: str, aid: str, params: dict, manual=None) -> tuple[list, list[dict]]:
    """(spans, detected): the stretches a fit with these params would leave out of a session now (flagged and
    detected, see ``load_for``), and the detected ones, from the cache of detected stretches."""
    manual = A.bad_spans(root, pid).get(aid, []) if manual is None else manual
    auto = A.auto_stretches(root, pid, aid, grade_window(params), run_speed(params))
    return A.all_spans(manual, auto), auto


def prepare(session, params: dict):
    """Session as fitted: split into hour-long baseline segments when the request asks for them."""
    return split_segments(session, 3600.0) if params.get("hourly") else session


def load_sessions(root: Path, pid: str, rows: list[dict], params: dict, log=print, bad=None, surfaces=None):
    """(sessions, skipped [(aid, reason)]) for the rows, prepared for the fit, without the stretches in ``bad``
    ({aid: [[from, to], ...]}; by default those flagged now and those detected), each run marked with its surface
    in ``surfaces`` ({aid: surface}), else its row's."""
    out, skipped = [], []
    for r in rows:
        surface = (surfaces or {}).get(r["id"], r.get("surface"))
        try:
            out.append(load_for(root, pid, r["id"], params, None if bad is None else bad.get(r["id"], []), surface))
        except ValueError as e:
            skipped.append((r["id"], str(e)))
            log(f"skipping {r['id']}: {e}")
    return out, skipped


def session_baseline(h: np.ndarray) -> float:
    """One number per session for trends: the mean over its segments."""
    return float(np.mean(h))


def write_baselines(d: Path, ids, dates, hs) -> None:
    write_json(
        d / "baselines.json",
        {"ids": list(ids), "dates": [x.isoformat() for x in dates], "h": [session_baseline(h) for h in hs]},
    )


def save_heldout(d: Path, preds) -> None:
    np.savez(d / "heldout.npz", pred=np.concatenate(preds), offsets=np.r_[0, np.cumsum([len(p) for p in preds])])


def read_heldout(d: Path) -> list[np.ndarray] | None:
    p = d / "heldout.npz"
    if not p.is_file():
        return None
    with np.load(p) as z:
        o = z["offsets"]
        return [z["pred"][o[i] : o[i + 1]] for i in range(len(o) - 1)]


OWN_FREE = ("k", "d")  # the gain and the slow-stage gain: what a session fits of its own beside its baseline
OWN_VERSION = 1
OWN_MIN_BLOCKS = 3  # jackknife blocks of measured heart rate a session needs to be fitted alone (15 minutes)


def own_free(fitted: Fit) -> list[str]:
    """The parameters each session fits of its own under a fit, beside its baseline: those of OWN_FREE the fit
    itself fitted. Empty for a model without them."""
    return [n for n in OWN_FREE if n in fitted.free]


def write_own(d: Path, own: dict) -> None:
    """A fit's sessions fitted alone (the fit job's ``run_fits``): own.json = {"version", "free", "block_s",
    "sessions": {aid: {"theta": {name: value}, "h": [per segment], "rms", "quantities": {key: {"value", "sd",
    "lo68", "hi68", "lo95", "hi95"}}}}}, the quantities being the free parameters, the baseline "h" and the model's
    derived ones that depend on them; own.npz = each session's modeled HR, as heldout.npz."""
    preds = own.pop("pred")
    np.savez(d / "own.npz", pred=np.concatenate(preds), offsets=np.r_[0, np.cumsum([len(p) for p in preds])])
    write_json(d / "own.json", {"version": OWN_VERSION, **own})


def read_own(d: Path) -> dict | None:
    """own.json of a fit directory, None when the fit has none (or one of another version)."""
    try:
        own = read_json(d / "own.json")
    except (NotFound, ValueError):
        return None
    return own if own.get("version") == OWN_VERSION else None


def own_of(d: Path, aid: str) -> tuple[dict, dict, np.ndarray] | None:
    """(own.json, the session's record in it, its modeled HR) for a session fitted alone under the fit in d; None
    when the fit has no such fit of it."""
    own = read_own(d)
    if own is None or aid not in own["sessions"] or not (d / "own.npz").is_file():
        return None
    i = list(own["sessions"]).index(aid)
    with np.load(d / "own.npz") as z:
        o = z["offsets"]
        return own, own["sessions"][aid], z["pred"][o[i] : o[i + 1]]


def labels_used(sessions) -> dict:
    """The meta.json record of the map labels a fit's trail runs were loaded with: {aid: digest}."""
    return {s.id: s.labels_digest for s in sessions if getattr(s, "labels_digest", None)}


def bad_used(sessions) -> dict:
    """The meta.json record of the stretches (flagged and detected) a fit's sessions were loaded without."""
    return {s.id: s.flagged for s in sessions if getattr(s, "flagged", None)}


def fit_bad(meta: dict, aid: str) -> list:
    """The flagged stretches a stored fit left out of one of its sessions."""
    return (meta.get("bad") or {}).get(aid, [])


def write_meta(d: Path, meta: dict) -> dict:
    """meta.json, last: the fit becomes visible. Its id is the directory's name unless ``meta`` gives one (a fit
    built in a ``staging_dir``)."""
    meta = {"id": d.name, "created": now_iso(), **meta}
    write_json(d / "meta.json", meta)
    return meta


# --- one session under a fit --------------------------------------------------------------------------------


def errors(session, pred) -> tuple[float, float]:
    """(RMS, mean) of modeled minus measured HR, skipping the first 2 min as the fit's scoring does."""
    e = scored(session, pred)
    return (float(np.sqrt(np.mean(e**2))), float(np.mean(e))) if len(e) else (np.nan, np.nan)


def _status(fit: Fit, aid: str):
    try:
        return fit.session_ids.index(aid)
    except ValueError:
        return None


def session_under_fit(root: Path, pid: str, fid: str, aid: str) -> dict:
    """One activity under a fit: modeled HR with its own baseline (from the fit if the session was in it, else
    fitted with the fit's parameters held, which makes it out-of-sample), the held-out prediction from
    cross-validation where there is one, and the errors.

    A session of the fit is modeled without the stretches the fit left out, so it shows what the fit did; any
    other without those flagged or detected now. ``full`` is the session with every sample, ``keep`` marks the
    samples modeled (``session``), ``bad`` the stretches flagged or detected now, ``auto`` the detected ones (see
    ``A.detect``) and ``bad_used`` those left out here. Under a joint fit, ``surface`` is the session's as the fit
    had it, else its own now, and ``labels`` the map labels (a ``surface_labels`` record) its samples are modeled
    with, when the fit reads them; None under any other fit."""
    d = fit_dir(root, pid, fid)
    fit, meta = Fit.load(d), read_json(d / "meta.json")
    model = model_for(fit)
    params = meta["params"]
    i = _status(fit, aid)
    full = A.load_session(root, pid, aid, grade_window(params), run_speed(params))
    surface = labels = None
    if is_joint(model):  # as the fit had it, else as it is now
        surface = fit_surfaces(meta).get(aid) or A.get_activity(root, pid, aid)["surface"] or "road"
        labels = labels_for(root, pid, aid, params, surface)
        mark_surface(full, surface, labels)
    auto = A.detect(full)
    bad = A.all_spans(A.bad_spans(root, pid).get(aid, []), auto)
    used = fit_bad(meta, aid) if i is not None else bad
    s = prepare(A.drop_bad(full, used), params)
    if surface is not None:
        mark_surface(s, surface, labels)
    o = fit.options
    if i is not None:
        h = fit.h[i]
        w = float(fit.w[i])
    else:
        (h,) = baselines(model, fit.theta, [s], robust=o["robust"], f_scale=o["f_scale"], stride=o["stride"])
        w = 0.0
    pred = model.predict(fit.theta, h[s.seg], s)
    held = read_heldout(d)
    held = held[i] if held is not None and i is not None else None
    return {"session": s, "full": full, "keep": ~A.bad_mask(full.t, used), "bad": bad, "bad_used": used, "auto": auto,
            "model": model, "fit": fit, "meta": meta, "h": h, "weight": w, "in_fit": i is not None, "surface": surface,
            "labels": labels,
            "pred": pred, "heldout": held, "errors": errors(s, pred),
            "heldout_errors": errors(s, held) if held is not None else None}  # fmt: skip


def performance(root: Path, pid: str, fid: str) -> list[dict]:
    """Errors of every session of the fit's sport under the fit: its own sessions and every activity the
    selection rules admit. Out-of-sample baselines are fitted with the parameters held. The fit's own sessions
    leave out the stretches the fit did, the others those flagged or detected now (see ``session_under_fit``);
    ``n_bad`` counts those, ``auto`` lists the detected ones and ``bad_differs`` says they are not the ones the
    fit left out. Cached in perf.json, keyed by each raw file's size and mtime and the stretches left out."""
    d = fit_dir(root, pid, fid)
    fit, meta = Fit.load(d), read_json(d / "meta.json")
    params = meta["params"]
    rows = {r["id"]: r for r in A.list_activities(root, pid, sport=meta["sport"])}
    want = list(
        dict.fromkeys(fit.session_ids + [r["id"] for r in A.eligible(list(rows.values()), meta["sport"], "both")])
    )
    want = [a for a in want if a in rows]
    perf_path = d / "perf.json"
    try:
        cache = read_json(perf_path)
    except (NotFound, ValueError):
        cache = {}
    manual = A.bad_spans(root, pid)
    found = {a: flagged_now(root, pid, a, params, manual.get(a, [])) for a in want}
    now = {a: f[0] for a, f in found.items()}
    used = {a: fit_bad(meta, a) if _status(fit, a) is not None else now[a] for a in want}
    # no flags: the plain fingerprint, so caches made before flags existed still hold
    fps = {a: A.fingerprint(root, pid, a) + ([used[a]] if used[a] else []) for a in want}
    surfaces = {}
    if is_joint(fit.model_name):  # as the fit had them, else as they are now
        surfaces = {a: fit_surfaces(meta).get(a) or rows[a]["surface"] or "road" for a in want}
        fps = {a: fp + [surfaces[a]] for a, fp in fps.items()}
        if params.get("trail_delta"):  # and the map labels a trail run is modeled with now
            fps = {a: fp + [L.digest(labels_for(root, pid, a, params, surfaces[a]))] for a, fp in fps.items()}
    todo = [a for a in want if cache.get(a, {}).get("fp") != fps[a]]
    if todo:
        model = model_for(fit)
        held = read_heldout(d)
        sessions, skipped = load_sessions(root, pid, [rows[a] for a in todo], params, log=lambda m: None, bad=used,
                                          surfaces=surfaces)  # fmt: skip
        bad = {a for a, _ in skipped}
        todo = [a for a in todo if a not in bad]
        out_ids = [a for a in todo if _status(fit, a) is None]
        by_id = dict(zip(todo, sessions))
        hs = {}
        if out_ids:
            o = fit.options
            for a, h in zip(out_ids, baselines(model, fit.theta, [by_id[a] for a in out_ids], robust=o["robust"],
                                              f_scale=o["f_scale"], stride=o["stride"])):  # fmt: skip
                hs[a] = h
        for a in todo:
            s, i = by_id[a], _status(fit, a)
            h = fit.h[i] if i is not None else hs[a]
            rms, mean = errors(s, model.predict(fit.theta, h[s.seg], s))
            hrms = errors(s, held[i])[0] if held is not None and i is not None else None
            cache[a] = {"fp": fps[a], "rms": rms, "mean": mean, "rms_heldout": hrms, "baseline": session_baseline(h),
                        "in_fit": i is not None, "weight": float(fit.w[i]) if i is not None else 0.0}  # fmt: skip
        for a, reason in skipped:
            cache[a] = {"fp": fps[a], "error": reason}
        write_json(perf_path, cache)
    out = []
    for a in want:
        c = cache.get(a, {})
        if "error" in c:
            continue
        differs = _status(fit, a) is not None and now[a] != used[a]
        out.append({**{k: v for k, v in c.items() if k != "fp"}, "id": a, "row": rows[a], "auto": found[a][1],
                    "n_bad": len(now[a]), "bad_differs": differs})  # fmt: skip
    return out


# --- new activities -----------------------------------------------------------------------------------------


def forecasts_path(root: Path, pid: str) -> Path:
    return fits_dir(root, pid) / "forecasts.json"


def list_forecasts(root: Path, pid: str, sport: str | None = None) -> list[dict]:
    try:
        recs = read_json(forecasts_path(root, pid))
    except NotFound:
        return []
    out = [r for r in recs.values() if sport is None or r["sport"] == sport]
    return sorted(out, key=lambda r: r["date"] or "")


def baselines_on(d: Path, meta: dict, surface: str | None = None) -> tuple[list[datetime], list[float]]:
    """(dates, baselines) from a fit's baselines.json; a joint fit's of one surface's sessions when ``surface`` is
    given (trail baselines run higher, so the surfaces' trends differ)."""
    b = read_json(d / "baselines.json")
    rows = surface_rows(meta, b["ids"])
    keep = rows.get(surface, []) if surface and rows else range(len(b["ids"]))
    return [datetime.fromisoformat(b["dates"][i]) for i in keep], [b["h"][i] for i in keep]


def _trend_forecast(fit_d: Path, meta: dict, fit: Fit, when: datetime, surface=None) -> tuple[float, float]:
    """(mean, sd) of a new session's baseline from the trend of the fit's baselines (a joint fit's on the
    session's surface)."""
    from mikes_app.core.trend import fit_trend

    dates, h = baselines_on(fit_d, meta, surface)
    if len(dates) >= 3:
        try:
            m, v = fit_trend(dates, h).forecast(when)
            return m, float(np.sqrt(v))
        except (ValueError, FloatingPointError):
            pass
    typ = float(np.median(h)) if surface is not None and h else fit.h_typ
    return typ, float(np.std(h)) if len(h) > 1 else np.nan


def _fit_dates(d: Path) -> tuple[Path, dict, datetime | None]:
    """(dir, meta, start of the newest session) of a stored fit."""
    dates = read_json(d / "baselines.json")["dates"]
    return d, read_json(d / "meta.json"), max(map(datetime.fromisoformat, dates)) if dates else None


NO_ARRIVAL = {"forecasts": [], "refit": None, "grow": None}  # on_arrival of nothing


def on_arrival(root: Path, pid: str, aids, log=print) -> dict:
    """For new activities: under the current fit of each one's sport, fit the session's baseline with the
    parameters held and record the forecast error, before the session is used in any fit: modeled HR with the
    baseline the trend forecasts (the true forecast) and with the session's own fitted baseline. Only sessions
    after the fit's newest one are forecast; older ones, as from a backfill, get nothing. Returns
    {"forecasts": [record], "refit": {sport: fit request} for each sport that got a new session, "grow": {sport:
    the fit's name} for those of them that add the sessions to a fit made from ticked ones (``grow_request``)}. A
    refit is offered, never started."""
    out, refit, add = [], {}, {}
    rows = {r["id"]: r for r in A.list_activities(root, pid)}
    with _locked(fits_dir(root, pid) / ".forecasts.lock"):
        try:
            recs = read_json(forecasts_path(root, pid))
        except NotFound:
            recs = {}
        current = {}  # sport -> (fit dir, meta, start of the fit's newest session)
        loaded = {}  # fit dir -> (Fit, model), loaded only once a session needs them
        for aid in aids:
            r = rows.get(aid)
            if not r or not r["sport"] or aid in recs or r["exclude"] or r["flags"] or not r["start"]:
                continue
            if r["sport"] not in current:
                fid = get_current(root, pid, r["sport"])
                current[r["sport"]] = None if fid is None else _fit_dates(fit_dir(root, pid, fid))
            if current[r["sport"]] is None:
                continue
            d, meta, newest = current[r["sport"]]
            fid = meta["id"]
            if r["sport"] == "run" and meta["params"]["surface"] not in ("both", r["surface"]):
                continue
            if meta["params"].get("strap_only") and r["hr_source"] != "strap":
                continue
            when = datetime.fromisoformat(r["start"])
            if newest is not None and when <= newest:
                continue  # not after the fit's data, so its baseline trend would be hindsight, not a forecast
            try:
                if d not in loaded:
                    fit = Fit.load(d)
                    loaded[d] = (fit, model_for(fit))
                fit, model = loaded[d]
                if aid in fit.session_ids:
                    continue
                s = load_for(root, pid, aid, meta["params"], surface=r["surface"])
                o = fit.options
                (h,) = baselines(model, fit.theta, [s], robust=o["robust"], f_scale=o["f_scale"], stride=o["stride"])
                surface = surface_of(s) if is_joint(model) else None
                hm, hsd = _trend_forecast(d, meta, fit, when, surface)
                rms_f, mean_f = errors(s, model.predict(fit.theta, np.full(len(s.t), hm), s))
                rms_b, mean_b = errors(s, model.predict(fit.theta, h[s.seg], s))
            except (ValueError, NotFound) as e:
                log(f"no forecast for {aid}: {e}")
                continue
            hb = session_baseline(h)
            rec = {
                "id": aid,
                "sport": r["sport"],
                "date": r["start"],
                "fit_id": fid,
                "recorded": now_iso(),
                "baseline": hb,
                "baseline_forecast": hm,
                "baseline_sd": hsd,
                "z": (hb - hm) / hsd if hsd and np.isfinite(hsd) else None,
                "rms_forecast": rms_f,
                "mean_forecast": mean_f,
                "rms_fitted_baseline": rms_b,
                "mean_fitted_baseline": mean_b,
                **({"surface": surface} if surface else {}),  # whose trend forecast it, under a joint fit
            }
            recs[aid] = rec
            out.append(rec)
            if meta["params"]["ids"] is None:
                refit[r["sport"]] = refit_request(meta)
            elif no_grow(meta) is None:
                add.setdefault(r["sport"], []).append(aid)
        if out:
            write_json(forecasts_path(root, pid), recs)
    grow = {}
    for sport, ids in add.items():
        meta = current[sport][1]
        try:
            refit[sport], grow[sport] = grow_request(root, pid, meta, ids), meta["name"]
        except ValueError as e:  # an offer only: what arrived is kept whatever becomes of it
            log(f"no offer to add to fit {meta['id']}: {e}")
    return {"forecasts": out, "refit": refit or None, "grow": grow or None}


def _again(meta: dict, today: bool = True) -> dict:
    """A stored fit's request, to fit again: with what it lacks from before an option existed, set as the fit was
    made. ``today``: its window ends today, else where the request put it."""
    p = json.loads(json.dumps(meta["params"]))
    p.pop("replaces", None)
    if today:
        p["window"]["until"] = None
    p.setdefault("strap_only", False)  # fits from before the rule existed used every run
    # joint fits made before the choice existed: Road + trail meant the joint model then
    p.setdefault("separate_curves", is_joint((meta.get("model") or {}).get("name")))
    p.setdefault("trail_delta", False)  # joint fits from before the option: run-level surfaces, no delta_t
    return p


def refit_request(meta: dict) -> dict:
    """The fit request that refits a fit's newest window, warm-started from its parameters, with the fast
    jackknife band instead of the bootstrap."""
    p = _again(meta)
    # a refit is a new fit, so it takes the profile's grade window and speed source of the day
    p.update(start_from=meta["id"], n_boot=0, cv=False, compare=False, name=None, grade_half_m=None, speed=None)
    return p


def no_remake(meta: dict) -> str | None:
    """Why a stored fit cannot be made again in its place, or None when it can."""
    return None if meta.get("kind", "fit") == "fit" else "a rolling fit is made again as a whole, with Rolling fit"


def remake_request(meta: dict) -> dict:
    """The fit request that makes a stored fit again in its place (``replaces``): its own request (its sessions,
    ticked or by the selection rules; its window, ending where the request put it; options, checks, grade window and
    speed source), warm-started from its parameters. What has changed since comes in: flagged and detected
    stretches, map labels and, under the selection rules, the library."""
    if why := no_remake(meta):
        raise ValueError(f"“{meta['name']}” cannot be refitted in its place: {why}.")
    p = _again(meta, today=False)
    p.update(start_from=meta["id"], replaces=meta["id"], name=None)
    return p


def no_grow(meta: dict) -> str | None:
    """Why sessions cannot be added to a stored fit, or None when they can: only a fit made from ticked sessions
    has a list to add to."""
    if meta.get("kind", "fit") != "fit":
        return "a rolling fit is made again as a whole, with Rolling fit"
    if not meta["params"].get("ids"):
        return "it chooses its sessions by the selection rules, so Fit brings in new ones"
    return None


def grow_request(root: Path, pid: str, meta: dict, ids) -> dict:
    """The fit request that adds activities ``ids`` to a fit made from ticked sessions: the fit's own request
    (its window, options, checks, grade window and speed source) with the longer list, its window ending today,
    warm-started from its parameters and stored in its place (``replaces``), where it keeps a given name."""
    if why := no_grow(meta):
        raise ValueError(f"Sessions cannot be added to “{meta['name']}”: {why}.")
    p = _again(meta)
    new = [i for i in dict.fromkeys(map(str, ids)) if i not in p["ids"]]
    if not new:
        raise ValueError(f"“{meta['name']}” already has {'that session' if len(ids) == 1 else 'those sessions'}.")
    p["ids"] = [*p["ids"], *new]
    p.update(start_from=meta["id"], replaces=meta["id"], name=None)
    candidate_rows(root, pid, normalize_for(root, pid, p), None, window_end(None))  # each exists, of the fit's sport
    return p
