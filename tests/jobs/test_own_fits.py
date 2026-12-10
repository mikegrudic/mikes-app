"""Each session of a fit fitted alone (its own gain, slow-stage gain and baseline): what the fit job stores, which
sessions and parameters take part, and what a Stop leaves."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("fit_job_fixtures", TESTS / "jobs" / "test_fit_jobs.py")
fj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fj)
fx, FakeCtx = fj.fx, fj.FakeCtx

PARAMS = {"n_boot": 0, "cv": False, "compare": False, "workers": 1, "window": {"kind": "single"}}


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    return tmp_path


def test_the_fit_job_fits_each_session_alone(root):
    runs = fx.seed_runs(root, "me", 5)
    (short,) = A.add_files(root, "me", [("900_ACTIVITY.fit", fx.synth_run(9, fx.T0 + timedelta(days=30), minutes=12))])[
        "added"
    ]
    ctx = FakeCtx(root, {**PARAMS, "slow": False, "ids": [*runs, short["id"]]})
    fid = fit_kind.run(ctx)["fit_id"]
    assert [e["stage"] for e in ctx.of("stage")] == ["fit", "runs", "ensemble"] and ctx.of("stage")[1]["n"] == 5
    d = F.fit_dir(root, "me", fid)
    fit, own = F.load_fit(root, "me", fid), F.read_own(d)
    assert own["free"] == ["k"]  # the slow stage is held in this fit, so no session fits its own
    assert list(own["sessions"]) == runs  # 12 minutes are too few to fit alone
    k = fit.theta[fit.names.index("k")]
    for i, aid in enumerate(runs):
        rec = own["sessions"][aid]
        q = rec["quantities"]
        assert {"k", "h", "HR_10", "HR_8", "rise"} <= set(q) and "f_up5" not in q  # the curve is the fit's
        for v in q.values():
            assert v["sd"] > 0 and v["lo95"] < v["lo68"] < v["value"] < v["hi68"] < v["hi95"]
        assert rec["theta"]["k"] == q["k"]["value"] and abs(q["k"]["value"] - k) < max(5 * q["k"]["sd"], 1.0)
        assert rec["rms"] <= fit.rms[i] + 0.02  # its own gain cannot fit it worse
        _, same, pred = F.own_of(d, aid)
        assert same is rec or same == rec
        assert len(pred) == len(F.load_for(root, "me", aid, F.read_meta(root, "me", fid)["params"]).t)
    assert F.own_of(d, short["id"]) is None and "checks_not_run" not in F.read_meta(root, "me", fid)


def test_a_fit_with_the_slow_stage_gives_each_session_its_own_too(root):
    runs = fx.seed_runs(root, "me", 4)
    fid = fit_kind.run(FakeCtx(root, {**PARAMS, "fit_p_d": False, "ids": runs}))["fit_id"]
    own = F.read_own(F.fit_dir(root, "me", fid))
    assert own["free"] == ["k", "d"] and own["block_s"] == 300.0
    assert all({"k", "d", "h"} <= set(r["quantities"]) for r in own["sessions"].values())


def test_a_stop_before_the_sessions_own_fits_stores_the_fit_without_them(root):
    runs = fx.seed_runs(root, "me", 4)
    ctx = FakeCtx(root, {**PARAMS, "slow": False, "ids": runs})
    ctx.stop_after = 4  # once the fit itself is made
    fid = fit_kind.run(ctx)["fit_id"]
    assert F.read_own(F.fit_dir(root, "me", fid)) is None
    assert F.read_meta(root, "me", fid)["checks_not_run"] == ["runs"]
