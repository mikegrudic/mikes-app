"""A recorded activity sent to the route list: its GPS track with the recorded times, once per activity."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel import sessions as S

from mikes_app.core.gpx import read_gpx
from mikes_app.server import routes_routes
from mikes_app.server.app import create_app
from mikes_app.server.display import MAX_POINTS
from mikes_app.server.routes_activities import date_str
from mikes_app.store import activities as A
from mikes_app.store import routes as store
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("activity_fixtures", Path(__file__).with_name("test_activities_api.py"))
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

START_LL = (42.1, -74.2)


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    return tmp_path


@pytest.fixture
def client(root):
    with TestClient(create_app(root)) as c:
        c.root = root
        yield c


def add(root, name, data):
    (row,) = A.add_files(root, "me", [(name, data)])["added"]
    return row["id"]


def send(client, aid, status=200):
    r = client.post("/api/p/me/routes/from-activity", json={"aid": aid})
    assert r.status_code == status, r.text
    return r.json()


def test_a_run_becomes_a_timed_route(client):
    aid = add(client.root, "1_ACTIVITY.fit", fx.synth_run(1, fx.T0, minutes=20, start_ll=START_LL, no_fix=5))
    out = send(client, aid)
    assert out["source"] == "activity" and not out["existing"]
    when = date_str(fx.T0.isoformat())
    assert out["name"] == f"{when[:10]} Run (road)"

    route = store.get_route(client.root, "me", out["id"])
    assert route["metadata"]["activity"] == aid
    assert route["metadata"]["info"] == [{"label": "From activity", "value": f"{when} Run (road)"}]
    detail = client.get(f"/api/p/me/routes/{out['id']}").json()
    assert detail["info"] == route["metadata"]["info"]

    # every record with a fix, at its recorded time and elevation
    _, cols = S.decode_cached(A.raw_path(client.root, "me", aid), A.session_cache(client.root, "me"))
    track, _ = read_gpx(client.get(f"/api/p/me/routes/{out['id']}/gpx").content)
    fix = np.isfinite(cols["position_lat"])
    assert fix.sum() == len(cols["timestamp"]) - 5 == len(track.lat)
    np.testing.assert_array_equal(track.lat, cols["position_lat"][fix] * A.DEG_PER_SEMICIRCLE)
    np.testing.assert_array_equal(track.time, cols["timestamp"][fix])
    np.testing.assert_array_equal(track.ele, cols["enhanced_altitude"][fix])
    assert track.lon[0] == pytest.approx(START_LL[1], abs=1e-6)

    # the place, when the library has one, ends the name
    row = A.get_activity(client.root, "me", aid)
    client.delete(f"/api/p/me/routes/{out['id']}")
    orig = routes_routes.activities.get_activity
    try:
        routes_routes.activities.get_activity = lambda *a: {**row, "place": "Phoenicia"}
        assert send(client, aid)["name"] == f"{when[:10]} Run (road), Phoenicia"
    finally:
        routes_routes.activities.get_activity = orig


def test_sending_twice_gives_the_same_route(client):
    aid = add(client.root, "1_ACTIVITY.fit", fx.synth_run(1, fx.T0, start_ll=START_LL))
    first = send(client, aid)
    again = send(client, aid)
    assert again["existing"] and again["id"] == first["id"]
    assert [r["id"] for r in client.get("/api/p/me/routes").json()["routes"]] == [first["id"]]
    client.patch(f"/api/p/me/routes/{first['id']}", json={"name": "Renamed"})
    assert send(client, aid)["id"] == first["id"]  # found by the activity id, not the name


def test_without_gps_or_elevation_it_is_refused(client):
    ride = add(client.root, "2_ACTIVITY.fit", fx.synth_ride(0, fx.T0))
    assert "no GPS track" in send(client, ride, 400)["error"]
    run = add(client.root, "3_ACTIVITY.fit", fx.synth_run(3, fx.T0))  # no position recorded
    assert "no GPS track" in send(client, run, 400)["error"]
    t = np.arange(0.0, 600.0, 2.0)
    flat = fx.activity_fit(t, np.full(len(t), 120.0), start=fx.T0 + timedelta(hours=5), speed=np.full(len(t), 3.0),
                           position=(START_LL[0] + 3.0 * t / 111_320, np.full(len(t), START_LL[1])))  # fmt: skip
    assert "no elevation" in send(client, add(client.root, "4_ACTIVITY.fit", flat), 400)["error"]
    assert send(client, "999", 404)
    assert client.get("/api/p/me/routes").json()["routes"] == []


def test_the_plan_shows_the_recorded_times(client):
    aid = add(client.root, "1_ACTIVITY.fit", fx.synth_run(1, fx.T0, minutes=30, start_ll=START_LL))
    rid = send(client, aid)["id"]
    j = client.post(f"/api/p/me/routes/{rid}/plan", json={"overlay": True}).json()
    assert j["has_times"]
    metrics = {m["key"]: m for m in j["metrics"]}
    elapsed = j["recorded"]["rows"][0]
    assert elapsed["key"] == "elapsed" and elapsed["time"]["value"] == pytest.approx(30 * 60 - 2)  # a record every 2 s
    assert metrics["time"]["value"] == elapsed["time"]["value"]  # the default target: the recording's time
    pace = next(s for s in j["strips"] if s["key"] == "pace")
    assert [s["label"] for s in pace["series"]] == ["Plan", "Actual (GPX)"]
    assert j["splits"]["rows"][0]["actual"] is not None


def test_four_hours_at_one_second(client):
    aid = add(client.root, "1_ACTIVITY.fit", fx.synth_run(4, fx.T0, minutes=240, step=1.0, start_ll=START_LL))
    rid = send(client, aid)["id"]
    detail = client.get(f"/api/p/me/routes/{rid}").json()
    assert len(detail["track"]["lat"]) == MAX_POINTS < 4 * 3600
    j = client.post(f"/api/p/me/routes/{rid}/plan", json={"overlay": True}).json()
    assert j["has_times"]
    assert j["recorded"]["rows"][0]["time"]["value"] == 4 * 3600 - 1
    assert all(len(s["x"]) <= MAX_POINTS for s in j["strips"])
    assert len(j["track"]["lat"]) == MAX_POINTS
