"""Route finder API: the options schema, its agreement with vertmaxxer, validation, units, and job submission.
No search runs here: the runner's process spawn is replaced, so submitted jobs stay queued."""

import importlib.util
import inspect

import pytest
from fastapi.testclient import TestClient

from mikes_app.server import routes_finder as rf
from mikes_app.server.app import create_app
from mikes_app.store import routes as route_store
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import create_profile

START = [42.03545, -74.35961]


@pytest.fixture
def client(tmp_path, monkeypatch):
    create_profile(tmp_path, "Me", pid="me")
    create_profile(tmp_path, "Alex", pid="alex", units="metric")
    app = create_app(tmp_path)
    monkeypatch.setattr(app.state.runner, "_spawn", lambda d: None)
    with TestClient(app) as c:
        c.root = tmp_path
        yield c


def submitted(client, pid, job):
    return read_json(client.root / "profiles" / pid / "jobs" / job["id"] / "request.json")


# ---- schema and drift ----


def test_options_cover_find_route_exactly():
    vm = pytest.importorskip("vertmaxxer")
    sig = inspect.signature(vm.find_route).parameters
    set_by_options = {p for ps in rf.PARAMS.values() for p in ps}
    assert set(rf.PARAMS) == set(rf.SearchOptions.model_fields)
    assert set_by_options | rf.NOT_OPTIONS == set(sig), "find_route's parameters changed"
    assert not set_by_options & rf.NOT_OPTIONS
    for p, v in rf.VM_DEFAULTS.items():
        assert sig[p].default == v, p
    assert set(rf.TOPOLOGIES) == set(vm.TOPOLOGIES)
    from vertmaxxer import api

    assert rf.TIME_LIMITS == api.TIME_LIMITS
    assert sig["time_limit_s"].default is None
    assert f"TIME_LIMITS.get(topology, {rf.DEFAULT_TIME_LIMIT})" in inspect.getsource(api.find_route)


def test_spurify_options_cover_spurify_exactly():
    vm = pytest.importorskip("vertmaxxer")
    sig = inspect.signature(vm.spurify).parameters
    assert set(rf.SPURIFY_PARAMS) == set(rf.SpurifyOptions.model_fields)
    assert {p for ps in rf.SPURIFY_PARAMS.values() for p in ps} | rf.SPURIFY_NOT_OPTIONS == set(sig)
    assert rf.SpurifyOptions.model_fields["time_limit_s"].default == sig["time_limit_s"].default


def test_without_vertmaxxer_the_finder_says_how_to_install_it(client, monkeypatch):
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a: None if name == "vertmaxxer" else find_spec(name, *a)
    )
    for r in (client.get("/api/finder/schema"),
              client.post("/api/p/me/finder/search", json={"start": [START], "distance": 5}),
              client.post("/api/p/me/routes/r1/spurify", json={"extra_distance": 1})):  # fmt: skip
        assert r.status_code == 503 and "finder extra" in r.json()["error"]
    assert not list((client.root / "profiles" / "me" / "jobs").glob("*"))


def test_schema_lists_every_option_once_with_units(client):
    s = client.get("/api/finder/schema").json()
    fields = set(s["schema"]["properties"])
    assert set(s["common"]) | set(s["advanced"]) == fields
    assert not set(s["common"]) & set(s["advanced"])
    assert {"start", "distance", "topology", "sicko", "road_curve", "repeat_min"} <= set(s["common"])
    assert s["repeat_min"] == 0.1 and client.get("/api/finder/schema?units=metric").json()["repeat_min"] == 0.16
    assert {"dem", "smooth", "turn_penalty", "max_sac", "both_sides"} <= set(s["advanced"])
    props = s["schema"]["properties"]
    assert props["distance"]["title"] == "Distance (mi)" and props["turn_penalty"]["title"] == "Turnaround cost (ft)"
    assert "Empty: 1.00 mi." in props["min_loop"]["description"]
    assert "Empty: 1,312 ft." in props["trailhead_roads"]["description"]
    assert s["defaults"]["dem"] == "auto" and s["defaults"]["sicko"] is False
    topo = {t["id"]: t for t in s["topologies"]}
    assert topo["traverse"]["takes_end"] and not topo["loop"]["takes_end"]
    assert topo["figure-8"]["time_limit_s"] == 600 and topo["loop"]["time_limit_s"] == 120
    assert topo["lollipop"]["description"].startswith("Out on a stem")
    assert s["units"] == {"dist": "mi", "climb": "ft", "short": "ft", "pace": "/mi"}

    m = client.get("/api/finder/schema?units=metric").json()
    assert m["schema"]["properties"]["distance"]["title"] == "Distance (km)"
    assert "Empty: 1.61 km." in m["schema"]["properties"]["min_loop"]["description"]
    assert m["units"]["pace"] == "/km"


