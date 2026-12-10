"""The fit and rolling_fit job kinds in-process on synthetic activities, the arrival path, and one real fit
through the job runner on the frozen private sessions."""

import importlib.util
import json
import os
import pickle
import time
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from hrmodel.fit import bootstrap, fit
from hrmodel.models import RunGapModel

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json
from mikes_app.store.profiles import create_profile, update_settings

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

FAST = {"slow": False, "n_boot": 6, "workers": 1, "compare": False}


class FakeCtx:
    def __init__(self, root, params, pid="me"):
        self.data_root, self.pid, self.params = root, pid, params
        self.job_dir = root / "profiles" / pid / "jobs" / f"j{time.monotonic_ns()}"
        self.job_dir.mkdir(parents=True)
        self.events, self.stop_after = [], None

    def emit(self, event):
        self.events.append(json.loads(json.dumps(event, default=lambda x: x.tolist())))

    def should_stop(self):
        return self.stop_after is not None and len(self.events) >= self.stop_after

    def log(self, msg):
        pass

    def of(self, kind):
        return [e for e in self.events if e["type"] == kind]


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    return tmp_path


@pytest.fixture
def runs(root):
    return fx.seed_runs(root, "me", 6)  # 2026-09-01 .. 09-11, every 2 days


UNTIL = "2026-09-30"


def test_bootstrap_progress_hook_and_early_stop():
    """Core change: bootstrap(progress=) reports each replicate and stops when it returns True."""
    t = np.arange(0, 1200, 2.0)
    sessions = []
    for i in range(4):
        rng = np.random.default_rng(i)
        v = np.repeat(rng.uniform(2.2, 3.6, 21), 60)[: len(t)]
        g = 6 * np.sin(t / 100 + i)
        s = fx.make_session(t, np.full(len(t), np.nan), {"v": v, "g": g}, id=str(i))
        s.hr = RunGapModel().predict(fx.RUN_THETA, np.full(len(t), 100.0 + i), s)
        sessions.append(s)
    fix = {"d": 0.0, "p_d": 2.5, "tau_w": 600.0}
    f = fit(RunGapModel(), sessions, fix=fix)
    seen = []
    full = bootstrap(RunGapModel(), sessions, f, n=5, progress=lambda k: seen.append(k))
    assert seen == [1, 2, 3, 4, 5] and len(full.draws) == 5
    part = bootstrap(RunGapModel(), sessions, f, n=5, progress=lambda k: k >= 2)
    assert np.array_equal(part.draws, full.draws[:2])
    part = bootstrap(RunGapModel(), sessions, f, n=5, workers=2, progress=lambda k: k >= 2)
    assert np.allclose(part.draws, full.draws[:2])


def test_fit_job_stores_a_fit(root, runs):
    ctx = FakeCtx(root, {**FAST, "window": {"kind": "boxcar", "days": 91, "until": UNTIL}})
    res = fit_kind.run(ctx)
    fid = res["fit_id"]
    assert res["n_sessions"] == 6 and ctx.of("fit") == [{"type": "fit", "fit_id": fid}]
    assert [e["stage"] for e in ctx.of("stage")] == ["fit", "runs", "cv", "ensemble"]
    assert all(0 <= e["fraction"] <= 1 for e in ctx.of("progress"))
    meta = F.read_meta(root, "me", fid)
    for k in ("id", "sport", "created", "window", "surface", "heldout_rms"):
        assert k in meta
    assert meta["sport"] == "run" and meta["surface"] == "road" and meta["window"]["until"] == UNTIL
    assert meta["heldout_rms"] < 2.0 and meta["estimator"] == "bootstrap" and meta["n_draws"] == 6
    f = F.load_fit(root, "me", fid)
    assert np.allclose(f.theta[[0, 1, 5, 6, 7]], fx.RUN_THETA[[0, 1, 5, 6, 7]], rtol=0.15)
    assert f.ensemble.draws.shape == (6, 8) and F.model_for(f).name == "run_gap"
    assert F.get_current(root, "me", "run") == fid  # the first fit of a sport becomes current
    d = F.fit_dir(root, "me", fid)
    assert {"result.json", "samples.npz", "meta.json", "baselines.json", "heldout.npz", "curve.npz"} <= {
        p.name for p in d.iterdir()
    }
    assert [m["id"] for m in F.list_fits(root, "me", sport="run")] == [fid] and F.list_fits(root, "me", "ride") == []


