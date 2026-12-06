"""Linear on steep grades (grade_form): the option through fit and rolling-fit requests into the model and the
rolling cache key, stored fits rebuilding their model, fits from before the option, the Parameters view, and a
published curve that carries its form and extrapolates with it. Synthetic runs as in test_activities_api."""

import importlib.util
import json
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.models import GRADE_FORMS, RunGapModel, grade_f, quad_f

from mikes_app.core import curves as C
from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server.app import create_app
from mikes_app.server.equations import STEEP_LABEL, STEEP_NOTE
from mikes_app.store import curves as curve_store
from mikes_app.store import efforts as E
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

NEW = GRADE_FORMS[1]
FAST = {"slow": False, "n_boot": 0, "workers": 1, "cv": False, "compare": False, "window": {"kind": "single"}}
PAST = np.r_[np.linspace(-150.0, -60.5, 40), np.linspace(60.5, 150.0, 40)]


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


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    """Six hour-long runs and two rides; the runs fitted with the new form, with the quadratic, and jointly with
    the new form; a ride fit."""
    root = tmp_path_factory.mktemp("grade_form")
    create_profile(root, "Me", pid="me")
    runs = fx.seed_runs(root, "me", 6, minutes=60)
    fx.A.add_files(root, "me", [(f"{60 + i}_ACTIVITY.fit", fx.synth_ride(i, fx.T0 + timedelta(days=i)))
                                for i in range(2)])  # fmt: skip
    for i, r in enumerate(runs):
        fx.A.annotate(root, "me", r, surface="trail" if i % 2 else "road")
    fits = {
        "new": run_fit(root, ids=runs, grade_form=NEW, n_boot=0),
        "quad": run_fit(root, ids=runs),
        "joint": run_fit(root, ids=runs, surface="both", separate_curves=True, grade_form=NEW),
        "ride": run_fit(root, sport="ride", ids=["60", "61"]),
    }
    return root, runs, fits


@pytest.fixture(scope="module")
def client(seeded):
    with TestClient(create_app(seeded[0])) as c:
        yield c


def test_requests_carry_the_option():
    """quad when a request leaves it out (as before the option); built-in run models only; checked."""
    assert F.normalize({})["grade_form"] == "quad"
    assert F.normalize({"grade_form": NEW})["grade_form"] == NEW
    assert F.normalize({"sport": "ride", "grade_form": NEW})["grade_form"] is None
    assert F.normalize({"grade_form": NEW, "model": "mine.py"})["grade_form"] is None
    with pytest.raises(ValueError, match="grade_form"):
        F.normalize({"grade_form": "cubic"})
    for p in ({}, {"surface": "both", "separate_curves": True, "trail_scale": True}):
        on = F.build_model(None, F.normalize({**p, "grade_form": NEW, "tau_hr": True}))
        off = F.build_model(None, F.normalize(p))
        assert on.grade_form == NEW and on.options["grade_form"] == NEW and on.options["tau_hr"] is True
        assert off.grade_form == "quad" and "grade_form" not in off.options
        assert on.names == F.build_model(None, F.normalize({**p, "tau_hr": True})).names
    assert F.build_model(None, F.normalize({"sport": "ride", "grade_form": NEW})).name == "ride_power"


def test_fits_store_and_rebuild_the_option(seeded):
    root, _, fits = seeded
    for key in ("new", "joint"):
        f = F.load_fit(root, "me", fits[key])
        meta = F.read_meta(root, "me", fits[key])
        assert f.model_options["grade_form"] == NEW and meta["params"]["grade_form"] == NEW
        m = F.model_for(f)
        assert m.grade_form == NEW and m.names == f.names and F.grade_form(f) == NEW
        assert F.refit_request(meta)["grade_form"] == NEW
        assert F.normalize(F.refit_request(meta))["grade_form"] == NEW
    f = F.load_fit(root, "me", fits["new"])
    g = np.linspace(-80, 80, 161)
    assert np.array_equal(F.grade_factor(F.model_for(f), f.theta, g), grade_f(*f.theta[5:8], g, NEW))
    assert np.array_equal(E.Source(root, "me", fits["new"]).factor(f.theta, g), grade_f(*f.theta[5:8], g, NEW))
    j = F.load_fit(root, "me", fits["joint"])
    assert np.array_equal(F.grade_factor(F.model_for(j), j.theta, g, "trail"), grade_f(*j.theta[8:11], g, NEW))
    assert F.read_meta(root, "me", fits["ride"])["params"]["grade_form"] is None


def test_fits_from_before_the_option_still_open(seeded, client):
    """A fit stored before the option: no grade_form in its request or model options. It opens with the quadratic
    (Best efforts too), its Parameters view shows it, and a refit keeps it."""
    root, _, fits = seeded
    d = F.fit_dir(root, "me", fits["quad"])
    meta = read_json(d / "meta.json")
    del meta["params"]["grade_form"]
    write_json(d / "meta.json", meta)
    assert read_json(d / "result.json")["model"]["options"] == {}
    f = F.load_fit(root, "me", fits["quad"])
    assert F.model_for(f).grade_form == "quad" and F.grade_form(f) == "quad"
    g = np.linspace(-80, 80, 161)
    assert np.array_equal(F.model_for(f).grade_factor(f.theta, g), quad_f(*f.theta[5:8], g))
    assert np.array_equal(E.Source(root, "me", fits["quad"]).factor(f.theta, g), quad_f(*f.theta[5:8], g))
    assert F.normalize(F.refit_request(meta))["grade_form"] == "quad"
    s = client.get(f"/api/p/me/fits/{fits['quad']}").json()
    assert next(i["value"] for i in s["info"] if i["label"] == "Model") == "run_gap v1"
    e = s["equations"]
    assert r"1 + \htmlData{param=a}" in e["latex"] and r"\,g^2) & g \ge 0" in e["latex"]
    assert STEEP_NOTE not in e["notes"]
    assert F.curve_form(f)["type"] == "quad"


