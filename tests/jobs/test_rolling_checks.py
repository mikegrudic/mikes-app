"""A rolling fit's newest window gets a regular fit's checks (cross-validation, the fixed-curve comparison, the
bootstrap), so it stores what a regular fit through the same day stores, and every view of a regular fit works on
it. Also: the checks are cached with the window, and a Stop during them leaves the rolling series standing."""

import importlib.util
import json
import time
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store import routes as route_store
from mikes_app.store.fs import read_json
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

UNTIL = "2026-09-12"
WINDOW = {"kind": "boxcar", "days": 7, "until": UNTIL}
GRID = {"from": "2026-09-08", "step_days": 4}
CHECKS = {"slow": False, "n_boot": 40, "workers": 1, "cv": True, "compare": True, "strap_only": False}


class Ctx:
    """A job context; ``stop_on(event)`` turns Stop on from that event on."""

    def __init__(self, root, params, stop_on=None):
        self.data_root, self.pid, self.params = root, "me", params
        self.job_dir = root / "profiles" / "me" / "jobs" / f"j{time.monotonic_ns()}"
        self.job_dir.mkdir(parents=True)
        self.events, self.stop_on, self.stopped = [], stop_on, False

    def emit(self, event):
        ev = json.loads(json.dumps(event, default=lambda x: x.tolist()))
        self.events.append(ev)
        if self.stop_on and self.stop_on(ev):
            self.stopped = True

    def should_stop(self):
        return self.stopped

    def log(self, msg):
        pass

    def messages(self):
        return [e["message"] for e in self.events if e["type"] == "progress"]


def regular(root, **params):
    return fit_kind.run(Ctx(root, {**CHECKS, "window": WINDOW, **params}))["fit_id"]


def rolling(root, stop_on=None, **params):
    ctx = Ctx(root, {**CHECKS, "window": WINDOW, "grid": GRID, **params}, stop_on)
    return rolling_fit.run(ctx)["fit_id"], ctx


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    """Twelve daily runs, the chest strap on all but two; one with a stretch flagged as bad data."""
    root = tmp_path_factory.mktemp("rolling")
    create_profile(root, "Me", pid="me")
    files = [
        (f"{700 + i}_ACTIVITY.fit", fx.synth_run(i, fx.T0 + timedelta(days=i), h=100 + i % 3,
                                                 strap_frac=0.0 if i in (7, 9) else 1.0))
        for i in range(12)
    ]  # fmt: skip
    assert not A.add_files(root, "me", files)["skipped"]
    A.annotate(root, "me", "710", bad=[{"from": 300, "to": 420, "reason": "strap"}])
    return root


def stored(root, fid):
    d = F.fit_dir(root, "me", fid)
    with np.load(d / "curve.npz") as z:
        curve = {k: z[k] for k in z.files}
    return F.read_meta(root, "me", fid), F.load_fit(root, "me", fid), F.read_heldout(d), curve


@pytest.mark.parametrize("rule", [{}, {"strap_only": True}])  # CHECKS has it off
def test_newest_window_stores_what_a_regular_fit_stores(lib, rule, capsys):
    """Same sessions (the strap rule and the flagged stretch included), model, options and window end: the same
    parameters, held-out errors, comparison, bootstrap ensemble and grade curve, exactly."""
    m_reg, f_reg, h_reg, c_reg = stored(lib, regular(lib, **rule))
    fid, _ = rolling(lib, **rule)
    m_rol, f_rol, h_rol, c_rol = stored(lib, fid)
    assert f_rol.session_ids == f_reg.session_ids and np.array_equal(f_rol.w, f_reg.w)
    assert ("709" in f_reg.session_ids) is not bool(rule) and "710" in f_reg.session_ids
    assert m_rol["bad"] == m_reg["bad"] == {"710": [[300.0, 420.0]]}
    assert np.array_equal(f_rol.theta, f_reg.theta)
    same = ("heldout_rms", "heldout_median_abs", "comparison", "estimator", "n_draws", "n_sessions", "strap_left_out")
    for k in same:
        assert m_rol[k] == m_reg[k], k
    assert m_rol["estimator"] == "bootstrap" and m_rol["n_draws"] == 40 and len(m_rol["comparison"]) == 4
    assert np.array_equal(f_rol.ensemble.draws, f_reg.ensemble.draws)
    assert np.array_equal(f_rol.ensemble.h_typ, f_reg.ensemble.h_typ)
    assert all(np.array_equal(a, b) for a, b in zip(h_rol, h_reg, strict=True))
    assert c_rol.keys() == c_reg.keys() and all(np.array_equal(c_rol[k], c_reg[k]) for k in c_reg)
    with capsys.disabled():
        print(f"\nsuperset{' (strap only)' if rule else ''}: {m_reg['n_sessions']} sessions, k = {f_reg.theta[0]:.4f} "
              f"both; held-out {m_reg['heldout_rms']:.4f} / {m_rol['heldout_rms']:.4f} bpm; "
              f"comparison {[round(c['rms'], 4) for c in m_rol['comparison']]}; "
              f"{m_rol['n_draws']} bootstrap draws equal")  # fmt: skip