def test_fit_job_selection_and_options(root, runs):
    A.annotate(root, "me", runs[0], exclude=True, reason="test")
    ctx = FakeCtx(root, {**FAST, "n_boot": 0, "cv": False, "window": {"kind": "single", "until": UNTIL}})
    f = F.load_fit(root, "me", fit_kind.run(ctx)["fit_id"])
    assert f.session_ids == runs[1:] and f.ensemble.method == "jackknife"
    ctx = FakeCtx(root, {**FAST, "n_boot": 0, "cv": False, "ids": runs[:3], "hourly": True, "robust": True,
                         "window": {"kind": "single", "until": UNTIL}})  # fmt: skip
    f = F.load_fit(root, "me", fit_kind.run(ctx)["fit_id"])
    assert f.session_ids == runs[:3] and f.options["robust"] and f.options["fix"]["d"] == 0.0
    ctx = FakeCtx(root, {**FAST, "window": {"kind": "boxcar", "days": 3, "until": "2026-09-01"}})
    with pytest.raises(ValueError, match="at least two"):
        fit_kind.run(ctx)
    with pytest.raises(ValueError, match="window kind"):
        fit_kind.run(FakeCtx(root, {"window": {"kind": "gaussian"}}))


def test_fit_job_stops_during_bootstrap(root, runs):
    ctx = FakeCtx(root, {**FAST, "n_boot": 40, "cv": False, "window": {"kind": "single", "until": UNTIL}})
    ctx.stop_after = 16  # a few replicates in
    res = fit_kind.run(ctx)
    meta = F.read_meta(root, "me", res["fit_id"])
    assert meta["estimator"] == "bootstrap" and 10 <= meta["n_draws"] < 40


def test_fit_job_compares_fixed_curves(root, runs):
    ctx = FakeCtx(root, {**FAST, "n_boot": 0, "compare": True, "window": {"kind": "single", "until": UNTIL}})
    meta = F.read_meta(root, "me", fit_kind.run(ctx)["fit_id"])
    assert [c["curve"] for c in meta["comparison"]] == ["personal", "strava", "garmin", "flat"]
    assert meta["comparison"][0]["rms"] < meta["comparison"][-1]["rms"]  # the data were made with a grade effect


def test_fixed_curve_models_pickle():
    """Worker processes get the comparison's models by pickling."""
    for name, _ in fit_kind.COMPARE:
        m = pickle.loads(pickle.dumps(fit_kind.fixed_curve_model(name, tau_hr=True)))
        assert m.name == "run_gap_fixed_curve" and m.tau_hr


@pytest.mark.parametrize("kind", ["fit", "rolling"])
def test_workers_store_the_serial_results(tmp_path, monkeypatch, kind):
    """A fit or rolling fit on two worker processes stores what it stores on one, exactly: the fit, the held-out
    errors, the fixed-curve comparison and the bootstrap. Every cross-validation ran on the job's one pool."""
    seen = []
    real = fit_kind.cross_validate

    def spy(*a, executor=None, **kw):
        seen.append(type(executor).__name__)
        return real(*a, executor=executor, **kw)

    monkeypatch.setattr(fit_kind, "cross_validate", spy)
    params = {"slow": False, "n_boot": 4, "cv": True, "compare": True}
    if kind == "fit":
        params["window"] = {"kind": "single", "until": UNTIL}
    else:
        params.update(window={"kind": "boxcar", "days": 14, "until": UNTIL}, grid={"from": "2026-09-26"})
    out = []
    for n in (1, 2):
        root = tmp_path / str(n)
        create_profile(root, "Me", pid="me")
        fx.seed_runs(root, "me", 5, every_days=2, start=fx.T0 + timedelta(days=20))  # 09-21 .. 09-29
        seen.clear()
        fid = (fit_kind if kind == "fit" else rolling_fit).run(FakeCtx(root, {**params, "workers": n}))["fit_id"]
        assert seen == ["NoneType" if n == 1 else "SessionPool"] * 4
        meta, f = F.read_meta(root, "me", fid), F.load_fit(root, "me", fid)
        with np.load(F.fit_dir(root, "me", fid) / "curve.npz") as z:
            curve = {k: z[k] for k in z.files}
        out.append((meta, f, F.read_heldout(F.fit_dir(root, "me", fid)), curve))
    (m1, f1, h1, c1), (m2, f2, h2, c2) = out
    assert [c["curve"] for c in m1["comparison"]] == ["personal", "strava", "garmin", "flat"]
    for k in ("heldout_rms", "heldout_median_abs", "comparison", "estimator", "n_draws", "n_sessions"):
        assert m1[k] == m2[k], k
    assert m1["n_sessions"] == 5 and m1["estimator"] == "bootstrap" and m1["n_draws"] == 4
    assert np.array_equal(f1.theta, f2.theta) and f1.cost == f2.cost
    assert np.array_equal(f1.ensemble.draws, f2.ensemble.draws) and np.array_equal(f1.ensemble.h_typ, f2.ensemble.h_typ)
    assert all(np.array_equal(a, b) for a, b in zip(h1, h2, strict=True))
    assert c1.keys() == c2.keys() and all(np.array_equal(c1[k], c2[k]) for k in c1)


