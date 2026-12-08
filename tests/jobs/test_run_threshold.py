"""Threshold p_d on runs (fit_p_d): held at 0 unless the request fits it, through fit and rolling-fit requests into
the fit's held parameters and the rolling cache key; run fits from before the option, whose stored requests carry
``threshold: false`` and no fit_p_d, still mean p_d fitted when described, refitted and warm-started; the Parameters
view. Synthetic runs as in test_activities_api."""

import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server.app import create_app
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

FAST = {"slow": True, "n_boot": 0, "workers": 1, "cv": False, "compare": False, "window": {"kind": "single"}}
ZERO = {"p_d": 0.0}


class Ctx:
    def __init__(self, root, params):
        self.data_root, self.pid, self.params = root, "me", params
        self.job_dir = root / "jobs-scratch"
        self.events = []

    def emit(self, event):
        self.events.append(json.loads(json.dumps(event, default=lambda x: x.tolist())))

    def should_stop(self):
        return False

    def log(self, msg):
        pass


def run_fit(root, **params):
    return fit_kind.run(Ctx(root, {**FAST, **params}))["fit_id"]


def from_before_the_option(root, fid):
    """Make a stored fit's request look as normalize wrote it before the option: no fit_p_d, threshold false."""
    d = F.fit_dir(root, "me", fid)
    meta = read_json(d / "meta.json")
    del meta["params"]["fit_p_d"]
    assert meta["params"]["threshold"] is False
    write_json(d / "meta.json", meta)
    return meta


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    """Four runs fitted with p_d held at 0 and with it fitted."""
    root = tmp_path_factory.mktemp("run_threshold")
    create_profile(root, "Me", pid="me")
    runs = fx.seed_runs(root, "me", 4)
    fits = {"zero": run_fit(root, ids=runs, fit_p_d=False), "fitted": run_fit(root, ids=runs, fit_p_d=True)}
    return root, runs, fits


@pytest.fixture(scope="module")
def client(seeded):
    with TestClient(create_app(seeded[0])) as c:
        yield c


def test_requests_carry_the_option():
    """Fitted when a request leaves it out, as before the option, including a stored run request, which says
    threshold: false; built-in run models only; held through fix, the slow stage off holding it as before."""
    assert F.normalize({})["fit_p_d"] is True and F.normalize({"fit_p_d": None})["fit_p_d"] is True
    assert F.normalize({"threshold": False})["fit_p_d"] is True
    assert F.normalize({"fit_p_d": False})["fit_p_d"] is False and F.normalize({"fit_p_d": True})["fit_p_d"] is True
    assert F.normalize({"sport": "ride", "fit_p_d": False})["fit_p_d"] is None
    assert F.normalize({"model": "mine.py", "fit_p_d": False})["fit_p_d"] is None
    for p in ({}, {"surface": "both", "separate_curves": True}, {"tau_hr": True, "grade_form": "quad_linear"}):
        held = F.normalize({**p, "fit_p_d": False})
        model = F.build_model(None, held)
        assert F.fit_kwargs(model, held)["fix"] == ZERO
        assert F.fit_kwargs(model, F.normalize(p))["fix"] == {}
        assert model.names == F.build_model(None, F.normalize(p)).names  # the same model, p_d held
        assert F.fix_for(model, {**held, "slow": False}) == {"d": 0.0, "p_d": 2.5, "tau_w": 600.0}
    ride = F.normalize({"sport": "ride", "fit_p_d": False})
    assert F.fix_for(F.build_model(None, ride), ride) == {}  # the ride model holds p_d itself


