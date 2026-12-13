"""KML and KMZ files imported into the route list, stored as GPX; the DEM is mocked."""

import io
import zipfile

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core.gpx import read_gpx
from mikes_app.core.pacing import build_profile, total_gain
from mikes_app.server.app import create_app
from mikes_app.store import dem
from mikes_app.store.profiles import create_profile


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    with TestClient(create_app(tmp_path)) as c:
        yield c


def upload(client, data, filename, status=200):
    r = client.post("/api/p/me/routes", files={"file": (filename, data, "application/octet-stream")})
    assert r.status_code == status, r.text
    return r.json()


def kml(alt=True, name="Breakneck loop"):
    k = np.arange(100)
    lat, lon = 41.44 + k * 0.0001, -73.98 + k * 0.0001
    ele = 10.0 + 3.0 * k if alt else np.zeros(100)
    coords = " ".join(f"{b},{a},{c}" for a, b, c in zip(lat, lon, ele))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>Map</name>
<Placemark><name>AID 3</name><Point><coordinates>-73.975,41.445,0</coordinates></Point></Placemark>
<Placemark><name>{name}</name><LineString><tessellate>1</tessellate><altitudeMode>clampToGround</altitudeMode>
<coordinates>{coords}</coordinates></LineString></Placemark></Document></kml>""".encode()


def zipped(data):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("doc.kml", data)
    return buf.getvalue()


def test_kml_with_altitudes(client, monkeypatch):
    monkeypatch.setattr(dem, "elevation", lambda lat, lon: pytest.fail("the file's altitudes should be used"))
    route = upload(client, kml(), "export.kml")
    assert (route["name"], route["format"], route["source"]) == ("Breakneck loop", "kml", "import")
    detail = client.get(f"/api/p/me/routes/{route['id']}").json()
    assert detail["waypoints"] == [{"lat": 41.445, "lon": -73.975, "name": "AID 3", "aid": True}]
    track, _ = read_gpx(client.get(f"/api/p/me/routes/{route['id']}/gpx").content)
    np.testing.assert_array_equal(track.ele, 10.0 + 3.0 * np.arange(100))  # as in the file, not resampled
    assert route["gain_m"] == total_gain(build_profile(track))


def test_kmz_without_altitudes_gets_the_dem(client, monkeypatch):
    calls = []

    def fake(lat, lon):
        calls.append(len(lat))
        return 50.0 + (np.asarray(lat) - 41.44) * 2e4

    monkeypatch.setattr(dem, "elevation", fake)
    route = upload(client, zipped(kml(alt=False)), "My Map.kmz")
    assert route["format"] == "kml" and len(calls) == 1
    track, waypoints = read_gpx(client.get(f"/api/p/me/routes/{route['id']}/gpx").content)
    assert len(track.lat) == calls[0] > 100  # resampled before the fill
    np.testing.assert_allclose(track.ele, 50.0 + (track.lat - 41.44) * 2e4)
    assert [w.name for w in waypoints] == ["AID 3"]
    listed = client.get("/api/p/me/routes").json()["routes"]
    assert [r["format"] for r in listed] == ["kml"]


def test_kml_by_content_whatever_the_name(client, monkeypatch):
    monkeypatch.setattr(dem, "elevation", lambda lat, lon: pytest.fail("not needed"))
    assert upload(client, kml(), "download")["format"] == "kml"
    assert upload(client, zipped(kml()), "download.zip")["format"] == "kml"


def test_dem_failure_stores_nothing(client, monkeypatch):
    def down(lat, lon):
        raise ValueError("This file has no elevation, and the elevation service (3dep) could not be reached")

    monkeypatch.setattr(dem, "elevation", down)
    assert "could not be reached" in upload(client, kml(alt=False), "r.kml", status=400)["error"]
    assert client.get("/api/p/me/routes").json()["routes"] == []


def test_points_only_refused(client):
    data = kml().split(b"<Placemark><name>Breakneck")[0] + b"</Document></kml>"
    assert upload(client, data, "points.kml", status=400)["error"].startswith("This KML file has no line")
    assert client.get("/api/p/me/routes").json()["routes"] == []