def test_parameters_view_shows_the_form(seeded, client):
    _, _, fits = seeded
    for key in ("new", "joint"):
        s = client.get(f"/api/p/me/fits/{fits[key]}").json()
        e = s["equations"]
        model = next(i["value"] for i in s["info"] if i["label"] == "Model")
        assert model.endswith(f", {STEEP_LABEL.lower()}")
        assert STEEP_NOTE in e["notes"] and "q(g)" in e["latex"]
        assert e["latex"].count(r"q(g)") == (3 if key == "new" else 5)  # defined once, used once per curve
        assert [p["name"] for p in e["params"]][-3:] == (["a", "b", "c"] if key == "new" else ["a_t", "b_t", "c_t"])


def test_published_curve_carries_its_form_and_extrapolates_with_it(seeded, client):
    """Published from a fit with the new form, the curve stores its type and goes on past its ±60 % table with that
    form, the draws too; read for the route finder, it is the same over ±60 %. With the type removed (a curve of
    the quadratic), it would go on quadratically: the type is what carries it."""
    root, _, fits = seeded
    for key, surface, i in (("new", "road", 5), ("joint", "trail", 8)):
        r = client.post(f"/api/p/me/fits/{fits[key]}/publish",
                        json={"name": f"Steep {key}", "surface": "trail", "curve": surface})  # fmt: skip
        assert r.status_code == 200, r.text
        cid = r.json()["curve"]["id"]
        f = F.load_fit(root, "me", fits[key])
        c = curve_store.load_curve(root, "me", cid)
        form = c.meta["form"]
        assert form["type"] == NEW and c.form_type == NEW
        assert [form["a"], form["b"], form["c"]] == list(f.theta[i : i + 3])
        assert np.array_equal(c.grade, np.arange(-60.0, 61.0))
        assert np.array_equal(c.f, grade_f(*f.theta[i : i + 3], c.grade, NEW))
        assert np.allclose(c(PAST), grade_f(*f.theta[i : i + 3], PAST, NEW), rtol=1e-12, atol=0)
        want = np.array([grade_f(*th[i : i + 3], PAST, NEW) for th in f.ensemble.draws])
        assert np.allclose(c.draws_at(PAST), want, rtol=1e-12, atol=0)
        quad = C.GradeCurve(grade=c.grade, f=c.f, draws=c.draws, meta={**c.meta, "form": {
            k: v for k, v in form.items() if k != "type"}})  # fmt: skip
        assert not np.allclose(quad(PAST), c(PAST), rtol=1e-3)
        table = C.for_search(c)
        assert np.array_equal(table.f[(table.grade >= -60) & (table.grade <= 60)], c.f)
    # the library lists it as any fitted curve
    assert any(x["name"] == "Steep new" and x["kind"] == "fitted" for x in curve_store.list_curves(root, "me"))


def test_rolling_fit_with_the_option(tmp_path):
    """The option is part of the cache key, so windows fitted with the quadratic are not reused, and a repeat with
    it reuses its own."""
    create_profile(tmp_path, "Me", pid="me")
    fx.seed_runs(tmp_path, "me", 6)
    params = {**FAST, "window": {"kind": "boxcar", "days": 6, "until": "2026-09-12"},
              "grid": {"from": "2026-09-09", "step_days": 3}}  # fmt: skip
    rolling_fit.run(Ctx(tmp_path, params))
    ctx = Ctx(tmp_path, {**params, "grade_form": NEW})
    fid = rolling_fit.run(ctx)["fit_id"]
    wins = [e for e in ctx.events if e["type"] == "window"]
    assert len(wins) == 2 and not any(w["cached"] for w in wins)
    assert F.load_fit(tmp_path, "me", fid).model_options == {"grade_form": NEW}
    again = Ctx(tmp_path, {**params, "grade_form": NEW})
    rolling_fit.run(again)
    assert all(e["cached"] for e in again.events if e["type"] == "window")


def test_curve_form_values_match_the_model():
    """core.curves evaluates each form as hrmodel's grade factor does, one curve or K at once, floor included."""
    abc = np.array([[3.2, 20.0, 16.0], [-9.0, 1.0, -5.0], [4.0, 15.0, 14.0]])
    g = np.linspace(-150, 150, 601)
    for kind in GRADE_FORMS:
        got = C.form_values(abc, g, kind=kind)
        assert got.shape == (3, len(g))
        for row, want in zip(got, abc):
            assert np.array_equal(row, RunGapModel(grade_form=kind).grade_factor(np.r_[np.zeros(5), want], g))
        assert np.array_equal(C.form_values(abc[0], g, kind=kind), got[0])
    assert np.array_equal(C.form_values(abc[0], g), C.quad_form(abc[0], g))
