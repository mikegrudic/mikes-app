"""Records a workout's windows would break, in the Predict tab's parse and prediction responses: personal bests from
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
efforts_api = _module("efforts_api", "server/test_efforts_api.py")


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


def curve(client):
    out = client.get(f"/api/p/me/fits/{client.fid}/efforts", params={"sessions": "all", "capability": "false"}).json()
    return out["x"], out["lines"][0]


def record_at(client, d):
    """(pace s/mi, date) of the monotone all-time best at duration ``d``, as Best efforts shows it."""
    x, line = curve(client)
    i = x.index(d)
    return line["y"][i] * 60, SE.local_date(A.get_activity(client.root, "me", line["aid"][i])).isoformat()


LONGER = re.compile(r"Longer than any effort on record \((\d+:\d\d)\): windows past that are checked against the "
                    r"men's world records only")  # fmt: skip


def personal(r):
    return [w for w in r["warnings"] if w["kind"] == "personal"]


def test_a_step_faster_than_the_best_for_its_duration_is_flagged(seeded):
    pace, on = record_at(seeded, 300)
    fast, slow = math.floor(pace) - 10, math.ceil(pace) + 10
    # a rest around each repetition: no longer window, which the synthetic runs' steep curve would favour, beats a best
    r = parse(seeded, f"3x\n  5min @ {mmss(fast)}/mi\n  5min rest\n5min @ {mmss(slow)}/mi\n")
    best = f"faster than your best 5:00 GAP ({fmt.pace(pace / MI, 'imperial')}, {on})"
    text = f"5:00 from 0:00 to 5:00 (line 2) at {mmss(fast)} /mi GAP: {best}"
    name = f"5:00 at {mmss(fast)} /mi GAP: faster than your best 5:00 GAP, {fmt.pace(pace / MI, 'imperial')}"
    (w,) = personal(r)
    assert w == {"kind": "personal", "text": text, "name": name, "lines": [2],
                 "steps": [0, 2, 4], "window": [0.0, 5.0], "spans": [[0.0, 5.0], [10.0, 15.0], [20.0, 25.0]]}  # fmt: skip
    # the rows as executed: each repetition of the step
    assert [bool(s["records"]) for s in r["steps"]] == [True, False, True, False, True, False, False]
    assert r["steps"][0]["records"] == [{"kind": "personal", "text": text}]
    assert "Best efforts under fit" in r["records_note"]
    # the fit chosen, by id, is the same as the current one
    (w,) = parse(seeded, f"5min @ {mmss(fast)}/mi\n", fit=seeded.fid)["warnings"]
    assert w["text"] == f"5:00 from 0:00 to 5:00 (line 1) at {mmss(fast)} /mi GAP: {best}"


def test_windows_across_steps_are_flagged_by_their_lines(seeded):
    # two minutes, each slower than the best for a minute, with a float between: together, faster than the best
    # for about 2:30
    p60, _ = record_at(seeded, 60)
    p149, on = record_at(seeded, 149)
    rep = math.ceil(p60) + 2
    target = MI / (math.floor(p149) - 6)  # m/s over the 2:30, a few seconds per mile inside the best
    flt = math.floor(MI / ((150 * target - 120 * MI / rep) / 30))
    assert flt > rep
    r = parse(seeded, f"10min easy\n1min @ {mmss(rep)}/mi\n30s @ {mmss(flt)}/mi\n1min @ {mmss(rep)}/mi\n5min easy\n")
    (w,) = r["warnings"]
    m = re.fullmatch(r"(2:\d\d) from 10:00 to (12:\d\d) \(lines 2–4\) at (\d:\d\d) /mi GAP: faster than your "
                     r"best \1 GAP \((\d:\d\d) /mi, (\d{4}-\d\d-\d\d)\)", w["text"])  # fmt: skip
    assert m and m[1] == "2:29" and m[3] < m[4] and m[5] == on, w["text"]  # the grid's length just inside 2:30
    assert w["lines"] == [2, 3, 4] and w["steps"] == [1, 2, 3] and w["spans"] == [[10.0, 12.5]]
    assert [bool(s["records"]) for s in r["steps"]] == [False, True, True, True, False]


def test_a_workout_longer_than_every_effort_says_so_once(seeded):
    r = parse(seeded, "30min easy\n15min easy\n")
    (w,) = r["warnings"]
    longest = SE.all_time_best(seeded.root, "me", seeded.fid)[0].d[-1]
    assert LONGER.fullmatch(w["text"])[1] == fmt.duration(longest)
    assert w | {"text": None} == {"kind": "longer", "text": None, "name": None, "lines": [], "steps": [],
                                  "window": None, "spans": []}  # fmt: skip
    assert all(s["records"] == [] for s in r["steps"])


def test_a_world_record_breaking_step_is_flagged(seeded):
    def world(text):
        return [w["text"] for w in parse(seeded, text)["warnings"] if w["kind"] == "world"]

    assert world("5000m @ 3:50/mi\n") == [
        "11:54 from 0:00 to 11:54 (line 1) at 3:50 /mi GAP: faster than the world record for 3.10 mi (12:35)"
    ]
    # flat, 4:30/mi is slower than the record for 3 mi; up 8 % its GAP is not
    assert world("3mi @ 4:30/mi\n") == []
    (graded,) = world("3mi @ 4:30/mi +8%\n")
    assert re.fullmatch(r"13:30 from 0:00 to 13:30 \(line 1\) at \d:\d\d /mi GAP: faster than the world record for "
                        r"[\d.]+ mi on the flat \(\d+:\d\d\)", graded), graded  # fmt: skip


def test_heart_rate_and_power_steps_are_ignored(seeded):
    # a heart-rate step comes in without a target, so it is not checked; at easy, an hour would be
    step = {"duration_type": "time", "duration_value": 3_600_000, "target_type": "heart_rate", "target_value": 0,
            "custom_target_value_low": 250, "custom_target_value_high": 260}  # fmt: skip
    fit = workout_tests.fit_workout("running", "HR", [step])
    imp = seeded.post("/api/p/me/workouts/import", files={"file": ("hr.fit", fit)}).json()
    assert imp["text"] == "1h\n" and "heart rate" in imp["notes"][0]
    assert parse(seeded, imp["text"] + "15min easy\n")["warnings"] == []  # no window crosses it
    assert [w["kind"] for w in parse(seeded, imp["text"] + "1h easy\n")["warnings"]] == ["longer"]
    ride = parse(seeded, "8min @ 900W\n20min @ 200%\n", "ride")
    assert ride["warnings"] == [] and ride["records_note"] is None
    assert all(s["records"] == [] for s in ride["steps"])


def test_without_a_fit_only_world_records(bare):
    r = parse(bare, "5000m @ 3:50/mi\n30min easy\n")
    text = "11:55 from 0:00 to 11:55 (line 1) at 3:50 /mi GAP: faster than the world record for 3.11 mi (12:36)"
    assert [(w["kind"], w["text"], w["lines"]) for w in r["warnings"]] == [("world", text, [1])]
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
    assert [w["lines"] for w in r["warnings"]] == [[2]] and "only" in r["records_note"]


def test_the_prediction_table_carries_the_records(seeded):
    pace, _ = record_at(seeded, 300)
    text = f"2x\n  5min @ {mmss(math.floor(pace) - 10)}/mi\n  5min rest\n10min easy\n"
    r = seeded.post("/api/p/me/predict", json={"source": {"kind": "workout", "sport": "run", "text": text}})
    assert r.status_code == 200, r.text
    rows = r.json()["steps"]
    assert [[x["kind"] for x in s["records"]] for s in rows] == [["personal"], [], ["personal"], [], []]
    # and the windows, for the charts
    (w,) = personal(r.json())
    assert w["spans"] == [[0.0, 5.0], [10.0, 15.0]] and w == personal(parse(seeded, text))[0]


def test_the_workout_is_compared_with_the_all_time_best(seeded):
    pace, _ = record_at(seeded, 300)
    c = parse(seeded, f"10min easy\n5min @ {mmss(math.floor(pace) - 10)}/mi\n5min easy\n")["compared"]
    assert c["title"] == "Best GAP by duration" and c["x"][0] >= 5 and c["x"][-1] == 1200
    me, best = c["lines"]
    assert (me["label"], best["label"]) == ("This workout", "All-time best") and "fit 'Run road" in c["about"]
    i = c["x"].index(300)
    assert best["y"][i] * 60 == pytest.approx(pace) and me["y"][i] * 60 == pytest.approx(math.floor(pace) - 10)
    # past the longest effort on record, the best has no value
    longest = SE.all_time_best(seeded.root, "me", seeded.fid)[0].d[-1]
    c = parse(seeded, "30min easy\n15min easy\n")["compared"]
    assert all((y is None) == (x > longest) for x, y in zip(c["x"], c["lines"][1]["y"], strict=True))


def test_a_ride_is_compared_with_the_ride_fits_best_power(bare):
    text = "10min @ 150W\n3x\n  1min @ 400W\n  1min @ 100W\n"
    c = parse(bare, text, "ride")["compared"]
    assert [ln["label"] for ln in c["lines"]] == ["This workout"] and c["note"] == "No Best efforts to compare with."
    _, fid = efforts_api.seed_rides(bare.root)
    r = parse(bare, text, "ride", fit=fid)
    c = r["compared"]
    assert c["title"] == "Best power by duration" and not c["y_invert"] and r["warnings"] == []
    me, best = c["lines"]
    assert me["y"][c["x"].index(60)] == pytest.approx(400)
    out = efforts_api.efforts(bare, fid, sessions="all", capability="false")
    assert best["y"][c["x"].index(60)] == pytest.approx(efforts_api.at(out, 0, 60))


def test_a_workout_standing_still_has_no_comparison(bare):
    assert parse(bare, "10min rest\n")["compared"] is None