def test_fits_hold_or_fit_p_d(seeded, client):
    root, _, fits = seeded
    zero, fitted = (F.load_fit(root, "me", fits[k]) for k in ("zero", "fitted"))
    assert zero.theta[3] == 0.0 and "p_d" not in zero.free and zero.options["fix"] == ZERO
    assert zero.names == fitted.names and fitted.theta[3] >= 1.0 and "p_d" in fitted.free
    assert zero.ensemble is not None and (zero.ensemble.draws[:, 3] == 0.0).all()
    assert F.read_meta(root, "me", fits["zero"])["params"]["fit_p_d"] is False
    s = client.get(f"/api/p/me/fits/{fits['zero']}").json()
    assert next(i["value"] for i in s["info"] if i["label"] == "Held fixed") == "p_d = 0"
    e = s["equations"]
    assert r"&= P - W/" in e["latex"] and r"\max(0,\ P" not in e["latex"] and "param=p_d" not in e["latex"]
    p = next(p for p in e["params"] if p["name"] == "p_d")
    assert (p["value_str"], p["held"], p["unit"]) == ("0", True, "m/s")
    assert e["notes"][-1] == "Held, not fitted: p_d = 0 (no threshold)."
    assert next(p for p in s["params"] if p["name"] == "p_d")["sd_str"] == "held"


def test_refits_keep_the_choice(seeded):
    """The refit after an import holds p_d at 0 as its fit did, warm-started from it."""
    root, _, fits = seeded
    req = F.refit_request(F.read_meta(root, "me", fits["zero"]))
    assert req["fit_p_d"] is False and F.normalize(req)["fit_p_d"] is False
    f = F.load_fit(root, "me", fit_kind.run(Ctx(root, {**req, "workers": 1}))["fit_id"])
    assert f.theta[3] == 0.0 and "p_d" not in f.free and f.options["multistart"] is False


def test_fits_from_before_the_option_still_fit_p_d(seeded, client):
    """A run fit stored before the option: its request has threshold: false and no fit_p_d, and it fitted p_d. It is
    described so, and its refit, warm-started from it, fits p_d too."""
    root, runs, _ = seeded
    fid = run_fit(root, ids=runs)
    meta = from_before_the_option(root, fid)
    old = F.load_fit(root, "me", fid)
    assert "p_d" in old.free and old.options["fix"] == {}
    assert F.normalize(meta["params"])["fit_p_d"] is True
    s = client.get(f"/api/p/me/fits/{fid}").json()
    assert next(i["value"] for i in s["info"] if i["label"] == "Held fixed") == "nothing"
    e = s["equations"]
    assert r"\max(0,\ P - \htmlData{param=p_d}" in e["latex"] and len(e["notes"]) == 2  # nothing held
    assert not next(p for p in e["params"] if p["name"] == "p_d")["held"]
    req = F.refit_request(meta)
    assert "fit_p_d" not in req and req["start_from"] == fid
    assert F.normalize(req)["fit_p_d"] is True
    f = F.load_fit(root, "me", fit_kind.run(Ctx(root, {**req, "workers": 1}))["fit_id"])
    assert "p_d" in f.free and f.options["fix"] == {} and f.options["multistart"] is False


def test_fitting_p_d_from_a_fit_that_held_it(seeded):
    """Warm-started from a fit with p_d = 0, below the bound of a fitted p_d, the fit starts p_d at its x0."""
    root, runs, fits = seeded
    f = F.load_fit(root, "me", run_fit(root, ids=runs, fit_p_d=True, start_from=fits["zero"]))
    assert "p_d" in f.free and f.theta[3] >= 1.0 and f.options["multistart"] is False


def test_rolling_fit_with_the_option(tmp_path):
    """Held p_d is part of the cache key, so windows that fitted it are not reused, and a repeat reuses its own."""
    create_profile(tmp_path, "Me", pid="me")
    fx.seed_runs(tmp_path, "me", 6)
    params = {**FAST, "window": {"kind": "boxcar", "days": 6, "until": "2026-09-12"},
              "grid": {"from": "2026-09-09", "step_days": 3}}  # fmt: skip
    rolling_fit.run(Ctx(tmp_path, params))
    ctx = Ctx(tmp_path, {**params, "fit_p_d": False})
    fid = rolling_fit.run(ctx)["fit_id"]
    wins = [e for e in ctx.events if e["type"] == "window"]
    assert len(wins) == 2 and not any(w["cached"] for w in wins)
    assert all(w["theta"][3] == 0.0 for w in wins)
    f = F.load_fit(tmp_path, "me", fid)
    assert f.options["fix"] == ZERO and "p_d" not in f.free
    again = Ctx(tmp_path, {**params, "fit_p_d": False})
    rolling_fit.run(again)
    assert all(e["cached"] for e in again.events if e["type"] == "window")
