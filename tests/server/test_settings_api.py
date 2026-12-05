"""The profile's smoothing lengths: one stored copy each, followed by the planner, the route list, searches and the
running model; a stored fit keeps the grade window it was made with."""

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core.gpx import read_gpx
from mikes_app.core.pacing import build_profile, total_gain
from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json
from mikes_app.store.profiles import create_profile, get_settings, update_settings

DATA = Path(__file__).parent.parent / "data"
ESC = DATA / "Escarpment_Race.gpx"

_spec = importlib.util.spec_from_file_location("activity_fixtures", Path(__file__).with_name("test_activities_api.py"))
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)


@pytest.fixture
def client(tmp_path, monkeypatch):
    create_profile(tmp_path, "Me", pid="me")
    app = create_app(tmp_path)
    monkeypatch.setattr(app.state.runner, "_spawn", lambda d: None)
    with TestClient(app) as c:
        c.root = tmp_path
        yield c


def test_round_trip_and_validation(client):
    r = client.get("/api/p/me/settings").json()
    lengths = {"route_smooth_m": 30.0, "search_smooth_m": 50.0, "grade_half_m": 20.0}
    assert {k: r["settings"][k] for k in lengths} == lengths
    assert [f["key"] for f in r["fields"]][:3] == ["route_smooth_m", "search_smooth_m", "grade_half_m"]
    assert all(f["unit"] == "m" and f["help"] and f["label"] for f in r["fields"][:3])
    r = client.put("/api/p/me/settings", json={"search_smooth_m": 75}).json()
    assert {k: r["settings"][k] for k in lengths} == {**lengths, "search_smooth_m": 75.0}
    assert client.get("/api/p/me/settings").json()["settings"]["search_smooth_m"] == 75.0
    assert client.put("/api/p/me/settings", json={"grade_half_m": 0}).status_code in (400, 422)
    assert client.put("/api/p/me/settings", json={"route_smooth_m": -1}).status_code in (400, 422)
    # one copy, in profile.json
    assert read_json(client.root / "profiles/me/profile.json")["settings"]["search_smooth_m"] == 75.0


def test_planner_and_route_list_follow_the_route_setting(client):
    rid = client.post("/api/p/me/routes", files={"file": (ESC.name, ESC.read_bytes())}).json()["id"]
    track, _ = read_gpx(ESC)
    want = {m: total_gain(build_profile(track, smoothing_m=m)) for m in (30.0, 120.0)}
    gains = {}
    for m in (30.0, 120.0):
        client.put("/api/p/me/settings", json={"route_smooth_m": m})
        p = client.post(f"/api/p/me/routes/{rid}/plan", json={}).json()
        gain = next(x for x in p["metrics"] if x["key"] == "gain")["value"]
        assert gain == pytest.approx(want[m], rel=1e-12) and p["smoothing_m"] == m
        (row,) = client.get("/api/p/me/routes").json()["routes"]
        assert row["gain_m"] == pytest.approx(want[m], rel=1e-12)
        det = client.get(f"/api/p/me/routes/{rid}").json()
        assert det["gain_m"] == pytest.approx(want[m], rel=1e-12)
        assert np.allclose(det["track"]["ele_m"], build_profile(track, smoothing_m=m).elevation)
        gains[m] = gain
    assert gains[120.0] < gains[30.0]
    # a smoothing sent with the plan is not a plan setting any more
    p = client.post(f"/api/p/me/routes/{rid}/plan", json={"smoothing_m": 0}).json()
    assert p["smoothing_m"] == 120.0


def test_search_receives_the_search_setting(client):
    pytest.importorskip("mikes_app.store.curves")
    client.put("/api/p/me/settings", json={"search_smooth_m": 80})
    body = {"start": [[42.0, -74.0]], "distance": 5}
    j = client.post("/api/p/me/finder/search", json=body).json()
    p = read_json(client.root / "profiles/me/jobs" / j["id"] / "request.json")["params"]
    assert p["kwargs"]["smooth_m"] == 80
    assert {r["label"]: r["value"] for r in p["settings"]}["Smoothing (m)"] == "80 m"
    # sicko still overrides it for that search
    j = client.post("/api/p/me/finder/search", json={**body, "sicko": True}).json()
    assert read_json(client.root / "profiles/me/jobs" / j["id"] / "request.json")["params"]["kwargs"]["smooth_m"] == 0


