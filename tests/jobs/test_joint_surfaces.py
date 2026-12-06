"""Joint road + trail fits ("Road + trail"): the fit and rolling fit jobs, the views that use a grade curve, and
old "both" fits, which fitted one shared curve (run_gap), still opening as before. Synthetic runs: road on one
grade curve, trail on a flatter one with baselines about 6 bpm higher."""

import importlib.util
import json
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.models import RunGapModel, RunGapSurfacesModel

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server.app import create_app
from mikes_app.server.routes_predict import FitCtx
from mikes_app.store import activities as A
from mikes_app.store import curves as curve_store
from mikes_app.store import efforts as EF
from mikes_app.store import fits as F
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

TRAIL_CURVE = np.array([2.0, 9.0, 8.0])  # flatter than fx.RUN_THETA's (4, 15, 14)
TRAIL_THETA = np.r_[fx.RUN_THETA[:5], TRAIL_CURVE]
OFFSET = 6.0
UNTIL = "2026-09-30"
FAST = {"slow": False, "n_boot": 6, "workers": 1, "compare": False}


class Ctx:
    def __init__(self, root, params, pid="me"):
        self.data_root, self.pid, self.params = root, pid, params
        self.job_dir = root / "profiles" / pid / "jobs" / f"j{time.monotonic_ns()}"
        self.job_dir.mkdir(parents=True)
        self.events = []

    def emit(self, event):
        self.events.append(json.loads(json.dumps(event, default=lambda x: x.tolist())))

    def should_stop(self):
        return False

    def log(self, msg):
        pass


def seed_joint(root, n=6):
    """n road runs and n trail runs, alternating days; returns (road ids, trail ids)."""
    files = []
    for i in range(n):
        day = fx.T0 + timedelta(days=2 * i)
        files.append((f"{2000 + i}_ACTIVITY.fit", fx.synth_run(i, day, minutes=30, h=100 + i % 3)))
        files.append((f"{3000 + i}_ACTIVITY.fit", fx.synth_run(50 + i, day + timedelta(days=1), minutes=30,
                                                               h=100 + OFFSET + i % 3, theta=TRAIL_THETA,
                                                               sub_sport="trail")))  # fmt: skip
    out = A.add_files(root, "me", files)
    assert not out["skipped"], out["skipped"]
    ids = sorted(r["id"] for r in out["added"])
    return [a for a in ids if a.startswith("2")], [a for a in ids if a.startswith("3")]


@pytest.fixture(scope="module")
def joint(tmp_path_factory):
    """A data root with road and trail runs and a joint fit of them (bootstrap ensemble, 32 draws: enough for a
    68 % band)."""
    root = tmp_path_factory.mktemp("joint")
    create_profile(root, "Me", pid="me")
    road, trail = seed_joint(root)
    ctx = Ctx(root, {**FAST, "n_boot": 32, "surface": "both", "window": {"kind": "single", "until": UNTIL}})
    fid = fit_kind.run(ctx)["fit_id"]
    return root, road, trail, fid


@pytest.fixture(scope="module")
def client(joint):
    with TestClient(create_app(joint[0])) as c:
        yield c


def test_road_and_trail_fit_the_joint_model(joint):
    root, road, trail, fid = joint
    meta = F.read_meta(root, "me", fid)
    f = F.load_fit(root, "me", fid)
    assert meta["surface"] == "both" and meta["model"]["name"] == f.model_name == "run_gap_surfaces"
    assert meta["surfaces"] == {**{a: "road" for a in road}, **{a: "trail" for a in trail}}
    assert set(meta["heldout_by_surface"]) == {"road", "trail"} and meta["heldout_by_surface"]["trail"]["rms"] < 2
    assert {"a_t", "b_t", "c_t"} <= set(f.free)
    assert np.allclose(f.theta[[0, 5, 6, 7]], fx.RUN_THETA[[0, 5, 6, 7]], rtol=0.15)
    assert np.allclose(f.theta[8:], TRAIL_CURVE, rtol=0.2)
    d = F.fit_dir(root, "me", fid)
    with np.load(d / "curve.npz") as road_tab, np.load(d / "curve_trail.npz") as trail_tab:
        m = RunGapSurfacesModel()
        assert np.allclose(road_tab["f"], m.grade_factor(f.theta, road_tab["grade_pct"]))
        assert np.allclose(trail_tab["f"], m.grade_factor(f.theta, trail_tab["grade_pct"], "trail"))
        assert trail_tab["draws"].shape[0] == 32
    with np.load(d / "h_typ_by.npz") as z:
        assert float(z["trail_hat"]) - float(z["road_hat"]) == pytest.approx(OFFSET, abs=1.5)
        assert z["road"].shape == z["trail"].shape == (32,)


