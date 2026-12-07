"""Records a workout's steps would break, in the Predict tab's parse and prediction responses: personal bests from
the all-time Best efforts of the run fit Predict uses, and men's world records."""

import importlib.util
import math
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import efforts as SE
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
MI = 1609.344


def _module(name, path):
    spec = importlib.util.spec_from_file_location(name, TESTS / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


model_ui = _module("model_ui", "ui/test_model_ui.py")
workout_tests = _module("workout_tests", "core/test_workouts.py")
predict_api = _module("predict_api", "server/test_predict_api.py")


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    """Six 20-minute synthetic road runs and the current run fit, made from four of them."""
    root = tmp_path_factory.mktemp("records")
    create_profile(root, "Me", pid="me")
    _, fid = model_ui.seed(root)
    with TestClient(create_app(root)) as c:
        c.root, c.fid = root, fid
        yield c


@pytest.fixture
def bare(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    with TestClient(create_app(tmp_path)) as c:
        c.root = tmp_path
        yield c


def parse(client, text, sport="run", **body):
    r = client.post("/api/p/me/workouts/parse", json={"sport": sport, "text": text, **body})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"], out["errors"]
    return out


def mmss(s):
    return f"{s // 60}:{s % 60:02d}"


def record_at(client, d):
    """(pace s/mi, date) of the monotone all-time best at duration ``d``, as Best efforts shows it."""
    out = client.get(f"/api/p/me/fits/{client.fid}/efforts", params={"sessions": "all", "capability": "false"}).json()
    line, i = out["lines"][0], out["x"].index(d)
    return line["y"][i] * 60, SE.local_date(A.get_activity(client.root, "me", line["aid"][i])).isoformat()


def test_a_step_faster_than_the_best_for_its_duration_is_flagged(seeded):
    pace, on = record_at(seeded, 300)
    fast, slow = math.floor(pace) - 10, math.ceil(pace) + 10
    r = parse(seeded, f"10min jog\n3x\n  5min @ {mmss(fast)}/mi\n  1min jog\n5min @ {mmss(slow)}/mi\n")
    text = f"faster than your best GAP for 5:00 ({fmt.pace(pace / MI, 'imperial')}, {on})"
    assert r["warnings"] == [{"line": 3, "records": [{"kind": "personal", "text": text}]}]
    # the rows as executed: each repetition of the step
    assert [bool(s["records"]) for s in r["steps"]] == [False, True, False, True, False, True, False, False]
    assert "Best efforts under fit" in r["records_note"]
    # the fit chosen, by id, is the same as the current one
    assert parse(seeded, f"5min @ {mmss(fast)}/mi\n", fit=seeded.fid)["warnings"][0]["records"][0]["text"] == text


def test_a_step_longer_than_every_effort_says_so(seeded):
    r = parse(seeded, "30min easy\n15min easy\n")
    assert r["warnings"] == [{"line": 1, "records": [{"kind": "personal", "text": "longer than any effort on record"}]}]


def test_a_world_record_breaking_step_is_flagged(seeded):
    r = parse(seeded, "5000m @ 3:50/mi\n3mi @ 4:30/mi\n3mi @ 4:30/mi +8%\n")
    world = {w["line"]: [x["text"] for x in w["records"] if x["kind"] == "world"] for w in r["warnings"]}
    assert world[1] == ["faster than the world record for 5,000 m (12:35)"]
    # flat, 4:30/mi is slower than the record for 3 mi; up 8 % its GAP is not
    assert world[2] == []
    (graded,) = world[3]
    assert re.fullmatch(r"faster than the world record for [\d.]+ mi on the flat \(\d+:\d\d\)", graded), graded


def test_heart_rate_and_power_steps_are_ignored(seeded):
    # a heart-rate step comes in without a target, so it is not checked; at easy, an hour would be
    step = {"duration_type": "time", "duration_value": 3_600_000, "target_type": "heart_rate", "target_value": 0,
            "custom_target_value_low": 250, "custom_target_value_high": 260}  # fmt: skip
    fit = workout_tests.fit_workout("running", "HR", [step])
    imp = seeded.post("/api/p/me/workouts/import", files={"file": ("hr.fit", fit)}).json()
    assert imp["text"] == "1h\n" and "heart rate" in imp["notes"][0]
    r = parse(seeded, imp["text"] + "1h easy\n")
    assert [w["line"] for w in r["warnings"]] == [2]
    ride = parse(seeded, "8min @ 900W\n20min @ 200%\n", "ride")
    assert ride["warnings"] == [] and ride["records_note"] is None
    assert all(s["records"] == [] for s in ride["steps"])


def test_without_a_fit_only_world_records(bare):
    r = parse(bare, "5000m @ 3:50/mi\n30min easy\n")
    assert r["warnings"] == [
        {"line": 1, "records": [{"kind": "world", "text": "faster than the world record for 5,000 m (12:35)"}]}
    ]
    assert r["records_note"] == "Checked against the men's world records only: there is no run fit."


def test_a_fit_without_efforts_gives_no_personal_flag(bare):
    ids, _ = model_ui.seed(bare.root)
    assert parse(bare, "30min easy\n")["warnings"]
    for aid in ids:
        assert bare.patch(f"/api/p/me/activities/{aid}", json={"exclude": True, "reason": "test"}).status_code == 200
    r = parse(bare, "30min easy\n")
    assert r["warnings"] == [] and r["records_note"].endswith("the fit's runs have no best efforts.")
    # a fit whose files cannot be read is left out the same way
    predict_api.seed_fit(bare.root, "me")
    r = parse(bare, "30min easy\n5000m @ 3:50/mi\n")
    assert [w["line"] for w in r["warnings"]] == [2] and "only" in r["records_note"]


def test_the_prediction_table_carries_the_records(seeded):
    pace, _ = record_at(seeded, 300)
    text = f"10min easy\n2x\n  5min @ {mmss(math.floor(pace) - 10)}/mi\n  1min jog\n"
    r = seeded.post("/api/p/me/predict", json={"source": {"kind": "workout", "sport": "run", "text": text}})
    assert r.status_code == 200, r.text
    rows = r.json()["steps"]
    assert [[x["kind"] for x in s["records"]] for s in rows] == [[], ["personal"], [], ["personal"], []]