# ---- validation ----


@pytest.mark.parametrize(
    "body, message",
    [
        ({"distance": 5}, "Start: Field required"),
        ({"start": ["here"], "distance": 5}, "Start: 'here' isn't a latitude, longitude pair"),
        ({"start": [[95, 0]], "distance": 5}, "Start: 95, 0 isn't a latitude, longitude"),
        ({"start": [START]}, "Give one budget: a distance, a time with a pace, a GAP or a TAP, or a climb target"),
        ({"start": [START], "distance": 5, "gain_target": 900}, "Give one budget"),
        ({"start": [START], "time": "5:00"}, "With a time, give one of a pace, a GAP pace or a TAP"),
        ({"start": [START], "time": "5:00", "pace": "9:00", "gap": "9:00"}, "With a time, give one of a pace"),
        ({"start": [START], "distance": 5, "pace": "9:00"}, "A pace, a GAP or a TAP goes with a time budget"),
        ({"start": [START], "time": "5:7x", "pace": "9:00"}, "Time: '5:7x' isn't a time (H:MM)"),
        ({"start": [START], "time": "30", "pace": "9:00"}, "Time: 30 hours? Give the time as H:MM"),
        ({"start": [START], "distance": -1}, "Distance: Input should be greater than 0"),
        ({"start": [START], "distance": 5, "topology": "blob"}, "Shape: Input should be"),
        ({"start": [START], "distance": 5, "topology": "loop", "end": [[42.1, -74.3]]}, "A loop returns to the start"),
        ({"start": [START], "distance": 5, "topology": "traverse"}, "A traverse needs an end point or the best"),
        (
            {"start": [START], "distance": 5, "end": [[42.1, -74.3]], "end_trailheads": True, "topology": "any"},
            "Give an end point or the best trailhead, not both",
        ),
        ({"start": [START], "distance": 5, "roads": True, "max_road_fraction": 0.2}, "The max road fraction limits"),
        ({"start": [START], "distance": 5, "roads": True, "roads_only": True}, "Choose trails + roads or roads only"),
        ({"start": [START], "gain_target": 900, "minimize": True}, "A climb target already finds the least distance"),
        ({"start": [START], "distance": 5, "topology": "repeat", "minimize": True}, "Repeat routes take a distance"),
        ({"start": [START], "distance": 5, "ways_exclude": "12, abc"}, "Exclude ways: '12, abc' isn't a list of OSM"),
        ({"start": [START], "distance": 5, "max_sac": 9}, "Max SAC grade: Input should be less than or equal to 6"),
        ({"start": [START], "distance": 5, "colour": "red"}, "unknown option 'colour'"),
    ],
)
def test_invalid_options_get_readable_messages(client, body, message):
    r = client.post("/api/p/me/finder/search", json=body)
    assert r.status_code == 422, r.text
    assert r.json()["error"].startswith(message), r.json()["error"]


def test_several_problems_are_listed_one_per_line(client):
    r = client.post("/api/p/me/finder/search", json={"start": [START], "distance": -1, "max_sac": 0})
    lines = r.json()["error"].split("\n")
    assert lines == [
        "Distance: Input should be greater than 0",
        "Max SAC grade: Input should be greater than or equal to 1",
    ]


def test_unknown_curve_and_profile(client):
    r = client.post("/api/p/me/finder/search", json={"start": [START], "distance": 5, "road_curve": "nope"})
    assert r.status_code == 400 and r.json()["error"] == "no grade adjustment 'nope'"
    assert client.post("/api/p/nobody/finder/search", json={"start": [START], "distance": 5}).status_code == 404


# ---- units and submission ----


