"""Route library over HTTP and through the store."""

import numpy as np
import pytest
from fastapi.testclient import TestClient

gpx_mod = pytest.importorskip("mikes_app.core.gpx")
pacing = pytest.importorskip("mikes_app.core.pacing")

from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.store import routes as store
from mikes_app.store.fs import InvalidId, NotFound
from mikes_app.store.profiles import create_profile


def synthetic_gpx(name="Synthetic Hill", n=40) -> bytes:
    """A 4 km climb due north with one dip, plus a waypoint."""
    pts = []
    for k in range(n):
        lat = 42.0 + k * 0.001
        ele = 300.0 * k / (n - 1) - (40.0 if n // 3 < k < n // 2 else 0.0)
        pts.append(f'<trkpt lat="{lat:.6f}" lon="-74.000000"><ele>{ele:.1f}</ele></trkpt>')
    name_tag = f"<name>{name}</name>" if name else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">\n'
        '<wpt lat="42.020000" lon="-74.000000"><name>Aid 1</name></wpt>\n'
        f"<trk>{name_tag}<trkseg>{''.join(pts)}</trkseg></trk>\n</gpx>\n"
    ).encode()


def expected(gpx: bytes):
    track, _ = gpx_mod.read_gpx(gpx)
    prof = pacing.build_profile(track)
    return prof, float(pacing.total_gain(prof))


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    create_profile(tmp_path, "Alex", pid="alex", units="metric")
    with TestClient(create_app(tmp_path)) as c:
        yield c


def upload(client, gpx, pid="me", filename="hill.gpx", **form):
    return client.post(f"/api/p/{pid}/routes", files={"file": (filename, gpx, "application/gpx+xml")}, data=form)


def test_upload_list_detail(client):
    gpx = synthetic_gpx()
    prof, gain = expected(gpx)
    r = upload(client, gpx)
    assert r.status_code == 200, r.text
    s = r.json()
    assert set(s) == {"id", "name", "source", "format", "created", "distance_m", "gain_m", "distance_str", "gain_str"}
    assert s["name"] == "Synthetic Hill" and s["source"] == "import" and s["format"] == "gpx"
    assert s["distance_m"] == pytest.approx(prof.distance[-1], rel=1e-12)
    assert s["gain_m"] == pytest.approx(gain, rel=1e-12)
    assert s["distance_str"] == fmt.distance(prof.distance[-1], "imperial")
    assert s["gain_str"] == fmt.elevation(gain, "imperial")

    d = client.get(f"/api/p/me/routes/{s['id']}").json()
    assert {k: d[k] for k in s} == s
    for key, arr in (("lat", prof.lat), ("lon", prof.lon), ("dist_m", prof.distance), ("ele_m", prof.elevation)):
        np.testing.assert_array_equal(np.array(d["track"][key], dtype=float), arr)
    assert d["waypoints"] == [{"lat": 42.02, "lon": -74.0, "name": "Aid 1", "aid": True}]

    # names: explicit form field > GPX track name > file name
    assert upload(client, gpx, name="Race day").json()["name"] == "Race day"
    assert upload(client, synthetic_gpx(name=None), filename="my_loop.gpx").json()["name"] == "my_loop"
    names = [x["name"] for x in client.get("/api/p/me/routes").json()["routes"]]
    assert names == ["my_loop", "Race day", "Synthetic Hill"]  # newest first


def test_units_follow_profile(client):
    gpx = synthetic_gpx()
    prof, gain = expected(gpx)
    s = upload(client, gpx, pid="alex").json()
    assert s["distance_str"].endswith(" km") and s["distance_str"] == fmt.distance(prof.distance[-1], "metric")
    assert s["gain_str"] == fmt.elevation(gain, "metric")


