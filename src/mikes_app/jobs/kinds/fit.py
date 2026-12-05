"""Fit an HR model to a profile's sessions, cross-validate it, bootstrap it, and store it.

Params: a fit request as ``store.fits.normalize`` reads it: sport ("run" | "ride"), model ("builtin" or a file
in the data root's models/), ids (explicit activity ids, or null for the selection rules), surface (road |
trail | both, runs), window {kind: single | boxcar | exp, days, until: "YYYY-MM-DD" (inclusive, default
today), from: "YYYY-MM-DD" (no session before it is eligible; default none)}, robust, hourly (hour-long baseline segments), slow (false holds d = 0), cad_form, threshold (rides),
n_boot (0: a jackknife ensemble instead), cv, compare (cross-validate the fixed Strava, Garmin and flat
curves too; runs), workers, start_from (a fit id to warm-start from, single start), name, strap_only (runs: only
those with chest-strap HR; meta.json lists the runs it left out as ``strap_left_out``).

Events besides ``progress``: ``{"type": "stage", "stage": "fit" | "cv" | "compare" | "ensemble", ...}`` and
finally ``{"type": "fit", "fit_id": fid}``. Result: {"fit_id", "n_sessions", "heldout_rms"} or {"stopped": true}.
"""

import os
from datetime import timedelta

import numpy as np
from hrmodel.fit import bootstrap, cross_validate, fit, grade_curve_table, jackknife
from hrmodel.models import RunGapModel

from mikes_app.core.curves import GradeCurve
from mikes_app.store import fits as F
from mikes_app.store.profiles import get_settings

MIN_DRAWS = 10  # a stopped bootstrap with fewer replicates falls back to the jackknife
COMPARE = (("strava", "Strava"), ("garmin", "Garmin"), ("flat", "Flat (no GAP)"))


