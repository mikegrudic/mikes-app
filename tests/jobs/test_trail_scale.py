"""Road + trail's options: one grade curve by default, Separate grade curves for the joint model, and with it Trail
effort factor s_t. Synthetic runs as in test_joint_surfaces, with the slow stage off, so trail effort s_t times as
high is trail HR made with k s_t."""

import importlib.util
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.models import RunGapModel, RunGapSurfacesModel

from mikes_app.core import predict as pr
from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server.app import create_app
from mikes_app.server.routes_predict import FitCtx
from mikes_app.store import activities as A
from mikes_app.store import efforts as EF
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("joint_jobs", Path(__file__).with_name("test_joint_surfaces.py"))
jj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jj)
fx = jj.fx

S_T = 1.15
BOTH = {**jj.FAST, "n_boot": 0, "surface": "both", "window": {"kind": "single", "until": jj.UNTIL}}


def seed_scaled(root, n=6):
    """seed_joint's runs with trail effort S_T times as high."""
    files = []
    trail = np.r_[fx.RUN_THETA[0] * S_T, jj.TRAIL_THETA[1:]]
    for i in range(n):
        day = fx.T0 + timedelta(days=2 * i)
        files.append((f"{2000 + i}_ACTIVITY.fit", fx.synth_run(i, day, minutes=30, h=100 + i % 3)))
        files.append((f"{3000 + i}_ACTIVITY.fit", fx.synth_run(50 + i, day + timedelta(days=1), minutes=30,
                                                               h=100 + jj.OFFSET + i % 3, theta=trail,
                                                               sub_sport="trail")))  # fmt: skip
    out = A.add_files(root, "me", files)
    assert not out["skipped"], out["skipped"]
    ids = sorted(r["id"] for r in out["added"])
    return [a for a in ids if a.startswith("2")], [a for a in ids if a.startswith("3")]


@pytest.fixture(scope="module")
def scaled(tmp_path_factory):
    """A data root with road and trail runs and a fit with both options."""
    root = tmp_path_factory.mktemp("scaled")
    create_profile(root, "Me", pid="me")
    road, trail = seed_scaled(root)
    fid = fit_kind.run(jj.Ctx(root, {**BOTH, "separate_curves": True, "trail_scale": True}))["fit_id"]
    return root, road, trail, fid


@pytest.fixture(scope="module")
def client(scaled):
    with TestClient(create_app(scaled[0])) as c:
        yield c


def test_options_pick_the_model():
    """Road + trail fits one curve unless separate_curves; s_t needs separate_curves too; other surfaces and rides
    take neither."""

    def built(**p):
        q = F.normalize({"surface": "both", **p})
        return q, F.build_model(None, q)

    q, m = built()
    assert (q["separate_curves"], q["trail_scale"]) == (False, False) and m.name == "run_gap"
    q, m = built(trail_scale=True)
    assert q["trail_scale"] is False and m.name == "run_gap"
    q, m = built(separate_curves=True)
    assert m.name == F.JOINT and "s_t" not in m.names and m.options == {}
    q, m = built(separate_curves=True, trail_scale=True)
    assert m.name == F.JOINT and m.names[-1] == "s_t" and m.options == {"trail_scale": True}
    for p in ({"surface": "road", "separate_curves": True, "trail_scale": True},
              {"sport": "ride", "surface": "both", "separate_curves": True, "trail_scale": True}):  # fmt: skip
        q = F.normalize(p)
        assert (q["separate_curves"], q["trail_scale"]) == (False, False)


