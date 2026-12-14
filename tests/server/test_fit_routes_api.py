"""FIT files imported into the route list: courses (the app's own export and Connect's) and recorded activities."""

import importlib.util
import json
import struct
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core import pacing
from mikes_app.core.curves import GradeCurve
from mikes_app.core.fit_course import FIT_EPOCH_UNIX, _crc, _message, course_fit
from mikes_app.core.gpx import read_gpx
from mikes_app.server.app import create_app
from mikes_app.server.routes_activities import date_str
from mikes_app.store import activities as A
from mikes_app.store import routes as store
from mikes_app.store.fs import routes_dir
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("activity_fixtures", Path(__file__).with_name("test_activities_api.py"))
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

DATA = Path(__file__).parent.parent / "data"
ESC = DATA / "Escarpment_Race.gpx"
START_LL = (42.1, -74.2)
ENUM, UINT8, UINT16, UINT32, SINT32, STRING = 0x00, 0x02, 0x84, 0x86, 0x85, 0x07
SC = 2**31 / 180  # semicircles per degree
NO_TIME = 0xFFFFFFFF


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    with TestClient(create_app(tmp_path)) as c:
        c.root = tmp_path
        yield c


def upload(client, data, filename, status=200):
    r = client.post("/api/p/me/routes", files={"file": (filename, data, "application/octet-stream")})
    assert r.status_code == status, r.text
    return r.json()


def stored_track(client, rid):
    return read_gpx(client.get(f"/api/p/me/routes/{rid}/gpx").content)