def test_parameters_view_reports_each_surface(joint, client):
    root, _, _, fid = joint
    s = client.get(f"/api/p/me/fits/{fid}").json()
    der = {d["key"]: d for d in s["derived"]}
    assert {"HR_10", "HR_10_trail", "f_up10_trail", "trail_offset"} <= set(der)
    assert der["HR_10"]["label"] == "Steady HR at 10:00 /mi GAP, road"
    assert der["HR_10_trail"]["label"] == "Steady HR at 10:00 /mi GAP, trail"
    off = der["trail_offset"]
    assert off["label"].startswith("Trail offset") and off["interval"] is not None
    with np.load(F.fit_dir(root, "me", fid) / "h_typ_by.npz") as z:
        assert float(off["value_str"].split()[0]) == pytest.approx(float(z["trail_hat"] - z["road_hat"]), abs=0.05)
    # same dynamics on both surfaces: flat-ground steady HR differs by the offset
    hr = {k: float(der[k]["value_str"].split()[0]) for k in ("HR_10", "HR_10_trail")}
    assert hr["HR_10_trail"] - hr["HR_10"] == pytest.approx(float(off["value_str"].split()[0]), abs=0.15)
    eq = s["equations"]
    assert r"f_{\mathrm{t}}(g)" in eq["latex"] and "param=a_t" in eq["latex"]
    rows = {r["name"]: r for r in eq["params"]}
    assert rows["a_t"]["label"] == "Trail grade, linear term" and rows["a_t"]["color"] != rows["a"]["color"]
    assert "road_str" in s["comparison"][0] and "trail_str" in s["comparison"][0]
    assert "road" in next(i["value"] for i in s["info"] if i["label"] == "Held-out error")
    assert s["response"]["title"].startswith("Steady-state heart rate on road")


def test_grade_adjustment_view_and_publishing_either_curve(joint, client):
    root, _, _, fid = joint
    c = client.get(f"/api/p/me/fits/{fid}/curve").json()
    assert set(c["curves"]) == {"road", "trail"}
    assert c["curves"]["road"]["f"] == c["f"] and c["curves"]["trail"]["f"] != c["f"]
    for k in ("lo68", "hi68", "minutes"):
        assert len(c["curves"]["trail"][k]) == len(c["curves"]["trail"]["grade"])
    r = client.post(f"/api/p/me/fits/{fid}/publish", json={"name": "trail mine", "surface": "trail",
                                                           "make_current": True, "curve": "trail"}).json()  # fmt: skip
    assert r["current"]["trail"] == r["curve"]["id"] and r["current"]["road"] == "strava"
    gc = curve_store.load_curve(root, "me", r["curve"]["id"])
    with np.load(F.fit_dir(root, "me", fid) / "curve_trail.npz") as z:
        assert np.allclose(gc.f, z["f"]) and gc.meta["fit_curve"] == "trail"
    pub = client.get(f"/api/p/me/fits/{fid}/curve").json()["published"]
    assert pub[-1]["curve"] == "trail" and pub[-1]["surface"] == "trail"
    road = client.post(f"/api/p/me/fits/{fid}/publish", json={"name": "road mine", "surface": "road"}).json()
    with np.load(F.fit_dir(root, "me", fid) / "curve.npz") as z:
        assert np.allclose(curve_store.load_curve(root, "me", road["curve"]["id"]).f, z["f"])
    assert client.post(f"/api/p/me/fits/{fid}/publish", json={"name": "x", "curve": "gravel"}).status_code == 400


