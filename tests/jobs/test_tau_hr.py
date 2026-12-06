"""τ depends on HR (tau_hr): the option through fit and rolling-fit requests into the model and the rolling cache key,
stored fits rebuilding their model, fits from before the option, the Parameters view's equations and parameter list,
and on rides τ(HR) in place of τ↓. Synthetic runs and rides as in test_activities_api."""

import importlib.util
import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server.app import create_app
from mikes_app.server.equations import TAU_HR_NOTE
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

FAST = {"slow": False, "n_boot": 0, "workers": 1, "cv": False, "compare": False, "window": {"kind": "single"}}
RUN = ("k", "tau", "d", "p_d", "tau_w", "a", "b", "c")
RIDE = ("k", "tau", "d", "p_d", "tau_w", "c_cad", "c_cad2")
BETA_COLOR = "#a84a12"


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
    """Four runs and four rides, each fitted with and without the option (jackknife ensembles)."""
    root = tmp_path_factory.mktemp("tau_hr")
    create_profile(root, "Me", pid="me")
    runs = fx.seed_runs(root, "me", 4)
    fx.A.add_files(root, "me", [(f"{60 + i}_ACTIVITY.fit", fx.synth_ride(i, fx.T0 + timedelta(days=i)))
                                for i in range(4)])  # fmt: skip
    rides = ["60", "61", "62", "63"]
    fits = {
        "run": run_fit(root, ids=runs, tau_hr=True),
        "run_off": run_fit(root, ids=runs),
        "ride": run_fit(root, sport="ride", ids=rides, tau_hr=True),
        "ride_off": run_fit(root, sport="ride", ids=rides),
    }
    return root, runs, rides, fits


@pytest.fixture(scope="module")
def client(seeded):
    with TestClient(create_app(seeded[0])) as c:
        yield c


def test_requests_carry_the_option():
    """Off when a request leaves it out (as before the option); built-in models only; every built-in model takes
    it, the rides' in place of tau_dn; the fixed-curve comparison runs with the fit's dynamics."""
    assert F.normalize({})["tau_hr"] is False and F.normalize({"sport": "ride"})["tau_hr"] is False
    assert F.normalize({"tau_hr": True})["tau_hr"] is True
    assert F.normalize({"tau_hr": True, "model": "mine.py"})["tau_hr"] is False
    for p, names in (
        ({}, RUN),
        ({"surface": "both", "separate_curves": True, "trail_scale": True}, (*RUN, "a_t", "b_t", "c_t", "s_t")),
        ({"sport": "ride"}, RIDE),
    ):
        on = F.build_model(None, F.normalize({**p, "tau_hr": True}))
        off = F.build_model(None, F.normalize(p))
        assert on.names == (*names, "beta_tau") and on.options["tau_hr"] is True
        assert "tau_hr" not in off.options and "beta_tau" not in off.names
    assert F.build_model(None, F.normalize({"sport": "ride"})).names[-1] == "tau_dn"
    assert fit_kind.fixed_curve_model("flat", True).names == (*RUN[:5], "beta_tau")
    assert fit_kind.fixed_curve_model("strava").names == RUN[:5]


def test_fits_store_and_rebuild_the_option(seeded):
    root, _, _, fits = seeded
    for key, names in (("run", RUN), ("ride", RIDE)):
        f = F.load_fit(root, "me", fits[key])
        meta = F.read_meta(root, "me", fits[key])
        assert f.names == (*names, "beta_tau") and "beta_tau" in f.free
        assert f.model_options["tau_hr"] is True and meta["params"]["tau_hr"] is True
        assert F.model_for(f).names == f.names
        assert F.refit_request(meta)["tau_hr"] is True
    ride = F.load_fit(root, "me", fits["ride"])
    assert ride.model_options == {"cad_form": "linear", "threshold": False, "slow_fall": False, "tau_hr": True}


def test_the_comparison_uses_the_fits_dynamics(seeded, monkeypatch):
    root, runs, _, _ = seeded
    seen = []
    real = fit_kind.fixed_curve_model
    monkeypatch.setattr(fit_kind, "fixed_curve_model", lambda name, tau_hr=False: seen.append(tau_hr) or
                        real(name, tau_hr))  # fmt: skip
    run_fit(root, ids=runs, tau_hr=True, cv=True, compare=True)
    assert seen == [True, True, True]


def test_fits_from_before_the_option_still_open(seeded, client):
    """Fits stored before the option: no tau_hr in their request or model options. They open with one tau (rides:
    and tau_dn), and a refit keeps it so."""
    root, _, _, fits = seeded
    for key, names in (("run_off", RUN), ("ride_off", (*RIDE, "tau_dn"))):
        d = F.fit_dir(root, "me", fits[key])
        meta = read_json(d / "meta.json")
        del meta["params"]["tau_hr"]
        write_json(d / "meta.json", meta)
        stored = read_json(d / "result.json")["model"]["options"]
        assert "tau_hr" not in stored and stored == ({} if key == "run_off" else
                                                    {"cad_form": "linear", "threshold": False, "slow_fall": True})
        s = client.get(f"/api/p/me/fits/{fits[key]}").json()
        assert [p["name"] for p in s["params"]] == [names[0], names[1], *(["tau_dn"] if "tau_dn" in names else []),
                                                    *[n for n in names[2:] if n != "tau_dn"]]  # fmt: skip
        e = s["equations"]
        assert "beta_tau" not in e["latex"] and not any(n.startswith("τ is the fast") for n in e["notes"])
        assert ("param=tau_dn" in e["latex"]) == (key == "ride_off")
        model = next(i["value"] for i in s["info"] if i["label"] == "Model")
        assert model == ("run_gap v1" if key == "run_off" else "ride_power v2")
        assert next(p for p in s["params"] if p["name"] == "tau")["label"] == "Fast time constant (s)"
        assert "tau_hr" not in F.refit_request(meta)  # so off, as normalize reads a request without it
    assert F.normalize(F.refit_request(F.read_meta(root, "me", fits["run_off"])))["tau_hr"] is False