def default_workers():
    return max(1, min(8, (os.cpu_count() or 2) // 2))


def window_label(p, until):
    w = p["window"]
    days = f"{w['days']:g}"
    what = {"single": "all sessions", "boxcar": f"{days}-day window", "exp": f"exp. window, τ = {days} d"}[w["kind"]]
    surface = f" {p['surface']}" if p["sport"] == "run" and p["surface"] != "both" else ""
    return f"{p['sport'].capitalize()}{surface}, {what} to {until}"


def select(ctx, p):
    """Model, fit options, the sessions with positive weight and their weights, the window's end, the sessions
    skipped, the flagged stretches the sessions were loaded without, and the runs the strap-only rule left out."""
    root, pid = ctx.data_root, ctx.pid
    model = F.build_model(root, p)
    kw = F.fit_kwargs(model, p)
    at = F.window_end(p["window"]["until"])
    since = F.eligible_since(p["window"], at)
    rows = F.candidate_rows(root, pid, p, since, at)
    ctx.emit({"type": "progress", "fraction": 0.01, "message": f"loading {len(rows)} sessions"})
    sessions, skipped = F.load_sessions(root, pid, rows, p, log=ctx.log)
    w = F.window_weights([s.start for s in sessions], p["window"], at) if sessions else np.zeros(0)
    sessions = [s for s, wi in zip(sessions, w) if wi > 0]
    w = w[w > 0]
    if len(sessions) < 2:
        raise ValueError(f"{len(sessions)} session(s) in the window; a fit needs at least two")
    return model, kw, sessions, w, at, skipped, F.bad_used(sessions), F.strap_left_out(root, pid, p, since, at)


def cv_summary(err):
    return {"rms": float(np.sqrt(np.mean(err**2))), "median_abs": float(np.median(np.abs(err)))}


def fixed_curve_model(name):
    if name == "flat":
        return RunGapModel(curve=lambda g: np.ones_like(g))
    return RunGapModel(curve=GradeCurve.load(name))


def run(ctx):
    p = F.normalize(ctx.params, get_settings(ctx.data_root, ctx.pid))
    root, pid = ctx.data_root, ctx.pid
    model, kw, sessions, w, at, skipped, bad, strap_out = select(ctx, p)
    n = len(sessions)
    until = (at - timedelta(days=1)).date().isoformat()
    ctx.log(f"{n} sessions, model {model.name} v{model.version}, {p['window']}")

    start = None
    if p["start_from"]:
        prev = F.load_fit(root, pid, p["start_from"])
        if prev.model_name == model.name:
            start = dict(zip(prev.names, prev.theta))
    ctx.emit({"type": "progress", "fraction": 0.05, "message": f"fitting {n} sessions"})
    fitted = fit(model, sessions, w, start=start, multistart=start is None, **kw)
    if hasattr(model, "source_path"):
        fitted.options["model_path"] = model.source_path
    ctx.emit({"type": "stage", "stage": "fit", "theta": fitted.theta, "names": list(fitted.names),
              "derived": fitted.derived, "cost": fitted.cost})  # fmt: skip
    if ctx.should_stop():
        return {"stopped": True}

    held, cv, comparison = None, None, []
    loss = dict(robust=kw["robust"], f_scale=kw["f_scale"], stride=kw["stride"])
    if p["cv"] and n >= 3:
        ctx.emit({"type": "progress", "fraction": 0.2, "message": "cross-validating"})
        err, held = cross_validate(model, sessions, w, fix=kw["fix"], **loss)
        cv = cv_summary(err)
        comparison.append({"curve": "personal", "label": f"Fitted ({model.name})", **cv})
        ctx.emit({"type": "stage", "stage": "cv", **cv})
        if p["compare"] and p["sport"] == "run" and model.name == "run_gap":
            for k, (name, label) in enumerate(COMPARE):
                if ctx.should_stop():
                    break
                ctx.emit({"type": "progress", "fraction": 0.3 + 0.1 * k, "message": f"cross-validating {label}"})
                e, _ = cross_validate(fixed_curve_model(name), sessions, w, fix=kw["fix"], **loss)
                comparison.append({"curve": name, "label": label, **cv_summary(e)})
            ctx.emit({"type": "stage", "stage": "compare", "comparison": comparison})

    nb = p["n_boot"] if not ctx.should_stop() else 0
    ens = None
    if nb:

        def prog(k):
            if k % max(1, nb // 50) == 0 or k == nb:
                ctx.emit({"type": "progress", "fraction": 0.6 + 0.35 * k / nb, "message": f"bootstrap {k} of {nb}"})
            return ctx.should_stop()

        workers = int(p["workers"] or default_workers())
        ens = bootstrap(model, sessions, fitted, n=nb, seed=0, workers=min(workers, nb), progress=prog)
        if len(ens.draws) < min(MIN_DRAWS, nb):
            ens = None
    if ens is None:
        ens = jackknife(fitted)
    fitted.ensemble = ens
    ctx.emit({"type": "stage", "stage": "ensemble", "method": ens.method, "n_draws": len(ens.draws)})

    fid, d = F.new_fit_dir(root, pid)
    fitted.save(d)
    F.write_baselines(d, fitted.session_ids, fitted.dates, fitted.h)
    if held is not None:
        F.save_heldout(d, held)
    if hasattr(model, "grade_factor"):
        tab = grade_curve_table(model, ens, sessions, w)
        np.savez(d / "curve.npz", **tab)
    meta = F.write_meta(
        d,
        {
            "sport": p["sport"],
            "kind": "fit",
            "name": p["name"] or window_label(p, until),
            "window": {**p["window"], "until": until},
            "surface": p["surface"],
            "heldout_rms": cv["rms"] if cv else None,
            "heldout_median_abs": cv["median_abs"] if cv else None,
            "comparison": comparison,
            "model": {"id": p["model"], "name": model.name, "version": model.version},
            "params": p,
            "n_sessions": n,
            "ess": fitted.ess,
            "first": fitted.dates[0].isoformat(),
            "last": fitted.dates[-1].isoformat(),
            "estimator": ens.method,
            "n_draws": len(ens.draws),
            "skipped": [{"id": a, "reason": r} for a, r in skipped],
            "bad": bad,
            "strap_left_out": strap_out,
        },
    )
    if F.get_current(root, pid, p["sport"]) is None:
        F.set_current(root, pid, p["sport"], fid)
    ctx.emit({"type": "progress", "fraction": 1.0, "message": "saved"})
    ctx.emit({"type": "fit", "fit_id": fid})
    return {"fit_id": fid, "n_sessions": n, "heldout_rms": meta["heldout_rms"]}