def test_job_workers():
    assert fit_kind.job_workers({"workers": None}) == fit_kind.default_workers()
    assert fit_kind.job_workers({"workers": 3}) == min(3, os.cpu_count())
    assert fit_kind.job_workers({"workers": 10_000}) == os.cpu_count()  # each worker runs on one thread


def test_ride_fit(root):
    files = [(f"{50 + i}_ACTIVITY.fit", fx.synth_ride(i, fx.T0 + timedelta(days=i))) for i in range(4)]
    A.add_files(root, "me", files)
    ctx = FakeCtx(
        root, {**FAST, "sport": "ride", "n_boot": 0, "cv": False, "window": {"kind": "single", "until": UNTIL}}
    )
    fid = fit_kind.run(ctx)["fit_id"]
    f = F.load_fit(root, "me", fid)
    opts = {"cad_form": "linear", "threshold": False, "slow_fall": True}
    assert f.model_name == "ride_power" and F.model_for(f).options == opts and "tau_dn" in f.free
    assert not (F.fit_dir(root, "me", fid) / "curve.npz").exists()


def test_arrival_records_out_of_sample_error(root, runs):
    fid = fit_kind.run(FakeCtx(root, {**FAST, "n_boot": 0, "window": {"kind": "single", "until": UNTIL}}))["fit_id"]
    new = fx.seed_runs(root, "me", 1, first_id=2000, start=fx.T0 + timedelta(days=20))
    out = F.on_arrival(root, "me", new)
    (rec,) = out["forecasts"]
    assert rec["id"] == new[0] and rec["fit_id"] == fid and rec["sport"] == "run"
    assert abs(rec["baseline"] - 100) < 1.0 and rec["rms_fitted_baseline"] < 1.5 and np.isfinite(rec["rms_forecast"])
    assert out["refit"]["run"]["start_from"] == fid and out["refit"]["run"]["window"]["until"] is None
    assert F.list_forecasts(root, "me") == [rec]
    assert F.on_arrival(root, "me", new)["forecasts"] == []  # recorded once, before any fit absorbs it
    assert F.on_arrival(root, "me", runs[:1])["forecasts"] == []  # in the fit: not out-of-sample


def test_session_under_fit_and_performance(root, runs):
    fid = fit_kind.run(FakeCtx(root, {**FAST, "n_boot": 0, "ids": runs[:4], "window": {"kind": "single"}}))["fit_id"]
    v = F.session_under_fit(root, "me", fid, runs[1])
    assert v["in_fit"] and v["weight"] == 1.0 and v["heldout"] is not None and v["errors"][0] < 1.5
    v = F.session_under_fit(root, "me", fid, runs[5])
    assert not v["in_fit"] and v["weight"] == 0.0 and v["heldout"] is None and v["errors"][0] < 1.5
    perf = F.performance(root, "me", fid)
    assert [p["id"] for p in perf] == runs[:4] + runs[4:]
    assert [p["in_fit"] for p in perf] == [True] * 4 + [False] * 2
    assert all(p["rms"] < 1.5 for p in perf) and perf[0]["rms_heldout"] is not None
    cache = read_json(F.fit_dir(root, "me", fid) / "perf.json")
    assert set(cache) == set(runs)


