"""A route's plan held to a workout: the setting saved and echoed, steps resolved as Predict resolves them, refusals by
line, the note on where the workout and route part, the targets as results, and the exports."""

from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core import pacing
from mikes_app.core import workouts as wk
from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import read_gpx
from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.server.routes_plan import hms, mmss
from mikes_app.store import curves as curve_store
from mikes_app.store import routes as route_store
from mikes_app.store.profiles import create_profile

DATA = Path(__file__).parent.parent / "data"
ESC = DATA / "Escarpment_Race.gpx"
MI = pacing.UNIT_M["mi"]
KM = pacing.UNIT_M["km"]
TEXT = "2mi @ 10:00/mi\n3x\n  10min @ 9:00/mi\n  1mi @ 11:00/mi\n"
SCHEDULE = (("distance", 2 * wk.UNIT_M["mi"], 600 / wk.UNIT_M["mi"]),
            *(("time", 600.0, 540 / wk.UNIT_M["mi"]), ("distance", wk.UNIT_M["mi"], 660 / wk.UNIT_M["mi"])) * 3)  # fmt: skip


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    create_profile(tmp_path, "Alex", pid="alex", units="metric")
    with TestClient(create_app(tmp_path)) as c:
        c.root = tmp_path
        yield c


def add(client, pid="me"):
    return client.post(f"/api/p/{pid}/routes", files={"file": (ESC.name, ESC.read_bytes())}).json()["id"]


def plan_of(client, rid, pid="me", status=200, **body):
    r = client.post(f"/api/p/{pid}/routes/{rid}/plan", json=body)
    assert r.status_code == status, r.text
    return r.json()


def core(curve="strava", tap=None, **kw):
    track, wps = read_gpx(ESC)
    curve = curve if isinstance(curve, GradeCurve) else GradeCurve.load(curve)
    return pacing.plan(track, curve, pacing.PlanSettings(**kw), wps, tap=tap)


def check(client, rid, text, pid="me"):
    r = client.post(f"/api/p/{pid}/routes/{rid}/plan/workout", json={"text": text})
    assert r.status_code == 200, r.text
    return r.json()


def by_key(rows):
    return {m["key"]: m for m in rows}


def test_the_workout_sets_the_time_and_the_targets_are_results(client):
    rid = add(client)
    # a target as well: the workout's steps set the time, not it
    j = plan_of(client, rid, workout=TEXT, target={"field": "time", "text": "9:00:00"}, fatigue_pct=5)
    p = core(schedule=SCHEDULE)
    m = by_key(j["metrics"])
    assert m["time"]["value"] == p.time_s and m["gap"]["value"] == p.avg_gap_s_per_m
    assert "initial_gap" not in m and "final_gap" not in m  # no fatigue trend
    t = j["targets"]
    assert t["driver"] == "workout" and not t["is_default"]
    assert t["note"] == "Held to the workout (GAP), 7 steps"
    assert t["time"]["text"] == hms(p.time_s) and t["gap"]["text"] == mmss(p.avg_gap_s_per_m, "imperial")
    assert t["pace"]["text"] == mmss(p.avg_pace_s_per_m, "imperial")
    assert j["settings"]["workout"] == TEXT and j["settings"]["target"] == {"field": "time", "text": "9:00:00"}
    left = p.distance_m - p.followed.stretches[-1][0] - p.followed.carried_m
    assert left > 0 and p.followed.carried_m > 0
    assert j["notes"]["workout"] == (f"The workout ends {fmt.distance(p.followed.carried_m, 'imperial')} before the "
                                     "finish; its last step carries on to it.")  # fmt: skip
    np.testing.assert_allclose([r["num"]["cumulative"] for r in j["splits"]["rows"]], [s.elapsed_s for s in p.splits])
    # held to the workout's paces as pace: the bias has nothing to act on
    j = plan_of(client, rid, workout=TEXT, hold="pace", bias=0.02)
    assert j["targets"]["note"] == "Held to the workout (pace), 7 steps"
    assert by_key(j["metrics"])["time"]["value"] == pytest.approx(core(schedule=SCHEDULE, hold="pace").time_s)


def test_efforts_resolve_as_predict_resolves_them(client):
    """A percentage of threshold and a race pace by the profile's efforts (here the defaults and Riegel's 5k), in
    the plan's units for a metric profile."""
    rid = add(client, "alex")
    j = plan_of(client, rid, "alex", workout="3km @ 5k\n20min @ 90%\n1km @ 4:30/km\n")
    s = wk.Settings()
    sched = (("distance", 3000.0, wk.riegel_pace(s.threshold_pace, 5000.0)), ("time", 1200.0, s.threshold_pace / 0.9),
             ("distance", 1000.0, 270.0 / 1000.0))  # fmt: skip
    p = core(schedule=sched, split_unit="km")
    assert j["targets"]["time"]["value"] == pytest.approx(p.time_s, rel=1e-12)
    assert j["targets"]["pace"]["text"] == mmss(p.avg_pace_s_per_m, "metric")
    assert j["notes"]["workout"].endswith("before the finish; its last step carries on to it.")
    assert " km " in j["notes"]["workout"]


