"""A track with far more points than can be drawn: the browser gets a thinned copy, the numbers do not change."""

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.server import display
from mikes_app.server.app import create_app
from mikes_app.store.profiles import create_profile

N = 20_000


def dense_gpx(n):
    s = np.arange(n, dtype=float)
    lat = 44.0 + s * 6.0e-6 + 2.0e-4 * np.sin(s / 900.0)
    lon = -73.0 + s * 9.0e-6
    ele = 300.0 + 120.0 * np.sin(s / 2500.0)
    pts = "".join(f'<trkpt lat="{a:.7f}" lon="{b:.7f}"><ele>{z:.1f}</ele></trkpt>' for a, b, z in zip(lat, lon, ele))
    return f'<?xml version="1.0"?><gpx version="1.1" creator="test"><trk><name>Dense</name><trkseg>{pts}</trkseg></trk></gpx>'


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    with TestClient(create_app(tmp_path)) as c:
        yield c


def answers(client, rid):
    detail = client.get(f"/api/p/me/routes/{rid}").json()
    plan = client.post(f"/api/p/me/routes/{rid}/plan", json={"colour": "grade", "target": {"field": "gap", "text": "9:30"}}).json()
    return detail, plan


def test_arrays_for_drawing_are_thinned_and_every_number_is_unchanged(client, monkeypatch):
    rid = client.post("/api/p/me/routes", files={"file": ("dense.gpx", dense_gpx(N).encode())}).json()["id"]
    detail, plan = answers(client, rid)
    monkeypatch.setattr(display, "MAX_POINTS", 10**9)
    full_detail, full_plan = answers(client, rid)

    limit = 8000
    assert len(full_detail["track"]["lat"]) == N and len(detail["track"]["lat"]) == limit
    for key in ("lat", "lon", "dist_m", "ele_m", "dist_disp", "ele_disp"):
        assert len(detail["track"][key]) == limit
        assert detail["track"][key][0] == full_detail["track"][key][0]
        assert detail["track"][key][-1] == full_detail["track"][key][-1]
    assert len(plan["track"]["lat"]) == len(plan["map_colour"]["scalar"]) == limit
    for strip, full in zip(plan["strips"], full_plan["strips"]):
        assert len(strip["x"]) <= limit < len(full["x"])
        assert all(len(s["y"]) == len(strip["x"]) for s in strip["series"])
        assert strip["x"][0] == full["x"][0] and strip["x"][-1] == full["x"][-1]

    for key in ("distance_m", "gain_m", "distance_str", "gain_str"):
        assert detail[key] == full_detail[key]
    for key in ("metrics", "targets", "splits", "notes"):
        assert plan[key] == full_plan[key]


def test_a_short_track_is_sent_whole(client):
    rid = client.post("/api/p/me/routes", files={"file": ("dense.gpx", dense_gpx(500).encode())}).json()["id"]
    detail, plan = answers(client, rid)
    assert len(detail["track"]["lat"]) == len(plan["track"]["lat"]) == 500