def test_rolling_cache(root):
    ids = fx.seed_runs(root, "me", 8, every_days=3)  # 09-01 .. 09-22
    params = {**FAST, "window": {"kind": "boxcar", "days": 9, "until": "2026-09-23"},
              "grid": {"from": "2026-09-09", "step_days": 4}}  # fmt: skip
    ctx = FakeCtx(root, params)
    res = rolling_fit.run(ctx)
    wins = ctx.of("window")
    assert [w["date"] for w in wins] == ["2026-09-23", "2026-09-19", "2026-09-15", "2026-09-11"]
    assert res["n_computed"] == 4 and not any(w["cached"] for w in wins)
    assert all(w["ess"] == w["n_sessions"] for w in wins) and all(w["bands"] is None for w in wins)  # ess < 10
    meta = F.read_meta(root, "me", res["fit_id"])
    # the newest window bootstraps n_boot replicates, as a regular fit does
    assert meta["kind"] == "rolling" and meta["estimator"] == "bootstrap" and meta["n_draws"] == 6
    d = F.fit_dir(root, "me", res["fit_id"])
    assert len(read_json(d / "rolling.json")["windows"]) == 4
    assert read_json(d / "baselines.json")["ids"] == ids[1:]  # every session the grid covers, newest parameters

    ctx = FakeCtx(root, params)
    assert rolling_fit.run(ctx)["n_computed"] == 0 and all(w["cached"] for w in ctx.of("window"))

    fx.seed_runs(root, "me", 1, first_id=3000, start=fx.T0 + timedelta(days=17, hours=3))  # 09-18
    ctx = FakeCtx(root, params)
    rolling_fit.run(ctx)
    assert [w["cached"] for w in ctx.of("window")] == [False, False, True, True]  # the two windows holding 09-18


def test_rolling_bands_with_enough_sessions(root):
    fx.seed_runs(root, "me", 12, every_days=1, minutes=16)
    ctx = FakeCtx(root, {**FAST, "window": {"kind": "exp", "days": 30, "until": "2026-09-13"},
                         "grid": {"from": "2026-09-13"}})  # fmt: skip
    rolling_fit.run(ctx)
    (w,) = ctx.of("window")
    assert w["ess"] > 10 and set(w["bands"]) == {"68", "95"}
    b = w["bands"]["68"]
    assert all(lo <= t <= hi for lo, t, hi in zip(b["theta_lo"], w["theta"], b["theta_hi"]))
    assert b["derived"]["f_up5"][0] < w["derived"]["f_up5"] < b["derived"]["f_up5"][1]
    with pytest.raises(ValueError, match="boxcar or exponential"):
        rolling_fit.run(FakeCtx(root, {"window": {"kind": "single"}}))


# --- the real job runner on the frozen private sessions -----------------------------------------------------

LOCAL = TESTS / "local"


@pytest.mark.local
@pytest.mark.slow
def test_real_fit_job_matches_legacy_goldens(tmp_path):
    from mikes_app.jobs.runner import Runner

    gp = LOCAL / "model_goldens_run.npz"
    if not gp.exists():
        pytest.skip("model_goldens_run.npz not present")
    z = np.load(gp)
    root = tmp_path
    create_profile(root, "Me", pid="me")
    update_settings(root, "me", speed="watch")  # the legacy scripts use the watch's speed
    files = [(str(n), (LOCAL / "model_fit" / str(n)).read_bytes()) for n in z["files"]]
    out = A.add_files(root, "me", files)
    assert not out["skipped"], out["skipped"]
    ids = [str(n).split("_")[0] for n in z["files"]]
    runner = Runner(root)
    runner.start()
    try:
        params = {"ids": ids, "window": {"kind": "single"}, "n_boot": 2, "workers": 2, "cv": False}
        jid = runner.submit("me", "fit", params)
        deadline = time.monotonic() + 1200
        while runner.get("me", jid)["status"] in ("queued", "running"):
            assert time.monotonic() < deadline, "fit job timed out"
            time.sleep(1)
        job = runner.get("me", jid)
        assert job["status"] == "done", job
        fid = read_json(runner.result_path("me", jid))["fit_id"]
    finally:
        runner.close()
    f = F.load_fit(root, "me", fid)
    assert f.session_ids == ids
    assert np.allclose(f.theta, z["theta"], rtol=1e-6, atol=0)
    assert np.allclose(np.concatenate(f.h), z["h"], rtol=1e-6, atol=0)
    assert f.cost == pytest.approx(float(z["cost"]), rel=1e-6)


def test_a_stored_ride_request_normalizes_again():
    """A ride's stored request has surface None; normalizing it again, as a refit does, must not reject it."""
    stored = F.normalize({"sport": "ride", "window": {"kind": "boxcar", "days": 120}})
    assert stored["surface"] is None
    again = F.normalize(stored)
    assert again["sport"] == "ride" and again["surface"] is None
    meta = {"id": "x", "params": stored}
    assert F.normalize(F.refit_request(meta))["sport"] == "ride"
    with pytest.raises(ValueError, match="surface must be"):
        F.normalize({"sport": "run", "surface": "gravel"})