def dynamics(latex):
    return latex.split(r"\\")[0]


def test_run_equations_and_parameter_list(seeded, client):
    root, _, _, fits = seeded
    s = client.get(f"/api/p/me/fits/{fits['run']}").json()
    e = s["equations"]
    beta = rf"\htmlData{{param=beta_tau}}{{\textcolor{{{BETA_COLOR}}}{{\beta_{{\tau}}}}}}"
    tau = r"\htmlData{param=tau}{\textcolor{#602101}{\tau}}"
    assert dynamics(e["latex"]) == (
        r"\begin{aligned}\mathrm{d}\mathrm{HR}/\mathrm{d}t &= (\mathrm{HR}_{\mathrm{eq}} - \mathrm{HR})\,/\,"
        rf"\tau(\mathrm{{HR}}),\quad \tau(\mathrm{{HR}}) = {tau}\,\exp[{beta}\,(\mathrm{{HR}} - 145\ \mathrm{{bpm}})"
        r"\,/\,10\ \mathrm{bpm}] "
    )
    assert [p["name"] for p in e["params"]] == ["h", "k", "tau", "beta_tau", "d", "p_d", "tau_w", "a", "b", "c"]
    b = next(p for p in e["params"] if p["name"] == "beta_tau")
    assert (b["label"], b["unit"], b["color"], b["symbol"]) == ("HR dependence of τ (per 10 bpm)", "per 10 bpm",
                                                                 BETA_COLOR, r"\beta_{\tau}")  # fmt: skip
    assert b["interval_str"] and not b["held"]
    assert next(p for p in e["params"] if p["name"] == "tau")["label"] == "Fast time constant at 145 bpm (s)"
    assert e["notes"][1] == TAU_HR_NOTE and "145 bpm" in TAU_HR_NOTE
    assert [p["name"] for p in s["params"]][:3] == ["k", "tau", "beta_tau"]
    assert next(p for p in s["params"] if p["name"] == "beta_tau")["label"] == "HR dependence of τ (per 10 bpm)"
    assert s["colors"]["beta_tau"] == BETA_COLOR and s["colors"]["tau"] == "#602101"
    assert next(i["value"] for i in s["info"] if i["label"] == "Model") == "run_gap v1, τ depends on HR"


def test_ride_option_replaces_tau_dn(seeded, client):
    root, _, rides, fits = seeded
    s = client.get(f"/api/p/me/fits/{fits['ride']}").json()
    e = s["equations"]
    assert "param=tau_dn" not in e["latex"] and r"\begin{cases}" not in dynamics(e["latex"])
    assert r"\tau(\mathrm{HR}) = " in dynamics(e["latex"]) and "param=beta_tau" in dynamics(e["latex"])
    assert [p["name"] for p in e["params"]] == ["h", "k", "tau", "beta_tau", "d", "p_d", "tau_w", "c_cad", "c_cad2"]
    assert e["notes"][1] == TAU_HR_NOTE + " It replaces τ↓, a time constant of its own for falling heart rate."
    assert "tau_dn" not in [p["name"] for p in s["params"]] and "tau_dn" not in s["colors"]
    one = client.get(f"/api/p/me/fits/{fits['ride']}/sessions/{rides[0]}").json()
    assert one["model"] and one["colors"] == s["colors"]


def test_rolling_fit_with_the_option(tmp_path):
    """Every window fits beta_tau; the option is part of the cache key, so windows fitted without it are not
    reused, and a repeat with it reuses its own."""
    create_profile(tmp_path, "Me", pid="me")
    fx.seed_runs(tmp_path, "me", 6)
    params = {**FAST, "window": {"kind": "boxcar", "days": 6, "until": "2026-09-12"},
              "grid": {"from": "2026-09-09", "step_days": 3}}  # fmt: skip
    rolling_fit.run(Ctx(tmp_path, params))
    ctx = Ctx(tmp_path, {**params, "tau_hr": True})
    fid = rolling_fit.run(ctx)["fit_id"]
    wins = [e for e in ctx.events if e["type"] == "window"]
    assert len(wins) == 2 and not any(w["cached"] for w in wins)
    assert all(w["names"][-1] == "beta_tau" for w in wins)
    assert F.load_fit(tmp_path, "me", fid).model_options == {"tau_hr": True}
    again = Ctx(tmp_path, {**params, "tau_hr": True})
    rolling_fit.run(again)
    assert all(e["cached"] for e in again.events if e["type"] == "window")
    with TestClient(create_app(tmp_path)) as c:
        r = c.get(f"/api/p/me/fits/{fid}/trends").json()["rolling"]
    q = {x["key"]: x for x in r["params"]}
    assert [x["key"] for x in r["params"]][:3] == ["k", "tau", "beta_tau"]
    assert q["tau"]["label"] == "Fast time constant at 145 bpm (s)" and q["beta_tau"]["color"] == BETA_COLOR
