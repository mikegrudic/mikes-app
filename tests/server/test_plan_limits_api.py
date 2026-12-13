"""The plan endpoint's limits and aid-station stops: parsing in the display units, saved settings, old settings, the
split table's stops and the notes."""

from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core import pacing
from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.server.routes_plan import PlanSettingsIn, mmss
from mikes_app.store import routes as route_store
from mikes_app.store.profiles import create_profile

ESC = Path(__file__).parent.parent / "data" / "Escarpment_Race.gpx"
MI = pacing.UNIT_M["mi"]
TIME = {"field": "time", "text": "6:00:00"}


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    with TestClient(create_app(tmp_path)) as c:
        c.root = tmp_path
        yield c


def add(client, aid=False):
    data = ESC.read_bytes()
    if aid:  # Dutcher Notch as an aid station
        data = data.replace(b"<name>Dutcher Notch</name>", b"<name>AS 3 Dutcher Notch</name>")
    files = {"file": ("Escarpment_Race.gpx", data)}
    return client.post("/api/p/me/routes", files=files).json()["id"]


def plan_of(client, rid, status=200, **body):
    r = client.post(f"/api/p/me/routes/{rid}/plan", json=body)
    assert r.status_code == status, r.text
    return r.json()


def metric(p, key):
    return next((m for m in p["metrics"] if m["key"] == key), None)


def test_limits_in_display_units_bind_and_keep_the_time(client):
    rid = add(client)
    free = plan_of(client, rid, target=TIME)
    lim = [{"quantity": "vspeed", "bound": "max_descent", "text": "1,500"},
           {"quantity": "pace", "bound": "fastest", "text": "11:00"}]  # fmt: skip
    p = plan_of(client, rid, target=TIME, limits=lim)
    assert metric(p, "time")["value"] == pytest.approx(free["targets"]["time"]["value"])
    assert metric(p, "limited")["value"] > 0 and "held back" in metric(p, "limited")["str"]
    assert p["limit_bands"] and {b[2] for b in p["limit_bands"]} == {"back"}
    assert all(0 <= a < b <= free["track"]["dist_disp"][-1] + 1e-9 for a, b, _ in p["limit_bands"])
    pace = next(s for s in p["strips"] if s["key"] == "pace")
    assert min(pace["series"][0]["y"]) >= 11.0 - 1e-6  # min/mi: the per-point pace keeps the fastest limit
    vs = next(s for s in p["strips"] if s["key"] == "vspeed")
    assert min(vs["series"][0]["y"]) >= -1500 * 1.02  # ft/h, per point (a gradient across segments)
    assert p["notes"]["limits"] is None
    slack = plan_of(client, rid, target=TIME, limits=[{"quantity": "pace", "bound": "fastest", "text": "1:00"}])
    assert slack["notes"]["limits"] == "No limit binds: the plan keeps within them all." and not slack["limit_bands"]
    assert slack["splits"] == free["splits"]


def test_a_blank_limit_is_a_row_not_yet_used(client):
    rid = add(client)
    free = plan_of(client, rid, target=TIME)
    p = plan_of(client, rid, target=TIME, limits=[{"quantity": "gap", "bound": "slowest", "text": " "}])
    assert p["splits"] == free["splits"] and p["settings"]["limits"][0]["text"] == " "


@pytest.mark.parametrize("lim, why", [
    ({"quantity": "pace", "bound": "fastest", "text": "fast"}, "Fastest pace must be m:ss per mi"),
    ({"quantity": "vspeed", "bound": "max_climb", "text": "-3"}, "Fastest climb must be more than zero"),
    ({"quantity": "pace", "bound": "fastest", "text": "30:00"}, "The limits cannot be met"),
    ({"quantity": "tap", "bound": "fastest", "text": "9:00"}, "A TAP limit is not available"),
])  # fmt: skip
def test_limit_errors_say_why(client, lim, why):
    rid = add(client)
    r = client.post(f"/api/p/me/routes/{rid}/plan", json={"target": TIME, "limits": [lim]})
    assert r.status_code == 400 and why in r.json()["error"]


def test_a_bound_must_fit_its_quantity(client):
    rid = add(client)
    bad = {"quantity": "pace", "bound": "max_climb", "text": "9:00"}
    assert client.post(f"/api/p/me/routes/{rid}/plan", json={"limits": [bad]}).status_code == 422


def test_a_change_of_units_rewrites_the_limits(client):
    rid = add(client)
    lim = [{"quantity": "pace", "bound": "fastest", "text": "5:00"},
           {"quantity": "vspeed", "bound": "max_descent", "text": "3000"}]  # fmt: skip
    p = plan_of(client, rid, target=TIME, limits=lim)
    assert p["settings"]["limits_units"] == "imperial" and p["settings"]["limits"] == [{**x} for x in lim]
    m = plan_of(client, rid, **{**p["settings"], "units": "metric"})
    assert m["settings"]["limits_units"] == "metric"
    assert [x["text"] for x in m["settings"]["limits"]] == [mmss(300.0 / MI, "metric"), "914"]
    assert m["splits"]["rows"][-1]["cumulative"] == p["splits"]["rows"][-1]["cumulative"]


