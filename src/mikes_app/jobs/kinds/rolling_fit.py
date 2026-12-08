"""The same fit on a grid of window end dates, one event per window, stored as a fit of the newest window.

Params: a fit request (see ``jobs/kinds/fit.py``) whose window is boxcar or exp, plus ``grid`` {"from", "to":
"YYYY-MM-DD", "step_days": 7}. "to" defaults to the window's until (today); "from" to the window's from, else one
window length after the first session. Each window weights whatever sessions its kernel covers, even before "from".

Each window is fitted from the previous one's parameters (newest first, multistart only at the newest), and its
bands come from the linearized jackknife: the parameters' as the draws' percentiles, the derived quantities' by the
delta method, centred on the window's estimate (``core/intervals.py``). Results are cached in
``profiles/<pid>/cache/rolling/<key>/`` with the key a hash of the model, the fit options, the grade window, the
speed source and the (activity, file size, mtime, flagged and detected stretches, surface under a joint fit, map
labels under trail_delta, weight) of every session with weight, so a repeat recomputes nothing and a new session, a
changed flag or new labels recompute only the windows they fall in. The bands are computed from the cached ensembles
on every run, so a repeat also refreshes them. A joint fit's windows report per surface, the time-matched trail
offset among them (``I.derived_values``, ``core.offset``); a window with runs of one surface only holds the other's
curve.

The newest window then gets a regular fit's checks (``fit.check_fit``: cross-validation, the fixed-curve
comparison, the bootstrap), so the stored fit is what a regular fit through the same day would store, with no
From date: a rolling fit's From is its first window end, and each window's kernel reaches before it. The checks are
cached beside the newest window, keyed by that window and the checks asked for; a Stop leaves them out (listed in
meta.json's ``checks_not_run``) and the series stands.

Events besides ``progress``: ``{"type": "window", "date", "ess", "n_sessions", "theta", "names", "derived",
"h_typ", "cost", "bands": {"68": {...}, "95": {...}} | null, "cached"}`` per window, newest first, and finally
``{"type": "fit", "fit_id"}``. Result: {"fit_id", "n_windows", "n_computed"}.
"""

import hashlib
import json
import os
import shutil
from datetime import date, datetime, timedelta

import numpy as np
from hrmodel.fit import Ensemble, Fit, baselines, fit, jackknife, kernel_weights

from mikes_app.core import intervals as I
from mikes_app.core import offset as O
from mikes_app.jobs.kinds.fit import BOOT_SEED, Checks, check_fit, job_workers, session_pool
from mikes_app.server.jsonutil import to_jsonable
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json, write_json

MIN_ESS = 10.0  # no band from fewer effective sessions
MAX_WINDOWS = 400
LEVELS = (68, 95)
CHECKS_VERSION = 1  # bump when what check_fit computes changes, so cached checks are redone


def grid_dates(p, first: date, grid: dict) -> list[date]:
    """End dates, newest first, every step_days back from "to" while not before "from"."""
    step = float(grid.get("step_days") or 7)
    if step <= 0:
        raise ValueError("step_days must be positive")
    to = (F.window_end(grid.get("to") or p["window"]["until"]) - timedelta(days=1)).date()
    lo = date.fromisoformat(grid["from"]) if grid.get("from") else first + timedelta(days=round(p["window"]["days"]))
    out = []
    k = 0
    while (d := to - timedelta(days=round(k * step))) >= lo and len(out) < MAX_WINDOWS:
        out.append(d)
        k += 1
    return out or [to]


def model_key(model) -> dict:
    key = {"name": model.name, "version": model.version, "options": getattr(model, "options", {})}
    if hasattr(model, "source_path"):
        with open(model.source_path, "rb") as fh:
            key["source"] = hashlib.sha256(fh.read()).hexdigest()
    return key


class TrailOnly:
    """A joint model's derived quantities on trail, keyed as its trail ones, for a window whose runs are all trail:
    its road curve is held there, not fitted."""

    def __init__(self, model):
        self.model = model

    def derived(self, theta, h_typ):
        return {f"{k}_trail": v for k, v in self.model.derived(theta, h_typ, "trail").items()}


def bands(model, ens, ess, offset=None):
    """68 and 95 % bands of the parameters and derived quantities, where the ensemble supports them."""
    if ens is None or ess < MIN_ESS:
        return None
    der = I.derived_intervals(model, ens, LEVELS, offset) if hasattr(model, "derived") else {}
    out = {}
    for level in LEVELS:
        try:
            lo, hi = ens.band(ens.draws, level / 100)
        except ValueError:
            continue
        d = {k: list(b[level]) for k, (_, b) in der.items()}
        out[str(level)] = {"theta_lo": lo, "theta_hi": hi, "derived": d}
    return out or None