def test_every_view_of_a_regular_fit_works(lib):
    for d in (A.cache_dir(lib, "me") / "rolling").glob("*/checks-*"):  # computed here, not cached
        for f in d.iterdir():
            f.unlink()
        d.rmdir()
    fid, ctx = rolling(lib)
    # the progress line says which stage runs, in order, and only moves forward
    stages = [m.split(" of ")[0] if m.startswith(("window", "bootstrap")) else m for m in ctx.messages()]
    assert list(dict.fromkeys(stages))[1:] == [
        "window 1", "window 2", "cross-validating", "cross-validating Strava", "cross-validating Garmin",
        "cross-validating Flat (no GAP)", "bootstrap 1", *[f"bootstrap {k}" for k in range(2, 41)],
        "baselines under the newest parameters",
    ]  # fmt: skip
    fr = [e["fraction"] for e in ctx.events if e["type"] == "progress"]
    assert fr == sorted(fr) and fr[-1] < 1
    meta = F.read_meta(lib, "me", fid)
    F.set_current(lib, "me", "run", fid)
    rid = route_store.add_route(lib, "me", (TESTS / "data" / "Escarpment_Race.gpx").read_bytes())["id"]
    with TestClient(create_app(lib)) as c:
        s = c.get(f"/api/p/me/fits/{fid}").json()
        info = {x["label"]: x["value"] for x in s["info"]}
        # 40 draws: a 68 % band, too few for 95 %
        assert s["levels"] == [68] and " – " in s["params"][0]["interval_str"] and len(s["comparison"]) == 4
        assert info["Held-out error"].endswith(" RMS") and info["Ensemble"] == "bootstrap, 40 draws"
        rows = c.get(f"/api/p/me/fits/{fid}/sessions").json()["sessions"]
        inside = [r for r in rows if r["status"] == "in-sample"]
        assert len(inside) == meta["n_sessions"] and all(r["rms_heldout_str"] for r in inside)
        one = c.get(f"/api/p/me/fits/{fid}/sessions/{inside[-1]['id']}").json()
        assert one["heldout"] is not None and any(n["label"] == "Held-out RMS error" for n in one["numbers"])
        curve = c.get(f"/api/p/me/fits/{fid}/curve").json()
        assert curve["lo68"] is not None and "bootstrap, 40 draws" in curve["estimator_str"]
        assert c.get(f"/api/p/me/fits/{fid}/calibration").json()["trend"] is not None
        assert c.get(f"/api/p/me/fits/{fid}/trends").json()["rolling"] is not None
        pub = c.post(f"/api/p/me/fits/{fid}/publish", json={"name": "Rolling curve", "surface": "road"})
        assert pub.status_code == 200, pub.text
        eff = c.get(f"/api/p/me/fits/{fid}/efforts").json()
        assert eff.get("x") and not eff.get("error")
        body = {"source": {"kind": "workout", "sport": "run", "text": "20min easy\n"}, "fit": fid, "outer": True}
        p = c.post("/api/p/me/predict", json=body).json()
        assert p["fit"]["method"] == "bootstrap" and p["fit"]["heldout_str"].endswith(" bpm")
        assert p["chart"]["outer"] is not None  # the held-out scatter band needs the held-out error
        strip = c.post(f"/api/p/me/routes/{rid}/plan/hr", json={}).json()
        assert strip["ok"] and strip["levels"] == p["levels"] == [68]


def test_checks_are_cached_with_the_newest_window(lib):
    first, _ = rolling(lib)
    again, ctx = rolling(lib)
    assert not any("cross-validating" in m or "bootstrap" in m for m in ctx.messages())
    a, b = F.read_meta(lib, "me", first), F.read_meta(lib, "me", again)
    assert all(a[k] == b[k] for k in ("heldout_rms", "comparison", "estimator", "n_draws"))
    # a cache made before the checks existed: the windows are reused, the checks computed
    for d in (A.cache_dir(lib, "me") / "rolling").glob("*/checks-*"):
        for f in d.iterdir():
            f.unlink()
        d.rmdir()
    old, ctx = rolling(lib)
    assert any("cross-validating" in m for m in ctx.messages())
    assert not any(e["type"] == "window" and not e["cached"] for e in ctx.events)
    assert F.read_meta(lib, "me", old)["heldout_rms"] == a["heldout_rms"]
    # asking for other checks computes them
    _, ctx = rolling(lib, n_boot=12)
    assert "bootstrap 12 of 12" in ctx.messages()


