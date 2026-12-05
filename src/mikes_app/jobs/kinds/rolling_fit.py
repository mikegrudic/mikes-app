"""The same fit on a grid of window end dates, one event per window, stored as a fit of the newest window.

Params: a fit request (see ``jobs/kinds/fit.py``) whose window is boxcar or exp, plus ``grid`` {"from", "to":
"YYYY-MM-DD", "step_days": 7}. "to" defaults to the window's until (today); "from" to the window's from, else one
window length after the first session. Each window weights whatever sessions its kernel covers, even before "from".

Each window is fitted from the previous one's parameters (newest first, multistart only at the newest), and its
band comes from the linearized jackknife. Results are cached in ``profiles/<pid>/cache/rolling/<key>/`` with the
key a hash of the model, the fit options, the grade window, the speed source and the (activity, file size, mtime,
flagged and detected stretches, weight) of every session with weight, so a repeat recomputes nothing and a new
session or a changed flag recomputes only the windows it falls in.

Events besides ``progress``: ``{"type": "window", "date", "ess", "n_sessions", "theta", "names", "derived",
"h_typ", "cost", "bands": {"68": {...}, "95": {...}} | null, "cached"}`` per window, newest first, and finally
``{"type": "fit", "fit_id"}``. Result: {"fit_id", "n_windows", "n_computed"}.
"""

import hashlib
import json
from datetime import date, datetime, timedelta

import numpy as np
from hrmodel.fit import Fit, baselines, fit, grade_curve_table, jackknife, kernel_weights

from mikes_app.jobs.kinds.fit import window_label
from mikes_app.server.jsonutil import to_jsonable
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.profiles import get_settings
from mikes_app.store.fs import write_json

MIN_ESS = 10.0  # no band from fewer effective sessions
MAX_WINDOWS = 400
LEVELS = (68, 95)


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


def bands(model, ens, ess):
    """68 and 95 % bands of the parameters and derived quantities, where the ensemble supports them."""
    if ens is None or ess < MIN_ESS:
        return None
    der = ens.derived(model) if hasattr(model, "derived") else {}
    out = {}
    for level in LEVELS:
        try:
            lo, hi = ens.band(ens.draws, level / 100)
        except ValueError:
            continue
        d = {k: [float(x) for x in ens.band(v, level / 100)] for k, v in der.items()}
        out[str(level)] = {"theta_lo": lo, "theta_hi": hi, "derived": d}
    return out or None


def run(ctx):
    p = F.normalize(ctx.params, get_settings(ctx.data_root, ctx.pid))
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
    sessions, _ = F.load_sessions(root, pid, rows, p, log=ctx.log)
    if not sessions:
        raise ValueError("no sessions could be loaded")
    dates = [s.start for s in sessions]
    # a session without flags keeps the key it had before flags existed
    fps = [A.fingerprint(root, pid, s.id) + ([s.flagged] if s.flagged else []) for s in sessions]
    base_key = {"model": model_key(model), "fit": kw, "hourly": p["hourly"], "grade_half_m": p["grade_half_m"]}
    if p["speed"] not in (None, F.LEGACY_SPEED):
        base_key["speed"] = p["speed"]  # absent for the watch's speed, so caches made before the choice still hit
    cache_root = A.cache_dir(root, pid) / "rolling"
    loss = dict(robust=kw["robust"], f_scale=kw["f_scale"], stride=kw["stride"])

    entries, newest, newest_w, prev, first_fit = [], None, None, None, None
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
        if cached:
            f = Fit.load(cdir)
        else:
            if prev is None:
                f = first_fit = fit(model, sessions, w, **kw)
            else:
                starts = [prev] + ([first_fit] if first_fit is not None and first_fit is not prev else [])
                f = min(
                    (
                        fit(model, sessions, w, start=dict(zip(s.names, s.theta)), multistart=False, **kw)
                        for s in starts
                    ),
                    key=lambda c: c.cost,
                )
                first_fit = first_fit or f
            if hasattr(model, "source_path"):
                f.options["model_path"] = model.source_path
            if f.n_sessions >= 2:
                f.ensemble = jackknife(f)
            f.pred = None
            f.save(cdir)
            n_computed += 1
        if newest is None:
            newest, newest_w = f, w
        prev = f
        ev = {
            "type": "window",
            "date": gd.isoformat(),
            "ess": f.ess,
            "n_sessions": f.n_sessions,
            "names": list(f.names),
            "theta": f.theta,
            "derived": f.derived,
            "h_typ": f.h_typ,
            "cost": f.cost,
            "bands": bands(model, f.ensemble, f.ess),
            "cached": cached,
        }
        entries.append(to_jsonable(ev))
        ctx.emit(ev)
        ctx.emit({"type": "progress", "fraction": 0.05 + 0.85 * (k + 1) / len(dates_grid),
                  "message": f"window {k + 1} of {len(dates_grid)}"})  # fmt: skip
    if newest is None:
        raise ValueError("no window has any session in it")

    ctx.emit({"type": "progress", "fraction": 0.92, "message": "baselines under the newest parameters"})
    hs = baselines(model, newest.theta, sessions, **loss)
    fid, d = F.new_fit_dir(root, pid)
    newest.save(d)
    F.write_baselines(d, [s.id for s in sessions], dates, hs)
    if hasattr(model, "grade_factor") and newest.ensemble is not None:
        act = [s for s, wi in zip(sessions, newest_w) if wi > 0]
        np.savez(d / "curve.npz", **grade_curve_table(model, newest.ensemble, act, newest_w[newest_w > 0]))
    write_json(d / "rolling.json", {"windows": entries[::-1]})
    until = dates_grid[0].isoformat()
    F.write_meta(
        d,
        {
            "sport": p["sport"],
            "kind": "rolling",
            "name": p["name"] or "Rolling: " + window_label(p, until),
            "window": {**p["window"], "until": until, "from": dates_grid[-1].isoformat()},
            "surface": p["surface"],
            "heldout_rms": None,
            "heldout_median_abs": None,
            "comparison": [],
            "model": {"id": p["model"], "name": model.name, "version": model.version},
            "params": {**p, "grid": grid},
            "n_sessions": newest.n_sessions,
            "ess": newest.ess,
            "first": newest.dates[0].isoformat(),
            "last": newest.dates[-1].isoformat(),
            "estimator": newest.ensemble.method if newest.ensemble else None,
            "n_draws": len(newest.ensemble.draws) if newest.ensemble else 0,
            "n_windows": len(entries),
            "skipped": [],
            "bad": F.bad_used(sessions),
            "strap_left_out": strap_out,
        },
    )
    if F.get_current(root, pid, p["sport"]) is None:
        F.set_current(root, pid, p["sport"], fid)
    ctx.emit({"type": "fit", "fit_id": fid})
    return {"fit_id": fid, "n_windows": len(entries), "n_computed": n_computed}