def test_limits_and_stops_save_and_load(client):
    rid = add(client, aid=True)
    url = f"/api/p/me/routes/{rid}/plan/settings"
    lim = [{"quantity": "vspeed", "bound": "max_descent", "text": "2000"}]
    p = plan_of(client, rid, target=TIME, limits=lim, aid_stop_min=7.5)
    saved = client.put(url, json=p["settings"]).json()["settings"]
    assert client.get(url).json()["settings"] == saved == p["settings"]
    assert saved["limits"] == lim and saved["aid_stop_min"] == 7.5 and saved["limits_units"] == "imperial"
    again = plan_of(client, rid, **saved)
    assert again["metrics"] == p["metrics"] and again["splits"] == p["splits"]


def test_settings_from_before_limits_and_stops_still_load(client):
    rid = add(client, aid=True)
    old = {"target": TIME, "hold": "gap", "fatigue_pct": 0.0, "split_pct": 0.0, "units": None, "curve": None,
           "bias": 0.0, "technical": "", "reverse": False, "split_mode": "distance", "level": 68}  # fmt: skip
    route_store.save_plan(client.root, "me", rid, route_store.LAST_PLAN, old)
    s = client.get(f"/api/p/me/routes/{rid}/plan/settings").json()["settings"]
    assert s["limits"] == [] and s["limits_units"] is None and s["aid_stop_min"] == 0.0
    assert PlanSettingsIn(**old).limits == []
    r = client.get(f"/api/p/me/routes/{rid}/plan.gpx")
    assert r.status_code == 200
    assert plan_of(client, rid, **s)["metrics"] == plan_of(client, rid, target=TIME)["metrics"]


def test_a_saved_slowest_climb_limit_is_dropped(client):
    rid = add(client)
    lim = [{"quantity": "vspeed", "bound": "min_climb", "text": "600"},
           {"quantity": "vspeed", "bound": "max_descent", "text": "2000"}]  # fmt: skip
    route_store.save_plan(client.root, "me", rid, route_store.LAST_PLAN, {"target": TIME, "limits": lim})
    s = client.get(f"/api/p/me/routes/{rid}/plan/settings").json()["settings"]
    assert s["limits"] == lim[1:]
    url = f"/api/p/me/routes/{rid}/plan.gpx"
    kept = client.post(url, json={"target": TIME, "limits": lim[1:]}).content
    assert client.get(url).content == kept  # the saved settings, not the defaults
    assert plan_of(client, rid, target=TIME, limits=lim)["settings"]["limits"] == lim[1:]


def test_aid_station_stops_in_the_metrics_and_splits(client):
    rid = add(client, aid=True)
    free = plan_of(client, rid, target=TIME)
    assert metric(free, "moving") is None and "stop" not in {c["key"] for c in free["splits"]["columns"]}
    assert free["notes"]["aid"].startswith("1 aid station by their waypoint names, passed 1 time")
    p = plan_of(client, rid, target=TIME, aid_stop_min=10)
    assert metric(p, "time")["value"] == pytest.approx(6 * 3600)  # a time target includes the stops
    assert metric(p, "moving")["value"] == pytest.approx(6 * 3600 - 600)
    assert metric(p, "pace")["label"] == "Average pace (moving)"
    assert metric(p, "pace")["value"] == pytest.approx(metric(p, "moving")["value"] / metric(p, "distance")["value"])
    assert "1 aid-station stop of 10:00" in p["targets"]["note"]
    cols = [c["key"] for c in p["splits"]["columns"]]
    assert cols[-3:] == ["cumulative", "stop", "leave"]
    (row,) = [r for r in p["splits"]["rows"] if r["aid"]]
    assert row["kind"] == "passing" and row["label"].startswith("AS 3 Dutcher Notch")
    assert row["stop"] == "10:00" and row["num"]["leave"] - row["num"]["cumulative"] == pytest.approx(600)
    # a pace target sets the moving time, and the stops add to it
    q = plan_of(client, rid, target={"field": "pace", "text": "20:00"}, aid_stop_min=10)
    assert metric(q, "moving")["value"] == pytest.approx(1200 / MI * metric(q, "distance")["value"])
    assert metric(q, "time")["value"] == pytest.approx(metric(q, "moving")["value"] + 600)
    assert q["targets"]["pace"]["text"] == "20:00"
    csv = client.post(f"/api/p/me/routes/{rid}/splits.csv", json={"target": TIME, "aid_stop_min": 10}).text
    head, *lines = csv.splitlines()
    assert head.endswith("Cumulative,Stop,Leave") and any(line.endswith(",0:10:00," + row["leave"]) for line in lines)


def test_route_detail_flags_aid_stations(client):
    rid = add(client, aid=True)
    wps = client.get(f"/api/p/me/routes/{rid}").json()["waypoints"]
    assert [w["name"] for w in wps if w["aid"]] == ["AS 3 Dutcher Notch"] and len(wps) == 7


def test_segment_moving_and_planned_time(client):
    rid = add(client, aid=True)
    p = plan_of(client, rid, target=TIME, aid_stop_min=10, range=[0.0, 100.0])
    rows = {r["label"]: r["value"] for r in p["segment"]["rows"]}
    assert rows["Planned time"] == fmt.duration(6 * 3600) and rows["Moving time"] == fmt.duration(6 * 3600 - 600)
    assert rows["Average pace"] == fmt.pace((6 * 3600 - 600) / metric(p, "distance")["value"], "imperial")
    assert np.isfinite(metric(p, "moving")["value"])
