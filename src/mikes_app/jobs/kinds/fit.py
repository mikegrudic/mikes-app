"""Fit an HR model to a profile's sessions, cross-validate it, bootstrap it, and store it.

Params: a fit request as ``store.fits.normalize`` reads it: sport ("run" | "ride"), model ("builtin" or a file in
the data root's models/), ids (explicit activity ids, or null for the selection rules), surface (road | trail |
both, runs), separate_curves (both: the joint model, a grade curve per surface, instead of one curve), trail_delta
(with separate_curves: trail runs' map labels per sample and trail's offset delta_t), window {kind:
single | boxcar | exp, days, until: "YYYY-MM-DD" (inclusive, default today), from: "YYYY-MM-DD" (no session before
it is eligible; default none)}, robust, hourly (hour-long baseline segments), slow (false holds d = 0), cad_form,
threshold (rides: fit p_d, else it is 0), fit_p_d (runs: the same; fitted when the request leaves it out, as before
the option), tau_hr (the fast time constant depends on HR; rides: in place of tau_dn), grade_form (runs: hrmodel's
grade form, "quad" or "quad_linear"), n_boot (0: a jackknife ensemble instead), cv, compare (cross-validate the
fixed Strava, Garmin and flat curves too, with the fit's dynamics; runs), workers, start_from (a fit id to
warm-start from, single start), replaces (the id of a stored fit of the sport that the new one takes the place of,
keeping its id and, unless the request names it, a name it was given; a Stop that cuts a check short then keeps the
stored fit), name, strap_only (runs: only those with chest-strap HR; meta.json lists the runs it left out as
``strap_left_out``).

Events besides ``progress``: ``{"type": "stage", "stage": "fit" | "runs" | "cv" | "compare" | "ensemble", ...}``
and finally ``{"type": "fit", "fit_id": fid}``. Result: {"fit_id", "n_sessions", "heldout_rms"} or {"stopped": true}.

After the fit, each of its sessions is fitted alone (``run_fits``): its own gain, slow-stage gain and baseline,
with intervals from a block jackknife within the session, for the Sessions and Trends views.

The checks after the fit (cross-validation, the fixed-curve comparison, the bootstrap) are ``check_fit``, which
the rolling fit runs on its newest window too.
"""

import dataclasses
import os
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import timedelta

import numpy as np
from hrmodel.fit import (
    BLOCK_S,
    Ensemble,
    SessionPool,
    block_jackknife,
    bootstrap,
    cross_validate,
    fit,
    grade_curve_table,
    jackknife,
    scored,
)
from hrmodel.models import RunGapModel

from mikes_app.core import intervals as I
from mikes_app.core.curves import TABLE_GRADES, GradeCurve
from mikes_app.server.pace import STOPPED_M_PER_S
from mikes_app.store import fits as F
from mikes_app.store.fs import NotFound

MIN_DRAWS = 10  # a stopped bootstrap with fewer replicates falls back to the jackknife
BOOT_SEED = 0
COMPARE = (("strava", "Strava"), ("garmin", "Garmin"), ("flat", "Flat (no GAP)"))