def test_a_long_workout_stops_at_the_finish_and_says_how_much_was_left(client):
    rid = add(client)
    j = plan_of(client, rid, workout="20mi @ 10:00/mi\n5x\n  1mi @ 9:00/mi\n")
    p = core(schedule=(("distance", 20 * wk.UNIT_M["mi"], 600 / wk.UNIT_M["mi"]),
                       *[("distance", wk.UNIT_M["mi"], 540 / wk.UNIT_M["mi"])] * 5))  # fmt: skip
    assert p.followed.left_steps == 5
    assert j["notes"]["workout"] == (f"The workout runs {fmt.distance(p.followed.left_m, 'imperial')} past the "
                                     "finish; its last 5 steps are not used.")  # fmt: skip
    assert j["targets"]["time"]["value"] == pytest.approx(p.time_s, rel=1e-12)
    j = plan_of(client, rid, workout="25mi @ 10:00/mi\n")
    assert j["notes"]["workout"].endswith("past the finish; its last step is cut short.")


@pytest.mark.parametrize(
    "text, line, says",
    [
        ("10min easy\n20min @ 150bpm\n", 2, "20min @ 150bpm: a heart-rate target has no pace to hold on a route"),
        ("10min easy\n5x\n  8min @ 250W\n  2min jog\n", 3, "watts apply to rides"),
        ("10min easy\n8min 90rpm\n", 2, "cadence in rpm applies to rides"),
        ("10min easy\n5x\n  1mi\n  2min jog\n", 3, "1mi: without a target, there is no pace to hold on a route"),
        ("10min easy\n\n90s rest\n", 3, "90s rest: standing still, there is no pace to hold on a route"),
    ],
)
def test_steps_without_a_pace_are_refused_by_line(client, text, line, says):
    rid = add(client)
    r = client.post(f"/api/p/me/routes/{rid}/plan", json={"workout": text})
    assert r.status_code == 400
    assert r.json()["error"].startswith(f"The workout cannot pace a route:\nline {line}: ")
    assert says in r.json()["error"]
    c = check(client, rid, text)
    assert not c["ok"] and c["steps"] == 0
    assert [e["line"] for e in c["errors"]] == [line] and says in c["errors"][0]["message"]


def test_refusals_suggest_a_pace_in_the_plans_units(client):
    rid = add(client, "alex")
    (e,) = check(client, rid, "10min\n", "alex")["errors"]
    assert e["message"].endswith("give the step a pace, such as easy or 4:00/km")
    r = client.post(f"/api/p/alex/routes/{rid}/plan", json={"workout": "10min\n", "units": "imperial"})
    assert r.json()["error"].endswith("such as easy or 6:30/mi")


def test_the_check_counts_steps_and_says_why_there_is_no_tap(client, monkeypatch):
    rid = add(client)
    c = check(client, rid, TEXT)
    assert c == {"ok": True, "steps": 7, "errors": [],
                 "tap_why": "Even TAP needs a run fit with road and trail grade curves: there is no run fit yet."}  # fmt: skip
    from mikes_app.server import routes_plan

    monkeypatch.setattr(routes_plan, "tap_source", lambda root, pid, fid=None: (pacing.Tap(6.0, 12.0, 12.0, 2.5), None))
    assert check(client, rid, TEXT)["tap_why"] is None
    monkeypatch.undo()
    # a saved plan pinned to a fit since deleted: the current one, here none
    route_store.save_plan(client.root, "me", rid, route_store.LAST_PLAN, {"fit": "20261201-070000-000001"})
    assert check(client, rid, TEXT)["tap_why"].endswith("there is no run fit yet.")
    assert client.post("/api/p/me/routes/nope/plan/workout", json={"text": TEXT}).status_code == 404


def test_holding_tap_to_a_workout_with_draws(client, monkeypatch):
    """A trail grade adjustment: trail everywhere, each step's trail slowed by its own ratio; 60 draws give
    intervals on the time and the pace."""
    from mikes_app.server import routes_plan

    tap = pacing.Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.5)
    monkeypatch.setattr(routes_plan, "tap_source", lambda root, pid, fid=None: (tap, None))
    g = np.arange(-20.0, 21.0)
    f = 1.0 + 0.035 * g + 0.0015 * g**2
    draws = f * (1.0 + np.outer(np.random.default_rng(3).normal(0, 0.03, 60), g / 20.0))
    curve = GradeCurve(grade=g, f=f, draws=draws)
    cid = curve_store.add_curve(client.root, "me", curve, "wobbly", "fitted", "trail")["id"]
    rid = add(client)
    j = plan_of(client, rid, workout=TEXT, hold="tap", curve=cid)
    p = core(curve=curve, schedule=SCHEDULE, hold="tap", tap=pacing.Tap(6.0, 12.0, 12.0, 2.5, surface="trail"))
    assert j["targets"]["time"]["value"] == pytest.approx(p.time_s, rel=1e-12)
    assert j["targets"]["note"] == "Held to the workout (TAP), 7 steps"
    assert j["targets"]["time"]["interval"] and j["targets"]["pace"]["interval"]
    assert p.n_draws == 60 and p.time_ci[0] < p.time_s < p.time_ci[1]


def test_the_setting_round_trips_and_the_exports_follow_it(client):
    rid = add(client)
    url = f"/api/p/me/routes/{rid}/plan/settings"
    saved = client.put(url, json={"workout": TEXT, "hold": "gap", "target": None}).json()["settings"]
    assert saved["workout"] == TEXT and client.get(url).json()["settings"] == saved
    assert client.put(url, json={"workout": "  \n"}).json()["settings"]["workout"] is None  # blank: none
    client.put(url, json={"workout": TEXT})
    p = core(schedule=SCHEDULE)
    gpx = client.get(f"/api/p/me/routes/{rid}/plan.gpx")
    assert gpx.status_code == 200
    track, _ = read_gpx(gpx.content)
    np.testing.assert_allclose(track.time - track.time[0], p.elapsed_s, atol=1e-5)
    assert client.get(f"/api/p/me/routes/{rid}/course.fit").status_code == 200