def test_road_and_trail_by_default_is_one_curve(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    jj.seed_joint(tmp_path, n=3)
    fid = fit_kind.run(jj.Ctx(tmp_path, BOTH))["fit_id"]
    meta = F.read_meta(tmp_path, "me", fid)
    assert meta["model"]["name"] == "run_gap" and F.load_fit(tmp_path, "me", fid).names == RunGapModel().names
    assert "surfaces" not in meta and not (F.fit_dir(tmp_path, "me", fid) / "curve_trail.npz").exists()


def test_the_fit_recovers_s_t(scaled):
    root, _, _, fid = scaled
    f = F.load_fit(root, "me", fid)
    assert f.model_name == F.JOINT and f.model_options == {"trail_scale": True} and "s_t" in f.free
    assert f.theta[-1] == pytest.approx(S_T, abs=0.04)
    assert np.allclose(f.theta[8:11], jj.TRAIL_CURVE, rtol=0.2)
    assert F.model_for(f).names == f.names
    assert F.read_meta(root, "me", fid)["params"]["trail_scale"] is True


def test_parameters_view_shows_s_t(scaled, client):
    root, _, _, fid = scaled
    s = client.get(f"/api/p/me/fits/{fid}").json()
    p = {x["name"]: x for x in s["params"]}["s_t"]
    assert p["label"] == "Trail effort at flat (× road)" and p["color"] and p["interval_str"]
    assert s["params_note"].startswith("s_t = 1: trail costs as much as road") and "trail offset" in s["params_note"]
    eq = s["equations"]
    assert r"\textcolor{" + p["color"] + r"}{s_{\mathrm{t}}}}\,v\,f_{\mathrm{t}}(g)" in eq["latex"]
    assert {r["name"]: r for r in eq["params"]}["s_t"]["unit"] == "×"
    assert "trail effort factor s_t" in next(i["value"] for i in s["info"] if i["label"] == "Sport")
    # flat trail running at v is effort s_t v: steady HR on trail is above road's by the offset and k (s_t - 1) v
    der = {d["key"]: float(d["value_str"].split()[0]) for d in s["derived"] if d["value_str"].endswith("bpm")}
    f = F.load_fit(root, "me", fid)
    gap = der["HR_10_trail"] - der["HR_10"] - der["trail_offset"]
    assert gap == pytest.approx(f.theta[0] * (f.theta[-1] - 1) * 1609.344 / 600, abs=0.2) and gap > 3


def test_gap_and_best_efforts_stay_grade_only(scaled, client):
    """GAP is speed times the trail grade curve, without s_t; Best efforts' effort the same."""
    root, _, trail, fid = scaled
    f = F.load_fit(root, "me", fid)
    m = RunGapSurfacesModel(trail_scale=True)
    v = F.session_under_fit(root, "me", fid, trail[0])
    s = client.get(f"/api/p/me/fits/{fid}/sessions/{trail[0]}").json()
    gap = np.array([np.nan if x is None else x for x in next(i for i in s["inputs"] if i["key"] == "gap")["values"]])
    ch = v["full"].channels
    ok = np.isfinite(gap) & (ch["v"] > 1)
    assert np.allclose(gap[ok], 1609.344 / (ch["v"] * m.grade_factor(f.theta, ch["g"], "trail"))[ok] / 60, rtol=1e-6)
    src = EF.Source(root, "me", fid)
    t = src.session(trail[0])
    assert np.allclose(src.effort(t), t.channels["v"] * src.factor(f.theta, t.channels["g"], "trail"))


def test_modeled_hr_includes_s_t(scaled):
    """Predict on a flat trail route at a set baseline: above road by k (s_t - 1) v once settled."""
    root, _, _, fid = scaled
    road, trail = (FitCtx(root, "me", "run", fid, g) for g in ("road", "trail"))
    t = np.arange(0, 1800.0)
    s = fx.make_session(t, np.full(len(t), np.nan), {"v": np.full(len(t), 2.5), "g": np.zeros(len(t))})
    end = {k: pr.predict_hr(c.model, c.fit, c.mark(s), date(2026, 9, 20), baseline=110.0).draws[:, -1].mean()
           for k, c in (("road", road), ("trail", trail))}  # fmt: skip
    k, s_t = road.fit.theta[0], road.fit.theta[-1]
    assert end["trail"] - end["road"] == pytest.approx(k * (s_t - 1) * 2.5, rel=0.05)


def test_rolling_fit_with_s_t(scaled):
    """Every window fits s_t; the option is part of the cache key, so the windows of a fit without it are not
    reused."""
    root = scaled[0]
    params = {**BOTH, "separate_curves": True, "window": {"kind": "boxcar", "days": 14, "until": jj.UNTIL},
              "grid": {"from": "2026-09-10", "to": "2026-09-12", "step_days": 2}}  # fmt: skip
    plain = jj.Ctx(root, params)
    rolling_fit.run(plain)
    ctx = jj.Ctx(root, {**params, "trail_scale": True})
    fid = rolling_fit.run(ctx)["fit_id"]
    wins = [e for e in ctx.events if e["type"] == "window"]
    assert len(wins) == 2 and not any(w["cached"] for w in wins)
    assert all(w["names"][-1] == "s_t" and abs(w["theta"][-1] - S_T) < 0.08 for w in wins)
    assert all("s_t" not in w["names"] for w in plain.events if w["type"] == "window")
    assert F.load_fit(root, "me", fid).model_options == {"trail_scale": True}


def test_joint_fits_from_before_the_options_still_open(scaled, client):
    """A joint fit stored before the options existed: no trail_scale or separate_curves in its request, no options
    in its model. It opens without s_t, and its refit stays joint."""
    root = scaled[0]
    fid = fit_kind.run(jj.Ctx(root, {**BOTH, "separate_curves": True}))["fit_id"]
    d = F.fit_dir(root, "me", fid)
    meta = read_json(d / "meta.json")
    for k in ("separate_curves", "trail_scale"):
        del meta["params"][k]
    write_json(d / "meta.json", meta)
    assert read_json(d / "result.json")["model"] == {"name": F.JOINT, "version": 1, "options": {}}
    s = client.get(f"/api/p/me/fits/{fid}").json()
    assert "s_t" not in [p["name"] for p in s["params"]] and s["params_note"] is None
    assert "param=s_t" not in s["equations"]["latex"] and "a grade curve each" in str(s["info"])
    assert "s_t" not in str(s["info"])
    again = F.normalize(F.refit_request(F.read_meta(root, "me", fid)))
    assert again["separate_curves"] is True and again["trail_scale"] is False