def planned(client, rid, **body):
    r = client.post(f"/api/p/me/routes/{rid}/plan", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def hill(n=400):
    """A 4 km climb heading north-east, with its elevation."""
    k = np.arange(n)
    lat, lon = 42.0 + k * 0.00008, -74.0 + k * 0.00004
    return lat, lon, 300.0 + 150.0 * np.sin(k / n * np.pi)


def connect_course(lat, lon, ele, *, name="Moffat loop", times=None, alt_offset=0.0, points=()):
    """A course file as Garmin Connect writes one: file_id, course, records with distance, speed, altitude and
    enhanced altitude (altitude is ``alt_offset`` off it) and, unless ``times`` (unix s per record) is given, no
    timestamps; then course points (name, record index, FIT course_point type)."""
    d = np.r_[0.0, np.cumsum(pacing.haversine(lat[:-1], lon[:-1], lat[1:], lon[1:]))]
    body = bytearray()
    dfn, file_id = _message(0, 0, [(0, ENUM, "B"), (1, UINT16, "H"), (2, UINT16, "H"), (4, UINT32, "I")])
    body += dfn + file_id(6, 1, 0, 1_100_000_000)  # course, by Garmin
    if name is not None:
        raw = name.encode() + b"\0"
        dfn, course = _message(1, 31, [(5, STRING, f"{len(raw)}s"), (4, ENUM, "B")])
        body += dfn + course(raw, 1)
    dfn, record = _message(2, 20, [(253, UINT32, "I"), (0, SINT32, "i"), (1, SINT32, "i"), (5, UINT32, "I"),
                                   (6, UINT16, "H"), (2, UINT16, "H"), (78, UINT32, "I")])  # fmt: skip
    body += dfn
    for i in range(len(lat)):
        t = NO_TIME if times is None else int(times[i]) - FIT_EPOCH_UNIX
        body += record(t, round(lat[i] * SC), round(lon[i] * SC), round(d[i] * 100), 0xFFFF,
                       round((ele[i] + alt_offset + 500) * 5), round((ele[i] + 500) * 5))  # fmt: skip
    dfn, point = _message(3, 32, [(1, UINT32, "I"), (2, SINT32, "i"), (3, SINT32, "i"), (4, UINT32, "I"),
                                  (5, ENUM, "B"), (6, STRING, "16s")])  # fmt: skip
    body += dfn
    for label, i, kind in points:
        body += point(NO_TIME, round(lat[i] * SC), round(lon[i] * SC), round(d[i] * 100), kind, label.encode()[:15])
    header = struct.pack("<BBHI4s", 14, 0x10, 2100, len(body), b".FIT")
    header += struct.pack("<H", _crc(header))
    out = header + bytes(body)
    return out + struct.pack("<H", _crc(out))


def settings_fit():
    """A FIT file holding only a file_id: a settings file."""
    dfn, file_id = _message(0, 0, [(0, ENUM, "B"), (1, UINT16, "H"), (2, UINT16, "H"), (4, UINT32, "I")])
    body = dfn + file_id(2, 1, 0, 1_100_000_000)
    header = struct.pack("<BBHI4s", 14, 0x10, 2100, len(body), b".FIT")
    out = header + struct.pack("<H", _crc(header)) + body
    return out + struct.pack("<H", _crc(out))


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_course_round_trip(client, reverse):
    """The app's own course export, imported again: the planned track with the stored elevation, timed by the plan,
    smoothed once into the plan's profile and gain."""
    rid = upload(client, ESC.read_bytes(), ESC.name)["id"]
    body = {"target": {"field": "time", "text": "6:00:00"}, "reverse": reverse}
    out = upload(client, client.post(f"/api/p/me/routes/{rid}/course.fit", json=body).content, "export.fit")
    assert out["name"] == "Escarpment Race Route" and out["source"] == "import"  # the course's name, not the file's

    track, _ = stored_track(client, out["id"])
    settings = pacing.PlanSettings(target=("time", 21600.0), reverse=reverse)
    p = pacing.plan(read_gpx(ESC)[0], GradeCurve.load("strava"), settings)
    prof = p.profile
    raw = pacing.build_profile(read_gpx(ESC)[0], smoothing_m=0.0, reverse=reverse).elevation
    # each imported point within 1 m of a planned one, in order (the export drops points within a second of the last)
    near, i = [], 0
    for la, lo in zip(track.lat, track.lon, strict=True):
        hit = np.flatnonzero(pacing.haversine(la, lo, prof.lat[i:], prof.lon[i:]) < 1.0)
        assert len(hit), f"no planned point within 1 m of ({la}, {lo})"
        near.append(i + hit[0])
        i = near[-1] + 1
    assert near[0] == 0 and near[-1] == len(prof.lat) - 1 and len(near) > 0.9 * len(prof.lat)
    assert out["distance_m"] == pytest.approx(prof.distance[-1], rel=0.005)
    np.testing.assert_allclose(track.ele, raw[near], atol=0.5)  # as stored, not smoothed
    np.testing.assert_allclose(store.get_track(client.root, "me", out["id"])["ele_m"], prof.elevation[near], atol=0.5)
    assert out["gain_m"] == pytest.approx(p.gain_m, rel=0.01)
    np.testing.assert_allclose(track.time - track.time[0], p.elapsed_s[near], atol=0.5)  # whole seconds
    assert track.time[-1] - track.time[0] == 21600
    # timed, as a GPX with times is: the default plan is the recorded time, and the plan is compared with it
    j = planned(client, out["id"])
    elapsed = next(r for r in j["recorded"]["rows"] if r["key"] == "elapsed")
    assert {m["key"]: m for m in j["metrics"]}["time"]["value"] == elapsed["time"]["value"] == 21600


def test_course_points_become_waypoints(client):
    """Named places do; turn instructions and unnamed points do not."""
    lat, lon, ele = hill()
    t = datetime(2026, 10, 3, 8, tzinfo=UTC).timestamp() + 2.0 * np.arange(len(lat))
    points = [("Start", 0, 0), ("Turn right", 50, 7), ("Aid 1", 100, 0), ("Slight left", 120, 19), ("", 150, 3),
              ("Sharp right", 170, 22), ("Summit", 200, 1), ("U-turn", 220, 23), ("Keep left", 240, 16),
              ("Water", 260, 3), ("Aid 2", 300, 28)]  # fmt: skip
    out = upload(client, connect_course(lat, lon, ele, times=t, points=points), "COURSE_1.fit")
    kept = ["Start", "Aid 1", "Summit", "Water", "Aid 2"]  # 28: aid station, newer than the decoder's profile
    detail = client.get(f"/api/p/me/routes/{out['id']}").json()
    assert [w["name"] for w in detail["waypoints"]] == kept
    at = [i for name, i, _ in points if name in kept]
    np.testing.assert_allclose([[w["lat"], w["lon"]] for w in detail["waypoints"]], np.c_[lat[at], lon[at]], atol=1e-6)
    track, wps = stored_track(client, out["id"])
    assert [w.name for w in wps] == kept
    np.testing.assert_array_equal(track.time, t)


def test_connect_course_without_timestamps(client):
    lat, lon, ele = hill()
    out = upload(client, connect_course(lat, lon, ele, alt_offset=7.0), "COURSE_533476857.fit")
    assert out["name"] == "Moffat loop"
    track, wps = stored_track(client, out["id"])
    assert len(track.lat) == len(lat) and np.isnan(track.time).all() and wps == []
    np.testing.assert_allclose(track.lat, lat, atol=1e-6)
    np.testing.assert_allclose(track.lon, lon, atol=1e-6)
    np.testing.assert_allclose(track.ele, ele, atol=0.11)  # the enhanced altitude, not the altitude 7 m off
    assert out["distance_m"] == pytest.approx(float(np.sum(pacing.haversine(lat[:-1], lon[:-1], lat[1:], lon[1:]))))
    assert planned(client, out["id"], overlay=True)["recorded"] is None  # nothing recorded to compare
    # a course without a name takes the file's
    assert upload(client, connect_course(lat, lon, ele, name=None), "Hill repeats.fit")["name"] == "Hill repeats"


def test_activity_as_to_routes_converts_it(client):
    """An activity FIT, imported: the track Data and Modeling's Send to routes makes of it, named by date and type."""
    data = fx.synth_run(1, fx.T0, minutes=20, start_ll=START_LL, no_fix=5)
    out = upload(client, data, "21624879908_ACTIVITY.fit")
    assert out["name"] == f"{date_str(fx.T0.isoformat())[:10]} Run (road)" and out["source"] == "import"
    (row,) = A.add_files(client.root, "me", [("1_ACTIVITY.fit", data)])["added"]
    sent = client.post("/api/p/me/routes/from-activity", json={"aid": row["id"]}).json()
    mine, theirs = stored_track(client, out["id"])[0], stored_track(client, sent["id"])[0]
    assert len(mine.lat) == 600 - 5  # the records without a fix are left out
    for k in ("lat", "lon", "ele", "time"):
        np.testing.assert_array_equal(getattr(mine, k), getattr(theirs, k))
    assert out["distance_m"] == sent["distance_m"] and out["gain_m"] == sent["gain_m"]


@pytest.mark.parametrize("kw", [{}, {"sub_sport": "virtual_activity", "start_ll": START_LL}], ids=["no-gps", "virtual"])
def test_indoor_activity_refused(client, kw):
    r = upload(client, fx.synth_run(2, fx.T0, minutes=20, **kw), "treadmill.fit", status=400)
    assert r["error"] == "This activity has no GPS track (indoor or virtual), so it cannot be a route."
    assert client.get("/api/p/me/routes").json()["routes"] == []


@pytest.mark.parametrize(
    "name, data, error",
    [
        ("workout.fit", (DATA / "workout_repeats.fit").read_bytes(), "This is a FIT workout file, not a course or"),
        ("settings.fit", settings_fit(), "This is a FIT settings file, not a course or an activity"),
        ("junk.fit", b"<html>not a FIT file</html>", "This is not a readable FIT file ("),
        (
            "cut.fit",
            course_fit("Cut", *hill(), np.arange(400.0) * 10, np.arange(400.0) * 4)[:300],
            "This is not a readable FIT file (",
        ),
    ],
    ids=["workout", "settings", "garbage", "truncated"],
)
def test_other_files_refused(client, name, data, error):
    assert upload(client, data, name, status=400)["error"].startswith(error)
    assert client.get("/api/p/me/routes").json()["routes"] == []


def test_the_source_format_is_recorded(client):
    """FIT or GPX, for the route list's Src column; a route stored before formats were recorded is GPX."""
    lat, lon, ele = hill()
    fit = upload(client, connect_course(lat, lon, ele), "COURSE_1.fit")
    gpx = upload(client, ESC.read_bytes(), ESC.name)
    assert (fit["format"], gpx["format"]) == ("fit", "gpx")
    listed = {r["id"]: r["format"] for r in client.get("/api/p/me/routes").json()["routes"]}
    assert listed == {fit["id"]: "fit", gpx["id"]: "gpx"}
    assert client.get(f"/api/p/me/routes/{fit['id']}").json()["format"] == "fit"

    meta = routes_dir(client.root, "me") / gpx["id"] / "meta.json"
    old = json.loads(meta.read_text())
    del old["format"]
    meta.write_text(json.dumps(old))
    listed = {r["id"]: r["format"] for r in client.get("/api/p/me/routes").json()["routes"]}
    assert listed[gpx["id"]] == "gpx"
    assert client.patch(f"/api/p/me/routes/{gpx['id']}", json={"name": "Old"}).json()["format"] == "gpx"


def test_course_zero_elevation_filled(client):
    """A course's 0 m altitudes on high ground are filled on import, as a GPX file's are."""
    lat, lon, ele = hill()
    ele[190:195] = 0.0
    r = upload(client, connect_course(lat, lon, ele), "zeros.fit")
    assert r["gain_m"] == pytest.approx(150.0, abs=2.0)
    assert stored_track(client, r["id"])[0].ele[190:195].min() > 440