def test_each_run_takes_its_surfaces_curve(joint, client):
    """The session view's GAP, the Sessions table and Best efforts: a trail run on the trail curve."""
    root, road, trail, fid = joint
    f = F.load_fit(root, "me", fid)
    m = RunGapSurfacesModel()
    for aid, surface in ((road[0], "road"), (trail[0], "trail")):
        v = F.session_under_fit(root, "me", fid, aid)
        assert v["surface"] == surface and F.surface_of(v["session"]) == surface
        s = client.get(f"/api/p/me/fits/{fid}/sessions/{aid}").json()
        gap = np.array(
            [x if x is not None else np.nan for x in next(i for i in s["inputs"] if i["key"] == "gap")["values"]]
        )
        ch = v["full"].channels
        sec = 1609.344 / (ch["v"] * m.grade_factor(f.theta, ch["g"], surface))  # s per mile
        ok = np.isfinite(gap) & (ch["v"] > 1)
        assert np.allclose(gap[ok], sec[ok] / 60, rtol=1e-6)
        src = EF.Source(root, "me", fid)
        sess = src.session(aid)
        assert F.surface_of(sess) == surface
        assert np.allclose(src.effort(sess), sess.channels["v"] * src.factor(f.theta, sess.channels["g"], surface))
    perf = {p["id"]: p for p in F.performance(root, "me", fid)}
    assert all(perf[a]["in_fit"] and perf[a]["rms"] < 2 for a in road + trail)
    # under the joint fit, a trail run counts its own curve in Best efforts
    src = EF.Source(root, "me", fid)
    t = src.session(trail[1])
    assert not np.allclose(src.effort(t), t.channels["v"] * src.factor(f.theta, t.channels["g"], "road"))


def test_the_other_views_open(joint, client):
    """Sessions, a session's statistics (GAP on its own curve), Best efforts and Calibration under a joint fit."""
    root, _, trail, fid = joint
    assert len(client.get(f"/api/p/me/fits/{fid}/sessions").json()["sessions"]) == 12
    st = client.get(f"/api/p/me/fits/{fid}/sessions/{trail[0]}/stats").json()["values"]
    src = EF.Source(root, "me", fid)
    s = src.session(trail[0])
    assert st["gap_speed"] == pytest.approx(np.average(src.effort(s), weights=np.where(s.dt > 0, s.dt, 0)), rel=0.02)
    assert client.get(f"/api/p/me/fits/{fid}/efforts").status_code == 200
    assert client.get(f"/api/p/me/fits/{fid}/calibration").json()["trend"] is not None


def test_a_surface_change_after_the_fit(joint):
    """A run of the fit is shown as the fit had it; the efforts cache tracks the surface now."""
    root, road, _, fid = joint
    src = EF.Source(root, "me", fid)
    before = src.fingerprint(road[1])
    A.annotate(root, "me", road[1], surface="trail")
    try:
        assert F.session_under_fit(root, "me", fid, road[1])["surface"] == "road"
        assert EF.Source(root, "me", fid).fingerprint(road[1]) != before
    finally:
        A.annotate(root, "me", road[1], surface=None)


def test_predict_on_a_surface(joint, client):
    root, _, _, fid = joint
    fits = client.get("/api/p/me/predict/fits?sport=run").json()["fits"]
    assert next(f for f in fits if f["id"] == fid)["joint"]
    b = {g: client.get(f"/api/p/me/predict/baseline?fit={fid}&date=2026-09-20&surface={g}").json() for g in
         ("road", "trail")}  # fmt: skip
    assert b["trail"]["mean"] - b["road"]["mean"] == pytest.approx(OFFSET, abs=2.5) and "trail" in b["trail"]["detail"]
    w = client.post("/api/p/me/predict", json={"source": {"kind": "workout", "sport": "run", "text": "10min easy\n"},
                                               "fit": fid, "date": "2026-09-20"})  # fmt: skip
    assert w.status_code == 200 and any(n.startswith("Run on road") for n in w.json()["notes"])
    road, trail = (FitCtx(root, "me", "run", fid, g) for g in ("road", "trail"))
    when = date(2026, 9, 20)
    gap = trail.forecast(when)["mean"] - road.forecast(when)["mean"]
    assert gap == pytest.approx(OFFSET, abs=2.5)
    t = np.arange(0, 1200.0)
    hr = np.full(len(t), np.nan)
    s = fx.make_session(t, hr, {"v": np.full(len(t), 2.5), "g": np.full(len(t), 10.0)})
    from mikes_app.core import predict as pr

    up = {k: pr.predict_hr(c.model, c.fit, c.mark(s), when, baseline=110.0).draws[:, -1].mean() for k, c in
          (("road", road), ("trail", trail))}  # fmt: skip
    assert up["road"] > up["trail"] + 3  # the trail curve is flatter uphill