def test_imperial_search_submits_a_route_search_job(client):
    pytest.importorskip("mikes_app.store.curves")
    body = {
        "start": ["42.03545, -74.35961", [42.04, -74.36]],
        "time": "5:00",
        "gap": "13:00",
        "topology": "loop",
        "max_road_fraction": 0.2,
        "trailhead_roads": 1000,
        "turn_penalty": 50,
        "min_loop": 2,
        "ways_include": "123 456",
        "both_sides_streets": "Main Street, NY 9D",
        "time_limit_s": 30,
        "dem": "terrarium",
    }
    r = client.post("/api/p/me/finder/search", json=body)
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["kind"] == "route_search" and job["status"] == "queued"
    req = submitted(client, "me", job)
    assert req["kind"] == "route_search"
    p = req["params"]
    assert p["units"] == "imperial" and p["curves"] == {"road": "strava", "trail": "strava"}
    kw = p["kwargs"]
    assert kw["start"] == [START, [42.04, -74.36]] and kw["topology"] == "loop"
    assert kw["time_h"] == 5.0 and kw["gap"] == 13.0 and "distance_mi" not in kw and "pace" not in kw
    assert kw["max_road_fraction"] == 0.2 and kw["time_limit_s"] == 30 and kw["dem"] == "terrarium"
    assert kw["trailhead_roads_m"] == pytest.approx(304.8) and kw["turn_penalty_ft"] == 50 and kw["min_loop_mi"] == 2
    assert kw["ways"] == {"include": [123, 456], "exclude": []}
    assert kw["both_sides"] == ["Main Street", "NY 9D"]
    assert kw["smooth_m"] == 50 and "seg_max_m" not in kw  # the profile's search smoothing; vertmaxxer's default
    settings = {r["label"]: r["value"] for r in p["settings"]}
    assert settings["Budget"] == "5:00 at 13:00 /mi GAP" and settings["Time limit"] == "30 s"
    assert settings["Turnaround cost"] == "50 ft"
    assert settings["Surface"] == "trails, at most 20% roads"


def test_minimize_takes_a_time_at_a_gap_pace(client):
    r = client.post("/api/p/me/finder/search", json={"start": [START], "time": "2:00", "gap": "9:00", "minimize": True})
    assert r.status_code == 202, r.text
    kw = submitted(client, "me", r.json())["params"]["kwargs"]
    assert kw["minimize"] is True and kw["time_h"] == 2.0 and kw["gap"] == 9.0


def test_metric_search_converts_to_vertmaxxer_units(client):
    pytest.importorskip("mikes_app.store.curves")
    r = client.post(
        "/api/p/alex/finder/search",
        json={"start": [START], "time": "1:30", "pace": "6:00", "min_loop": 2, "smooth": 30, "repeat_min": 0.5},
    )
    kw = submitted(client, "alex", r.json())["params"]["kwargs"]
    assert kw["pace"] == pytest.approx(6 * 1.609344) and kw["time_h"] == 1.5
    assert kw["min_loop_mi"] == pytest.approx(2 / 1.609344) and kw["smooth_m"] == 30
    assert kw["repeat_min_mi"] == pytest.approx(0.5 / 1.609344) and kw["topology"] == "lollipop"
    r = client.post("/api/p/alex/finder/search", json={"start": [START], "gain_target": 1000, "turn_penalty": 10})
    kw = submitted(client, "alex", r.json())["params"]["kwargs"]
    assert kw["gain_target_ft"] == pytest.approx(1000 / 0.3048) and kw["turn_penalty_ft"] == pytest.approx(10 / 0.3048)
    assert kw["topology"] == "any"  # a climb target defaults to any shape, as on the command line
    r = client.post("/api/p/alex/finder/search", json={"start": [START], "distance": 10})
    assert submitted(client, "alex", r.json())["params"]["kwargs"]["distance_mi"] == pytest.approx(10 / 1.609344)


def test_sicko_presets_are_overridable(client):
    pytest.importorskip("mikes_app.store.curves")
    r = client.post("/api/p/me/finder/search", json={"start": [START], "distance": 5, "sicko": True})
    kw = submitted(client, "me", r.json())["params"]["kwargs"]
    assert (kw["topology"], kw["turn_penalty_ft"], kw["smooth_m"], kw["seg_max_m"]) == ("any", 0, 0, 50)
    r = client.post(
        "/api/p/me/finder/search",
        json={"start": [START], "distance": 5, "sicko": True, "topology": "loop", "seg_max": 328.084},
    )
    kw = submitted(client, "me", r.json())["params"]["kwargs"]
    assert kw["topology"] == "loop" and kw["seg_max_m"] == pytest.approx(100) and kw["smooth_m"] == 0


def test_chosen_curves_are_named_in_the_settings(client):
    pytest.importorskip("mikes_app.store.curves")
    r = client.post(
        "/api/p/me/finder/search",
        json={"start": [START], "distance": 5, "road_curve": "minetti", "trail_curve": "garmin"},
    )
    p = submitted(client, "me", r.json())["params"]
    assert p["curves"] == {"road": "minetti", "trail": "garmin"}
    assert {r["label"]: r["value"] for r in p["settings"]}["Grade adjustments"] == "road Minetti 2002, trail Garmin"