def test_stop_during_the_checks_keeps_the_series(lib):
    for d in (A.cache_dir(lib, "me") / "rolling").glob("*/checks-*"):
        for f in d.iterdir():
            f.unlink()
        d.rmdir()
    # Stop as the bootstrap starts: the held-out errors stand, the band is the windows' jackknife
    fid, ctx = rolling(lib, stop_on=lambda e: e.get("message", "").startswith("bootstrap"))
    meta = F.read_meta(lib, "me", fid)
    assert meta["checks_not_run"] == ["bootstrap"] and meta["estimator"] == "jackknife"
    assert (
        meta["heldout_rms"] is not None and len(read_json(F.fit_dir(lib, "me", fid) / "rolling.json")["windows"]) == 2
    )
    # Stop before the checks: none run, and none cached
    fid, _ = rolling(lib, stop_on=lambda e: e["type"] == "window" and e["date"] == "2026-09-08")
    meta = F.read_meta(lib, "me", fid)
    assert meta["checks_not_run"] == ["cv", "compare", "bootstrap"] and meta["heldout_rms"] is None
    assert meta["comparison"] == [] and not (F.fit_dir(lib, "me", fid) / "heldout.npz").exists()
    assert not list((A.cache_dir(lib, "me") / "rolling").glob("*/checks-*"))
    with TestClient(create_app(lib)) as c:
        info = {x["label"]: x["value"] for x in c.get(f"/api/p/me/fits/{fid}").json()["info"]}
    assert "Stop" in info["Checks"]


def test_skipped_sessions_are_recorded(lib, tmp_path):
    root = tmp_path
    create_profile(root, "Me", pid="me")
    files = [(f"{800 + i}_ACTIVITY.fit", fx.synth_run(i, fx.T0 + timedelta(days=i))) for i in range(8)]
    A.add_files(root, "me", files)
    A.annotate(root, "me", "805", bad=[{"from": 0, "to": 1198, "reason": "all of it"}])  # nothing left to fit
    fid, _ = rolling(root, n_boot=0, cv=False)
    assert F.read_meta(root, "me", fid)["skipped"] == [
        {"id": "805", "reason": "every sample with heart rate is flagged as bad"}
    ]


def test_a_regular_fit_stores_what_hrmodel_computes(lib):
    """The checks as the fit job ran them before they were shared, called on hrmodel directly: the stored fit
    matches them exactly."""
    from hrmodel.fit import bootstrap, cross_validate, fit, grade_curve_table

    p = F.normalize_for(lib, "me", {**CHECKS, "window": WINDOW})
    model = F.build_model(lib, p)
    kw = F.fit_kwargs(model, p)
    at = F.window_end(UNTIL)
    sessions, _ = F.load_sessions(lib, "me", F.candidate_rows(lib, "me", p, F.eligible_since(p["window"], at), at), p)
    w = F.window_weights([s.start for s in sessions], p["window"], at)
    sessions, w = [s for s, wi in zip(sessions, w) if wi > 0], w[w > 0]
    ref = fit(model, sessions, w, **kw)
    loss = {k: kw[k] for k in ("robust", "f_scale", "stride")}
    err, held = cross_validate(model, sessions, w, fix=kw["fix"], **loss)
    curves = [fit_kind.fixed_curve_model(name) for name, _ in fit_kind.COMPARE]
    rms = [float(np.sqrt(np.mean(err**2)))] + [
        float(np.sqrt(np.mean(cross_validate(m, sessions, w, fix=kw["fix"], **loss)[0] ** 2))) for m in curves
    ]
    ens = bootstrap(model, sessions, ref, n=40, seed=0, workers=1)
    curve = grade_curve_table(model, ens, sessions, w)

    meta, f, h, c = stored(lib, regular(lib))
    assert np.array_equal(f.theta, ref.theta) and [x["rms"] for x in meta["comparison"]] == rms
    assert meta["heldout_rms"] == rms[0] and all(np.array_equal(a, b) for a, b in zip(h, held, strict=True))
    assert np.array_equal(f.ensemble.draws, ens.draws) and all(np.array_equal(c[k], curve[k]) for k in curve)