class Ctx:
    def __init__(self, root, params):
        self.data_root, self.pid, self.params = root, "me", params
        self.job_dir = root / "jobs-scratch"

    def emit(self, event):
        json.dumps(event, default=lambda x: x.tolist())

    def should_stop(self):
        return False

    def log(self, msg):
        pass


def test_sessions_load_with_the_model_window(client):
    (aid,) = fx.seed_runs(client.root, "me", 1)
    assert A.load_session(client.root, "me", aid).grade_half_m == 20.0
    update_settings(client.root, "me", grade_half_m=45.0)
    assert A.load_session(client.root, "me", aid).grade_half_m == 45.0
    g45 = client.get(f"/api/p/me/activities/{aid}/series").json()["grade"]
    update_settings(client.root, "me", grade_half_m=5.0)
    g5 = client.get(f"/api/p/me/activities/{aid}/series").json()["grade"]
    assert np.std(np.diff(g5)) > np.std(np.diff(g45))  # a narrower window: a noisier grade


def test_a_fit_keeps_and_uses_its_own_window(client, monkeypatch):
    root = client.root
    ids = fx.seed_runs(root, "me", 5)
    update_settings(root, "me", grade_half_m=35.0)
    p = {"slow": False, "n_boot": 0, "cv": False, "compare": False, "window": {"kind": "single"}, "ids": ids[:4]}
    fid = fit_kind.run(Ctx(root, p))["fit_id"]
    meta = F.read_meta(root, "me", fid)
    assert meta["params"]["grade_half_m"] == 35.0

    (row,) = client.get("/api/p/me/fits").json()["fits"]
    assert row["grade_half_m"] == 35.0 and not row["grade_differs"]
    update_settings(root, "me", grade_half_m=12.0)
    (row,) = client.get("/api/p/me/fits").json()["fits"]
    assert row["grade_differs"] and "35" in row["grade_note"] and "12" in row["grade_note"]
    info = {r["label"]: r["value"] for r in client.get(f"/api/p/me/fits/{fid}").json()["info"]}
    assert info["Grade window"].startswith("±35 m (made with")

    seen = []
    real = A.load_session
    monkeypatch.setattr(
        A, "load_session", lambda r, pid, aid, g=None, sp=None: seen.append(g) or real(r, pid, aid, g, sp)
    )
    assert F.session_under_fit(root, "me", fid, ids[4])["session"].grade_half_m == 35.0
    client.get(f"/api/p/me/fits/{fid}/sessions")  # per-session errors
    arrival = F.on_arrival(root, "me", [ids[4]])  # a forecast for an activity the fit has not seen
    assert arrival["forecasts"]
    assert F.refit_request(meta)["grade_half_m"] is None  # a refit is a new fit: it takes the setting of the day
    assert seen and set(seen) == {35.0}
    assert get_settings(root, "me")["grade_half_m"] == 12.0


def test_rolling_cache_is_keyed_by_the_window(client):
    from mikes_app.jobs.kinds import rolling_fit

    root = client.root
    fx.seed_runs(root, "me", 6, every_days=2)
    p = {"slow": False, "window": {"kind": "boxcar", "days": 6, "until": "2026-09-12"},
         "grid": {"from": "2026-09-09", "step_days": 3}}  # fmt: skip
    first = rolling_fit.run(Ctx(root, p))
    assert first["n_computed"] == first["n_windows"]
    assert rolling_fit.run(Ctx(root, p))["n_computed"] == 0
    update_settings(root, "me", grade_half_m=40.0)
    assert rolling_fit.run(Ctx(root, p))["n_computed"] == first["n_windows"]