GPX = b"""<?xml version="1.0"?><gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1"><trk><name>Hill</name>
<trkseg><trkpt lat="42.0" lon="-74.0"><ele>100</ele></trkpt><trkpt lat="42.01" lon="-74.0"><ele>200</ele></trkpt>
</trkseg></trk></gpx>"""


def test_spurify_submits_a_job(client):
    rid = route_store.add_route(client.root, "alex", GPX)["id"]
    r = client.post(f"/api/p/alex/routes/{rid}/spurify", json={"extra": 5, "match": 20})
    assert r.status_code == 202, r.text
    req = submitted(client, "alex", r.json())
    assert req["kind"] == "spurify" and req["params"]["route_id"] == rid
    kw = req["params"]["kwargs"]
    assert kw == {"extra_mi": pytest.approx(5 / 1.609344), "match_m": 20, "time_limit_s": 60}
    r = client.post(f"/api/p/alex/routes/{rid}/spurify", json={"extra": 5, "budget": 9})
    assert r.status_code == 422 and r.json()["error"] == "Give either an extra distance or a total distance"
    assert client.post("/api/p/alex/routes/20990101-000000-000000/spurify", json={"extra": 1}).status_code == 404


def test_network_file_is_served(client):
    d = client.root / "profiles" / "me" / "jobs" / "20260101-000000-000001"
    write_json(d / "network-1.json", {"edges": [{"lat": [1, 2], "lon": [3, 4], "kind": "road"}]})
    r = client.get("/api/p/me/finder/jobs/20260101-000000-000001/network/1")
    assert r.status_code == 200 and r.json()["edges"][0]["kind"] == "road"
    assert client.get("/api/p/me/finder/jobs/20260101-000000-000001/network/2").status_code == 404
    assert client.get("/api/p/me/finder/jobs/..%2F..%2Fx/network/1").status_code in (400, 404)


# ---- the model and a time-at-TAP budget ----


def test_time_at_tap_needs_a_model_and_a_time(client):
    for body, message in (
        (
            {"start": [START], "time": "5:00", "tap": "12:00", "gap": "12:00"},
            "With a time, give one of a pace, a GAP pace or",
        ),
        ({"start": [START], "distance": 5, "tap": "12:00"}, "A pace, a GAP or a TAP goes with a time budget"),
        ({"start": [START], "time": "5:00", "tap": "12:7x"}, "TAP: '12:7x' isn't a pace (M:SS)"),
    ):
        r = client.post("/api/p/me/finder/search", json=body)
        assert r.status_code == 422 and r.json()["error"].startswith(message), r.text
    r = client.post("/api/p/me/finder/search", json={"start": [START], "time": "5:00", "tap": "12:00"})
    assert r.status_code == 400 and r.json()["error"] == (
        "Time at TAP needs a run fit with road and trail grade curves: there is no run fit yet."
    )
    r = client.post("/api/p/me/finder/search", json={"start": [START], "distance": 5, "fit": "20260101-000000-000000"})
    assert r.status_code == 404
    assert client.get("/api/p/me/finder/model").json() == {
        "fit": None, "name": None, "tap": False, "curves": {},
        "why": "Time at TAP needs a run fit with road and trail grade curves: there is no run fit yet.",
    }  # fmt: skip
    s = client.get("/api/finder/schema?units=metric").json()
    assert s["schema"]["properties"]["tap"]["title"] == "TAP (/km)" and {"tap", "fit"} <= set(s["common"])
    assert "Empty: the current run fit." in s["schema"]["properties"]["fit"]["description"]


def test_a_tap_budget_runs_as_a_gap_budget_at_the_tap():
    o = rf.SearchOptions.model_validate({"start": [START], "time": "3:00", "tap": "6:00"})
    assert o.to_kwargs("metric")["gap"] == pytest.approx(6 * 1.609344) and o.hold == "tap"
    assert rf.plan_target(o) == {"field": "tap", "text": "6:00"}
    strava = {"road": {"id": "strava", "name": "Strava"}, "trail": {"id": "strava", "name": "Strava"}}
    rows = {r["label"]: r["value"] for r in o.settings("metric", strava, "Mine", {"delta": 0.25, "s": 1.09})}
    assert rows["Budget"] == "3:00 at 6:00 /km TAP" and rows["Model"] == "Mine"
    assert rows["Trail at TAP"] == "δ 0.25 m/s: trail takes 1.090 × its GAP time"
    assert rows["Grade adjustments"] == "road Strava, trail Strava"