def default_workers():
    return max(1, min(8, (os.cpu_count() or 2) // 2))


def job_workers(p) -> int:
    """Processes for a job's fits: the request's workers, else default_workers(), at most one per core (each
    worker runs on one thread)."""
    return max(1, min(int(p["workers"] or default_workers()), os.cpu_count() or 1))


def session_pool(p, sessions):
    """A context giving hrmodel's process pool over ``sessions``, for every fit, cross-validation and bootstrap
    of the job on that list; None when the job runs on one process."""
    n = job_workers(p)
    return SessionPool(sessions, n) if n > 1 else nullcontext()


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
    if F.is_joint(model):  # a surface with no runs leaves its curve undetermined: held where it starts
        kw["fix"] = {**kw["fix"], **model.absent(sessions)}
    return model, kw, sessions, w, at, skipped, F.bad_used(sessions), F.strap_left_out(root, pid, p, since, at)


def cv_summary(err):
    return {"rms": float(np.sqrt(np.mean(err**2))), "median_abs": float(np.median(np.abs(err)))}


def groups(model, sessions):
    """Each session's surface, for a joint fit's per-surface results; None for any other model."""
    return [F.surface_of(s) for s in sessions] if F.is_joint(model) else None


def cv_by_surface(sessions, preds, grp) -> dict | None:
    """``cv_summary`` of each surface's held-out errors (joint fits)."""
    if grp is None:
        return None
    out = {}
    for g in F.SURFACES:
        e = [scored(s, p) for s, p, x in zip(sessions, preds, grp) if x == g]
        if e:
            out[g] = cv_summary(np.concatenate(e))
    return out


def grade_table(model, ens, sessions, w, surface=None) -> dict:
    """hrmodel's grade table over TABLE_GRADES, counting every sample that is not stopped as moving, so that grades
    hiked slowly reach the support."""
    return grade_curve_table(model, ens, sessions, w, grades=TABLE_GRADES, min_speed=STOPPED_M_PER_S, surface=surface)


def flat(grade_pct):
    """No grade adjustment. Module-level so that a model using it pickles into worker processes."""
    return np.ones_like(grade_pct)


def fixed_curve_model(name, tau_hr=False):
    return RunGapModel(curve=flat if name == "flat" else GradeCurve.load(name), tau_hr=tau_hr)


@dataclass
class Checks:
    """What the checks after a fit found. held: cross-validated modeled HR per session (None: not run); cv:
    {"rms", "median_abs"} of the held-out errors, and by_surface the same per surface (joint fits); comparison:
    the fitted curve's and the fixed curves' held-out errors (with "by_surface" under a joint fit); ensemble: the
    bootstrap, else the jackknife; not_run: the checks the request asked for that Stop cut short ("cv",
    "compare", "bootstrap")."""

    held: list | None
    cv: dict | None
    comparison: list
    ensemble: Ensemble
    not_run: list
    by_surface: dict | None = None

    def heldout(self, k):
        return self.cv[k] if self.cv else None

    def not_run_meta(self) -> dict:
        """meta.json's ``checks_not_run``, present only when Stop cut a check short."""
        return {"checks_not_run": self.not_run} if self.not_run else {}

    def save(self, d, model, sessions, w):
        """heldout.npz and, for a model with a grade factor, curve.npz from the ensemble; for a joint fit, each
        surface's curve over its own runs (``F.curve_file``) and h_typ_by.npz."""
        if self.held is not None:
            F.save_heldout(d, self.held)
        if not hasattr(model, "grade_factor"):
            return
        if not F.is_joint(model):
            np.savez(d / "curve.npz", **grade_table(model, self.ensemble, sessions, w))
            return
        # each surface's curve over the samples on it, a trail run's road stretches counting for road
        for g in F.SURFACES:
            if any(np.any((s.channels["trail"] > 0.5) == (g == "trail")) for s in sessions):
                np.savez(d / F.curve_file(g), **grade_table(model, self.ensemble, sessions, w, surface=g))
        F.save_h_typ_by(d, self.ensemble)


def check_fit(ctx, p, model, kw, sessions, w, fitted, span=(0.2, 0.95), pool=None) -> Checks:
    """Cross-validation, the comparison with the fixed grade curves and the bootstrap of a fit, as the request
    ``p`` asks (cv, compare, n_boot), on the fit's sessions with positive weight ``sessions`` and their weights
    ``w``, in the fit's order, run on ``pool`` (``session_pool`` of ``sessions``; None: serially). ``fitted``
    may be loaded from disk: the jackknife needs the fit's Jacobian, so a loaded fit falls back to the ensemble
    stored with it. A Stop skips what has not started (an interrupted bootstrap keeps its replicates once it has
    MIN_DRAWS). Progress fractions run over ``span``."""
    lo, hi = span

    def emit(x, message):
        ctx.emit({"type": "progress", "fraction": lo + (hi - lo) * (x - 0.2) / 0.75, "message": message})

    n = len(sessions)
    grp = groups(model, sessions)
    want_cv = p["cv"] and n >= 3
    want_compare = want_cv and p["compare"] and p["sport"] == "run" and model.name in ("run_gap", F.JOINT)
    held, cv, by_surface, comparison, not_run = None, None, None, [], []
    loss = dict(robust=kw["robust"], f_scale=kw["f_scale"], stride=kw["stride"], executor=pool)

    def by(preds):
        b = cv_by_surface(sessions, preds, grp)
        return {"by_surface": b} if b else {}

    if want_cv and not ctx.should_stop():
        emit(0.2, "cross-validating")
        err, held = cross_validate(model, sessions, w, fix=kw["fix"], **loss)
        cv = cv_summary(err)
        by_surface = cv_by_surface(sessions, held, grp)
        comparison.append({"curve": "personal", "label": f"Fitted ({model.name})", **cv, **by(held)})
        ctx.emit({"type": "stage", "stage": "cv", **cv})
        if want_compare:
            # a fixed curve's model reads no surface, so it holds no curve parameter either
            fix = {k: v for k, v in kw["fix"].items() if k in RunGapModel().names[:5]}
            for k, (name, label) in enumerate(COMPARE):
                if ctx.should_stop():
                    break
                emit(0.3 + 0.1 * k, f"cross-validating {label}")
                fixed = fixed_curve_model(name, getattr(model, "tau_hr", False))
                e, pr = cross_validate(fixed, sessions, w, fix=fix, **loss)
                comparison.append({"curve": name, "label": label, **cv_summary(e), **by(pr)})
            ctx.emit({"type": "stage", "stage": "compare", "comparison": comparison})
    if want_cv and cv is None:
        not_run.append("cv")
    if want_compare and len(comparison) < 1 + len(COMPARE):
        not_run.append("compare")

    nb = p["n_boot"] if not ctx.should_stop() else 0
    ens = None
    if nb:

        def prog(k):
            if k % max(1, nb // 50) == 0 or k == nb:
                emit(0.6 + 0.35 * k / nb, f"bootstrap {k} of {nb}")
            return ctx.should_stop()

        # sessions are already the ones with weight; fitted.index may point into a longer list (a rolling window)
        own = dataclasses.replace(fitted, index=None)
        ens = bootstrap(model, sessions, own, n=nb, seed=BOOT_SEED, progress=prog, groups=grp, executor=pool)
        if len(ens.draws) < min(MIN_DRAWS, nb):
            ens = None
    if p["n_boot"] and (ens is None or len(ens.draws) < p["n_boot"]):
        not_run.append("bootstrap")
    if ens is None:
        ens = jackknife(fitted, groups=grp) if fitted._sol is not None else fitted.ensemble
    ctx.emit({"type": "stage", "stage": "ensemble", "method": ens.method, "n_draws": len(ens.draws)})
    return Checks(held, cv, comparison, ens, not_run, by_surface)


def run_fits(ctx, model, kw, sessions, fitted) -> dict | None:
    """Each session fitted alone: its baseline and ``F.own_free`` (the gain and the slow-stage gain) free, every
    other parameter held at the fit's. As ``F.write_own`` stores it, with "pred" the sessions' modeled HR. A
    quantity's interval is the block jackknife's (``core.intervals``). A session with less measured heart rate
    than F.OWN_MIN_BLOCKS blocks is left out: it determines neither its parameters nor their spread. None for a
    model with neither parameter free in the fit, and on a Stop."""
    free = F.own_free(fitted)
    if not free:
        return None
    base = dict(zip(fitted.names, map(float, fitted.theta)))
    held = {n: v for n, v in base.items() if n not in free}
    start = {n: base[n] for n in free}
    loss = {k: kw[k] for k in ("robust", "f_scale", "stride")}
    joint = F.is_joint(model)
    out, preds = {}, []
    for s in sessions:
        if ctx.should_stop():
            return None
        if np.sum(s.dt[np.isfinite(s.hr)]) < F.OWN_MIN_BLOCKS * BLOCK_S:
            continue
        f = fit(model, [s], fix=held, start=start, multistart=False, **loss)
        surface = (F.surface_of(s),) if joint else ()
        jf = [fitted.names.index(n) for n in free]

        def q(theta, h, jf=jf, surface=surface):
            der = model.derived(theta, h, *surface) if hasattr(model, "derived") else {}
            return np.array([*theta[jf], h, *der.values()], float)

        keys = [*free, "h", *(model.derived(f.theta, 100.0, *surface) if hasattr(model, "derived") else {})]
        values = q(f.theta, float(np.mean(f.h[0])))
        try:
            sd, bands = I.intervals(block_jackknife(f), q)
        except ValueError:  # its heart rate all in one block
            sd, bands = np.full(len(keys), np.nan), {}
        quantities = {}
        for j, key in enumerate(keys):
            # a derived quantity the session's own parameters move (rounding alone moves the others)
            if key in free or key == "h" or sd[j] > 1e-9 * max(1.0, abs(values[j])):
                band = {f"{side}{lv}": float(b[i][j]) for lv, b in bands.items() for i, side in enumerate(("lo", "hi"))}
                quantities[key] = {
                    "value": float(values[j]),
                    "sd": float(sd[j]) if np.isfinite(sd[j]) else None,
                    **band,
                }
        out[s.id] = {
            "theta": {n: float(f.theta[j]) for n, j in zip(free, jf)},
            "h": [float(x) for x in f.h[0]],
            "rms": float(f.rms[0]),
            "quantities": quantities,
        }
        preds.append(f.pred[0])
    return {"free": free, "block_s": BLOCK_S, "sessions": out, "pred": preds}


def kept_name(root, pid, fid) -> str | None:
    """The name a stored fit was given (None: its automatic one, or the fit is gone), read as late as possible so
    that a rename made while its replacement was fitted holds."""
    try:
        return F.given_name(F.read_meta(root, pid, fid))
    except NotFound:
        return None


def run(ctx):
    p = F.normalize_for(ctx.data_root, ctx.pid, ctx.params)
    root, pid = ctx.data_root, ctx.pid
    replaces = p.pop("replaces", None)  # not part of the fit's own request, which is stored with it
    if replaces:
        old = F.read_meta(root, pid, replaces)
        if old["sport"] != p["sport"] or old.get("kind", "fit") != "fit":
            raise ValueError(f"fit {replaces} is not a {p['sport']} fit that a fit can take the place of")
    model, kw, sessions, w, at, skipped, bad, strap_out = select(ctx, p)
    n = len(sessions)
    until = (at - timedelta(days=1)).date().isoformat()
    ctx.log(f"{n} sessions, model {model.name} v{model.version}, {p['window']}")

    start = None
    if p["start_from"]:
        prev = F.load_fit(root, pid, p["start_from"])
        if prev.model_name == model.name:  # a value outside the bounds (p_d held at 0) starts at x0 instead
            bounds = {q.name: (q.lo, q.hi) for q in model.params}
            start = {n: v for n, v in zip(prev.names, prev.theta) if n in bounds and bounds[n][0] <= v <= bounds[n][1]}
    ctx.emit({"type": "progress", "fraction": 0.05, "message": f"fitting {n} sessions"})
    with session_pool(p, sessions) as pool:
        fitted = fit(model, sessions, w, start=start, multistart=start is None, executor=pool, **kw)
        if hasattr(model, "source_path"):
            fitted.options["model_path"] = model.source_path
        ctx.emit({"type": "stage", "stage": "fit", "theta": fitted.theta, "names": list(fitted.names),
                  "derived": fitted.derived, "cost": fitted.cost})  # fmt: skip
        if ctx.should_stop():
            return {"stopped": True}
        ctx.emit({"type": "progress", "fraction": 0.15, "message": f"fitting each of the {n} sessions alone"})
        own = run_fits(ctx, model, kw, sessions, fitted)
        ctx.emit({"type": "stage", "stage": "runs", "n": len(own["sessions"]) if own else 0})
        checks = check_fit(ctx, p, model, kw, sessions, w, fitted, pool=pool)
        if own is None and F.own_free(fitted):
            checks.not_run.append("runs")
    fitted.ensemble = ens = checks.ensemble
    if replaces and checks.not_run:
        ctx.log("stopped before the checks finished: the stored fit is kept")
        return {"stopped": True}

    fid, d = (replaces, F.staging_dir(root, pid)) if replaces else F.new_fit_dir(root, pid)
    fitted.save(d)
    F.write_baselines(d, fitted.session_ids, fitted.dates, fitted.h)
    checks.save(d, model, sessions, w)
    if own is not None:
        F.write_own(d, own)
    meta = F.write_meta(
        d,
        {
            "id": fid,
            "sport": p["sport"],
            "kind": "fit",
            "name": p["name"] or (replaces and kept_name(root, pid, replaces)) or F.auto_name(p, until, "fit"),
            "window": {**p["window"], "until": until},
            "surface": p["surface"],
            "heldout_rms": checks.heldout("rms"),
            "heldout_median_abs": checks.heldout("median_abs"),
            **({"heldout_by_surface": checks.by_surface} if checks.by_surface else {}),
            "comparison": checks.comparison,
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
            **({"surfaces": {s.id: F.surface_of(s) for s in sessions}} if F.is_joint(model) else {}),
            **({"labels": F.labels_used(sessions)} if p.get("trail_delta") else {}),
            **checks.not_run_meta(),
        },
    )
    if replaces:
        F.replace_fit(root, pid, fid, d)
    if F.get_current(root, pid, p["sport"]) is None:
        F.set_current(root, pid, p["sport"], fid)
    ctx.emit({"type": "progress", "fraction": 1.0, "message": "saved"})
    ctx.emit({"type": "fit", "fit_id": fid})
    return {"fit_id": fid, "n_sessions": n, "heldout_rms": meta["heldout_rms"]}