def test_rolling_joint_fit_shows_the_trail_offset(joint, client):
    root = joint[0]
    params = {**FAST, "n_boot": 0, "surface": "both", "window": {"kind": "boxcar", "days": 14, "until": UNTIL},
              "grid": {"from": "2026-09-08", "to": "2026-09-12", "step_days": 2}}  # fmt: skip
    ctx = Ctx(root, params)
    fid = rolling_fit.run(ctx)["fit_id"]
    wins = [e for e in ctx.events if e["type"] == "window"]
    assert len(wins) == 3 and all("trail_offset" in w["derived"] for w in wins)
    assert all(abs(w["derived"]["trail_offset"] - OFFSET) < 3 for w in wins)
    meta = F.read_meta(root, "me", fid)
    assert meta["model"]["name"] == "run_gap_surfaces" and set(meta["heldout_by_surface"]) == {"road", "trail"}
    tr = client.get(f"/api/p/me/fits/{fid}/trends").json()
    q = {x["key"]: x for x in tr["rolling"]["derived"]}
    assert q["trail_offset"]["label"].startswith("Trail offset") and len(q["trail_offset"]["mid"]) == 3
    # the rerun hits the cache and gives the same windows
    again = Ctx(root, params)
    rolling_fit.run(again)
    w2 = [e for e in again.events if e["type"] == "window"]
    assert all(w["cached"] for w in w2) and [w["derived"] for w in w2] == [w["derived"] for w in wins]
    # a run's surface set by hand changes the windows that hold it, and only those
    A.annotate(root, "me", "3005", surface="road")  # 2026-09-12
    try:
        third = Ctx(root, params)
        rolling_fit.run(third)
        assert [w["cached"] for w in third.events if w["type"] == "window"] == [False, True, True]
    finally:
        A.annotate(root, "me", "3005", surface=None)


def test_joint_fit_of_one_surface_holds_the_other_curve(joint):
    root, road, _, _ = joint
    ctx = Ctx(root, {**FAST, "ids": road, "surface": "both", "window": {"kind": "single", "until": UNTIL}})
    fid = fit_kind.run(ctx)["fit_id"]
    f = F.load_fit(root, "me", fid)
    assert f.model_name == "run_gap_surfaces" and f.options["fix"]["a_t"] == 3.0 and "a_t" not in f.free
    d = F.fit_dir(root, "me", fid)
    assert (d / "curve.npz").is_file() and not (d / "curve_trail.npz").is_file() and not (d / "h_typ_by.npz").exists()


def test_old_both_fits_still_open(joint, client, monkeypatch):
    """A "both" fit stored before the joint model: run_gap, one curve for every run."""
    root, _, trail, _ = joint
    monkeypatch.setattr(F, "build_model", lambda r, p: RunGapModel())
    ctx = Ctx(root, {**FAST, "surface": "both", "window": {"kind": "single", "until": UNTIL}})
    fid = fit_kind.run(ctx)["fit_id"]
    monkeypatch.undo()
    meta = F.read_meta(root, "me", fid)
    assert meta["model"]["name"] == "run_gap" and "surfaces" not in meta and "heldout_by_surface" not in meta
    s = client.get(f"/api/p/me/fits/{fid}").json()
    assert [d["key"] for d in s["derived"]][:2] == ["HR_10", "HR_8"] and "trail_offset" not in str(s["derived"])
    assert r"f_{\mathrm{t}}" not in s["equations"]["latex"] and "trail_str" not in s["comparison"][0]
    c = client.get(f"/api/p/me/fits/{fid}/curve").json()
    assert "curves" not in c and len(c["f"]) == len(c["grade"])
    f = F.load_fit(root, "me", fid)
    src = EF.Source(root, "me", fid)
    t = src.session(trail[0])  # one curve, whatever the surface
    assert np.allclose(src.effort(t), t.channels["v"] * RunGapModel().grade_factor(f.theta, t.channels["g"]))
    assert client.get(f"/api/p/me/fits/{fid}/sessions/{trail[0]}").status_code == 200
    assert client.post(f"/api/p/me/fits/{fid}/publish", json={"name": "old"}).status_code == 200
    r = client.post(f"/api/p/me/fits/{fid}/publish", json={"name": "old", "curve": "trail"})
    assert r.status_code == 400 and "no trail curve" in r.text