def save_checks(d, c: Checks) -> None:
    """The checks of a newest window, complete ones only, into the rolling cache (written whole or not at all)."""
    tmp = d.with_name(d.name + f".{os.getpid()}.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    e = c.ensemble
    write_json(tmp / "checks.json", {"cv": c.cv, "comparison": c.comparison, "method": e.method,
                                     "n_sessions": e.n_sessions, "names": list(e.names),
                                     "by_surface": c.by_surface})  # fmt: skip
    np.savez(tmp / "ensemble.npz", theta_hat=e.theta_hat, draws=e.draws, h_typ_hat=e.h_typ_hat, h_typ=e.h_typ)
    F.save_h_typ_by(tmp, e)
    if c.held is not None:
        F.save_heldout(tmp, c.held)
    try:
        os.replace(tmp, d)
    except OSError:  # another run stored them first
        shutil.rmtree(tmp, ignore_errors=True)


def load_checks(d) -> Checks | None:
    if not (d / "checks.json").is_file():
        return None
    c = read_json(d / "checks.json")
    with np.load(d / "ensemble.npz") as z:
        e = Ensemble(z["theta_hat"], z["draws"], tuple(c["names"]), c["method"], c["n_sessions"],
                     float(z["h_typ_hat"]), z["h_typ"])  # fmt: skip
    F.load_h_typ_by(d, e)
    return Checks(F.read_heldout(d), c["cv"], c["comparison"], e, [], c.get("by_surface"))


def run(ctx):
    p = F.normalize_for(ctx.data_root, ctx.pid, ctx.params)
    if p["window"]["kind"] == "single":
        raise ValueError("a rolling fit needs a boxcar or exponential window")
    root, pid = ctx.data_root, ctx.pid
    model = F.build_model(root, p)
    kw = F.fit_kwargs(model, p)
    grid = dict(ctx.params.get("grid") or {})
    # From on a rolling fit is the first window end; each window's kernel may still reach before it
    if p["window"]["from"] and not grid.get("from"):
        grid["from"] = p["window"]["from"]
    end = F.window_end(grid.get("to") or p["window"]["until"])
    rows = F.candidate_rows(root, pid, p, None, end)
    if not rows:
        raise ValueError("no sessions to fit")
    first = date.fromisoformat(rows[0]["start"][:10])
    dates_grid = grid_dates(p, first, grid)
    span_start = F.window_span(p["window"], F.window_end(dates_grid[-1].isoformat()))
    rows = [r for r in rows if datetime.fromisoformat(r["start"]) >= span_start]
    strap_out = F.strap_left_out(root, pid, p, span_start, end)
    ctx.emit({"type": "progress", "fraction": 0.01, "message": f"loading {len(rows)} sessions"})
    sessions, skipped = F.load_sessions(root, pid, rows, p, log=ctx.log)
    if not sessions:
        raise ValueError("no sessions could be loaded")
    dates = [s.start for s in sessions]
    # a session without flags keeps the key it had before flags existed
    fps = [A.fingerprint(root, pid, s.id) + ([s.flagged] if s.flagged else []) for s in sessions]
    joint = F.is_joint(model)
    surface = {s.id: F.surface_of(s) for s in sessions}
    if joint:
        fps = [fp + [surface[s.id]] for fp, s in zip(fps, sessions)]
    if p.get("trail_delta"):  # a trail run's map labels too, so a window is refitted when they change
        fps = [fp + [s.labels_digest] for fp, s in zip(fps, sessions)]
    base_key = {"model": model_key(model), "fit": kw, "hourly": p["hourly"], "grade_half_m": p["grade_half_m"]}
    if p["speed"] not in (None, F.LEGACY_SPEED):
        base_key["speed"] = p["speed"]  # absent for the watch's speed, so caches made before the choice still hit
    cache_root = A.cache_dir(root, pid) / "rolling"
    loss = dict(robust=kw["robust"], f_scale=kw["f_scale"], stride=kw["stride"])

    entries, newest, newest_w, newest_dir, newest_kw, prev, first_fit = [], None, None, None, None, None, None
    n_computed = 0
    for k, gd in enumerate(dates_grid):
        if ctx.should_stop():
            break
        at = F.window_end(gd.isoformat())
        w = kernel_weights(dates, at, p["window"]["kind"], p["window"]["days"])
        if not np.any(w > 0):
            continue
        sig = [fp + [round(float(wi), 12)] for fp, wi in zip(fps, w) if wi > 0]
        key = hashlib.sha256(json.dumps({**base_key, "sessions": sig}, sort_keys=True).encode()).hexdigest()[:32]
        cdir = cache_root / key
        cached = (cdir / "result.json").is_file()
        wkw = kw
        if joint:  # a surface without runs in the window: its curve held
            wkw = {**kw, "fix": {**kw["fix"], **model.absent([s for s, wi in zip(sessions, w) if wi > 0])}}
        if cached:
            f = Fit.load(cdir)
            F.load_h_typ_by(cdir, f.ensemble)
        else:
            if prev is None:  # the newest window: multistart
                f = first_fit = fit(model, sessions, w, workers=job_workers(p), **wkw)
            else:
                starts = [prev] + ([first_fit] if first_fit is not None and first_fit is not prev else [])
                f = min(
                    (
                        fit(model, sessions, w, start=dict(zip(s.names, s.theta)), multistart=False, **wkw)
                        for s in starts
                    ),
                    key=lambda c: c.cost,
                )
                first_fit = first_fit or f
            if hasattr(model, "source_path"):
                f.options["model_path"] = model.source_path
            if f.n_sessions >= 2:
                f.ensemble = jackknife(f, groups=[surface[a] for a in f.session_ids] if joint else None)
            f.pred = None
            cdir.mkdir(parents=True, exist_ok=True)
            if f.ensemble is not None:
                F.save_h_typ_by(cdir, f.ensemble)
            f.save(cdir)  # result.json marks the window cached, so last
            n_computed += 1
        if newest is None:
            newest, newest_w, newest_dir, newest_kw = f, w, cdir, wkw
        prev = f
        off, wmodel, own = None, model, f.derived
        if joint and I.by_surface(model, f.ensemble):
            off = O.of_fit(f, surface, n_boot=O.N_BOOT if f.ess >= MIN_ESS else 0)
        elif joint and {surface[a] for a in f.session_ids} == {"trail"}:
            wmodel = TrailOnly(model)
            own = wmodel.derived(f.theta, f.h_typ)
        ev = {
            "type": "window",
            "date": gd.isoformat(),
            "ess": f.ess,
            "n_sessions": f.n_sessions,
            "names": list(f.names),
            "theta": f.theta,
            "derived": I.derived_values(wmodel, f.ensemble, own, off),
            "h_typ": f.h_typ,
            "cost": f.cost,
            "bands": bands(wmodel, f.ensemble, f.ess, off),
            "cached": cached,
        }
        entries.append(to_jsonable(ev))
        ctx.emit(ev)
        ctx.emit({"type": "progress", "fraction": 0.05 + 0.4 * (k + 1) / len(dates_grid),
                  "message": f"window {k + 1} of {len(dates_grid)}"})  # fmt: skip
    if newest is None:
        raise ValueError("no window has any session in it")

    # the newest window's checks, on its sessions with weight in their order, as a regular fit has them
    act = [s for s, wi in zip(sessions, newest_w) if wi > 0]
    act_w = newest_w[newest_w > 0]
    checks = None
    if len(act) >= 2:
        ask = {"cv": p["cv"], "compare": p["compare"], "n_boot": p["n_boot"], "seed": BOOT_SEED, "v": CHECKS_VERSION}
        cached = newest_dir / ("checks-" + hashlib.sha256(json.dumps(ask, sort_keys=True).encode()).hexdigest()[:16])
        checks = load_checks(cached)
        if checks is None:
            with session_pool(p, act) as pool:
                checks = check_fit(ctx, p, model, newest_kw, act, act_w, newest, span=(0.45, 0.93), pool=pool)
            if not checks.not_run:
                save_checks(cached, checks)
        newest.ensemble = checks.ensemble

    ctx.emit({"type": "progress", "fraction": 0.95, "message": "baselines under the newest parameters"})
    hs = baselines(model, newest.theta, sessions, **loss)
    fid, d = F.new_fit_dir(root, pid)
    newest.save(d)
    F.write_baselines(d, [s.id for s in sessions], dates, hs)
    if checks is not None:
        checks.save(d, model, act, act_w)
    write_json(d / "rolling.json", {"windows": entries[::-1], "bands_version": I.BANDS_VERSION, "offset_matched": True})
    until = dates_grid[0].isoformat()
    F.write_meta(
        d,
        {
            "sport": p["sport"],
            "kind": "rolling",
            "name": p["name"] or F.auto_name(p, until, "rolling"),
            "window": {**p["window"], "until": until, "from": dates_grid[-1].isoformat()},
            "surface": p["surface"],
            "heldout_rms": checks.heldout("rms") if checks else None,
            "heldout_median_abs": checks.heldout("median_abs") if checks else None,
            **({"heldout_by_surface": checks.by_surface} if checks and checks.by_surface else {}),
            "comparison": checks.comparison if checks else [],
            "model": {"id": p["model"], "name": model.name, "version": model.version},
            "params": {**p, "grid": grid},
            "n_sessions": newest.n_sessions,
            "ess": newest.ess,
            "first": newest.dates[0].isoformat(),
            "last": newest.dates[-1].isoformat(),
            "estimator": newest.ensemble.method if newest.ensemble else None,
            "n_draws": len(newest.ensemble.draws) if newest.ensemble else 0,
            "n_windows": len(entries),
            "skipped": [{"id": a, "reason": r} for a, r in skipped],
            "bad": F.bad_used(sessions),
            "strap_left_out": strap_out,
            **({"surfaces": surface} if joint else {}),
            **({"labels": F.labels_used(sessions)} if p.get("trail_delta") else {}),
            **(checks.not_run_meta() if checks else {}),
        },
    )
    if F.get_current(root, pid, p["sport"]) is None:
        F.set_current(root, pid, p["sport"], fid)
    ctx.emit({"type": "fit", "fit_id": fid})
    return {"fit_id": fid, "n_windows": len(entries), "n_computed": n_computed}