def test_rename_download_delete(client):
    gpx = synthetic_gpx()
    rid = upload(client, gpx).json()["id"]
    r = client.patch(f"/api/p/me/routes/{rid}", json={"name": "Hill: repeats/2"})
    assert r.json()["name"] == "Hill: repeats/2"
    assert client.patch(f"/api/p/me/routes/{rid}", json={"name": " "}).status_code == 400

    r = client.get(f"/api/p/me/routes/{rid}/gpx")
    assert r.status_code == 200 and r.content == gpx
    assert r.headers["content-type"].startswith("application/gpx+xml")
    assert "Hill_%20repeats_2.gpx" in r.headers["content-disposition"]

    assert client.delete(f"/api/p/me/routes/{rid}").json() == {"ok": True}
    assert client.get(f"/api/p/me/routes/{rid}").status_code == 404
    assert client.delete(f"/api/p/me/routes/{rid}").status_code == 404
    assert client.get("/api/p/me/routes").json() == {"routes": []}


def test_bad_uploads(client):
    r = upload(client, b"this is not xml")
    assert r.status_code == 400 and "GPX" in r.json()["error"]
    assert client.post("/api/p/me/routes").status_code == 422
    assert upload(client, synthetic_gpx(), pid="nobody").status_code == 404
    assert client.get("/api/p/me/routes").json() == {"routes": []}


def test_route_invisible_from_other_profile(client):
    rid = upload(client, synthetic_gpx()).json()["id"]
    assert client.get(f"/api/p/alex/routes/{rid}").status_code == 404
    assert client.get(f"/api/p/alex/routes/{rid}/gpx").status_code == 404
    assert client.patch(f"/api/p/alex/routes/{rid}", json={"name": "x"}).status_code == 404
    assert client.delete(f"/api/p/alex/routes/{rid}").status_code == 404
    assert client.get("/api/p/alex/routes").json() == {"routes": []}
    assert client.get(f"/api/p/me/routes/{rid}").status_code == 200


def test_store_add_route_and_plans(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    r = store.add_route(tmp_path, "me", synthetic_gpx(), source="finder", metadata={"budget_km": 20})
    assert r["source"] == "finder" and r["metadata"] == {"budget_km": 20}
    assert store.get_route(tmp_path, "me", r["id"])["metadata"] == {"budget_km": 20}
    with pytest.raises(ValueError):
        store.add_route(tmp_path, "me", synthetic_gpx(), source="strava")

    store.save_plan(tmp_path, "me", r["id"], "race day", {"target_s": 7200, "fatigue": 0.1})
    store.save_plan(tmp_path, "me", r["id"], "easy", {"target_s": 9000})
    assert store.list_plans(tmp_path, "me", r["id"]) == ["easy", "race day"]
    assert store.load_plan(tmp_path, "me", r["id"], "race day") == {"target_s": 7200, "fatigue": 0.1}
    with pytest.raises(NotFound):
        store.load_plan(tmp_path, "me", r["id"], "missing")
    with pytest.raises(InvalidId):
        store.save_plan(tmp_path, "me", r["id"], "../../escape", {})
    assert not list(tmp_path.rglob("escape*"))


def test_upload_fills_zero_elevation(client):
    """Points written with elevation 0 among high ground (CalTopo writes hand-added points so) are filled: the
    route is that of the climb without them."""

    def ramp_gpx(zeros):
        ele = np.linspace(800.0, 900.0, 100)
        ele[zeros] = 0.0
        pts = "".join(
            f'<trkpt lat="{43.9 + 0.0001 * i}" lon="-71.3"><ele>{e:.1f}</ele></trkpt>' for i, e in enumerate(ele)
        )
        return f'<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>{pts}</trkseg></trk></gpx>'.encode()

    clean, holed = (upload(client, ramp_gpx(z)).json() for z in ([], slice(50, 55)))
    assert holed["gain_m"] == pytest.approx(clean["gain_m"], abs=0.1)
    t = client.get(f"/api/p/me/routes/{holed['id']}").json()["track"]
    grade = np.gradient(np.array(t["ele_m"], dtype=float), np.array(t["dist_m"], dtype=float)) * 100
    assert np.abs(grade).max() < 10.0  # the climb is 9 %
