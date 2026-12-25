"""Workout text format, flattening, and the Zwift and FIT importers."""

import datetime
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from mikes_app.core.workouts import (
    EASY_FTP,
    EFFORTS,
    RACE_M,
    Repeat,
    Settings,
    Step,
    Target,
    flatten,
    format_workout,
    level,
    parse_workout,
    read_fit_workout,
    read_zwo,
    riegel_pace,
)

DATA = Path(__file__).parent.parent / "data"
MI = 1609.344
S = Settings(easy_pace=600 / MI, threshold_pace=450 / MI, ftp=280.0, cadence=88.0)

RUN_TEXT = """\
10min easy
5x
  3min @ 6:30/mi
  90s jog
2mi @ 7:00/mi +4%
20min @ 88%
400m @ 3:45/km -1.5%
10min @ easy -> threshold
1h30min
2min rest
"""
RIDE_TEXT = """\
15min @ 50% -> 75%
8min @ 250W 90rpm
3x
  30s @ 120% 105rpm
  30s rest
20min @ 88%
10min easy
"""


def parsed(text, sport):
    w, errors = parse_workout(text, sport)
    assert errors == []
    return w


# ---------------------------------------------------------------- text format


def test_each_construct_reads_as_written():
    w = parsed(RUN_TEXT, "run")
    s = w.steps
    assert s[0] == Step(duration_s=600.0, target=Target("effort", "easy"))
    assert s[1] == Repeat(5, (Step(duration_s=180.0, target=Target("pace", 390.0, "mi")),
                              Step(duration_s=90.0, target=Target("effort", "jog"))))  # fmt: skip
    assert s[2] == Step(distance=(2.0, "mi"), target=Target("pace", 420.0, "mi"), grade=4.0)
    assert s[3] == Step(duration_s=1200.0, target=Target("pct", 88.0))
    assert s[4] == Step(distance=(400.0, "m"), target=Target("pace", 225.0, "km"), grade=-1.5)
    assert s[5] == Step(duration_s=600.0, target=Target("effort", "easy"), ramp_to=Target("effort", "threshold"))
    assert s[6] == Step(duration_s=5400.0)
    assert s[7] == Step(duration_s=120.0, target=Target("effort", "rest"))
    r = parsed(RIDE_TEXT, "ride").steps
    assert r[0] == Step(duration_s=900.0, target=Target("pct", 50.0), ramp_to=Target("pct", 75.0))
    assert r[1] == Step(duration_s=480.0, target=Target("power", 250.0), cadence=90.0)
    assert r[2].steps[0] == Step(duration_s=30.0, target=Target("pct", 120.0), cadence=105.0)


def test_spelling_variants():
    a = parsed("10 min @ 6:30 / mi\n1 h 30 min\n5 x:\n  2 mi easy\n", "run")
    b = parsed("10min 6:30/mi\n1h30min\n5x\n  2mi @ easy\n", "run")
    assert a.steps == b.steps
    assert parsed("1.5mi\n90 seconds\n", "run").steps == (Step(distance=(1.5, "mi")), Step(duration_s=90.0))
    assert parsed("8min @ 250 watts\n", "ride").steps[0].target == Target("power", 250.0)


def test_round_trip():
    for text, sport in ((RUN_TEXT, "run"), (RIDE_TEXT, "ride")):
        w = parsed(text, sport)
        again = parsed(format_workout(w), sport)
        assert again == w
        assert format_workout(again) == format_workout(w)
    assert format_workout(parsed(RUN_TEXT, "run")) == RUN_TEXT
    assert format_workout(parsed("150s\n60s\n3700s\n0.25mi\n", "run")) == "2min30s\n1min\n1h1min40s\n0.25mi\n"


def test_errors_carry_line_numbers():
    text = """\
10min easy
  3min
5x
fast 5min
2mi @ 250W
3min @ 6:30/mi 90rpm
4x
  2x
    1min
10min @ 6:30/mi 7:00/mi
10min @ 55% ->
200m rest
"""
    w, errors = parse_workout(text, "run")
    assert w is None
    lines = [n for n, _ in errors]
    assert lines == [2, 3, 4, 5, 6, 8, 10, 11, 12]
    msgs = dict(errors)
    assert "repeat" in msgs[2] and "indented" in msgs[3]
    assert "duration" in msgs[4] and "watts" in msgs[5] and "rides" in msgs[6] and "nest" in msgs[8]
    assert "second target" in msgs[10] and "ramp" in msgs[11] and "rest" in msgs[12]
    _, errors = parse_workout("2mi easy\n10min @ 7:00/mi\n10min +2%\n", "ride")
    assert [n for n, _ in errors] == [1, 2, 3]
    assert parse_workout("", "run")[1] == [(1, "the workout has no steps")]
    assert parse_workout("10min wobble\n", "run")[1][0][0] == 1


def effort(name):
    return Target("effort", name)


def test_race_efforts_and_clock_durations():
    steps = parsed("1:30 @ 5k\n1:05:00 easy\n90:00\n5km @ 5k\n1mi 10k\n3min 3k pace\n2mi @ 7:00/mi\n", "run").steps
    assert steps == (
        Step(duration_s=90.0, target=effort("5k")),
        Step(duration_s=3900.0, target=effort("easy")),
        Step(duration_s=5400.0),
        Step(distance=(5.0, "km"), target=effort("5k")),
        Step(distance=(1.0, "mi"), target=effort("10k")),
        Step(duration_s=180.0, target=effort("3k")),
        Step(distance=(2.0, "mi"), target=Target("pace", 420.0, "mi")),
    )
    ramp = parsed("10min @ 10k pace -> 5k pace\n", "run").steps[0]
    assert (ramp.target, ramp.ramp_to) == (effort("10k"), effort("5k"))
    assert parsed("6x\n  1:30 @ 3k\n", "run").steps == (Repeat(6, (Step(duration_s=90.0, target=effort("3k")),)),)
    assert parsed("10 min @ 5K\n", "run").steps == parsed("10min 5k\n", "run").steps


def test_race_effort_and_clock_errors():
    def error(line, sport="run"):
        w, errors = parse_workout(line, sport)
        assert w is None and len(errors) == 1, (line, errors)
        return errors[0][1]

    assert "6:30/mi or 6:30/km" in error("1:30 @ 6:30")
    assert "00 to 59" in error("1:75 easy") and "00 to 59" in error("1:60:00 easy")
    assert "more than zero" in error("0:00 easy")
    assert "cannot read" in error("1:30:00:00 easy")
    assert "not a distance" in error("5k easy") and "5km" in error("5k easy")
    assert "unknown effort '15k'" in error("10min @ 15k")
    assert "5k pace applies to runs" in error("3min @ 5k", "ride")
    assert "10k pace applies to runs" in error("10min @ 50% -> 10k", "ride")


def test_race_paces_follow_threshold_by_riegel():
    s = Settings(threshold_pace=450 / MI)
    per_mi = {k: s.race_pace(k) * MI for k in RACE_M}
    assert per_mi == pytest.approx({"3k": 412.34, "5k": 425.17, "10k": 443.23}, abs=0.01)  # 6:52, 7:05, 7:23
    assert riegel_pace(s.threshold_pace, 3600 / s.threshold_pace) == pytest.approx(s.threshold_pace)  # a 1 h race
    # Riegel's time ratio between two race distances
    t5, t10 = (s.race_pace(k) * RACE_M[k] for k in ("5k", "10k"))
    assert t10 / t5 == pytest.approx(2**1.06)


def test_a_set_race_pace_overrides_riegel():
    s = Settings(threshold_pace=450 / MI, pace_5k=400 / MI)
    assert s.race_pace("5k") == 400 / MI
    assert s.race_pace("10k") == Settings(threshold_pace=450 / MI).race_pace("10k")


def test_level_of_each_named_effort():
    s = Settings(easy_pace=600 / MI, threshold_pace=450 / MI, pace_3k=390 / MI)
    want = {"easy": MI / 600, "jog": MI / 600, "recovery": MI / 600, "threshold": MI / 450, "rest": 0.0,
            "3k": MI / 390, "5k": 1 / s.race_pace("5k"), "10k": 1 / s.race_pace("10k")}  # fmt: skip
    assert set(want) == set(EFFORTS)
    assert {k: level(effort(k), "run", s) for k in EFFORTS} == pytest.approx(want)  # recovery unset: easy pace
    assert level(effort("recovery"), "run", replace(s, recovery_pace=660 / MI)) == pytest.approx(MI / 660)
    assert MI / 450 < want["10k"] < want["5k"] < want["3k"]
    for k in RACE_M:
        with pytest.raises(ValueError, match="runs"):
            level(effort(k), "ride", s)
    f = flatten(parsed("1:30 @ 5k\n1mi 10k\n", "run"), s)
    assert f.durations == pytest.approx([90, MI * s.race_pace("10k")])
    assert np.allclose(f.channels["v"][1 : f.bounds[1]], 1 / s.race_pace("5k"))


RACE_TEXT = """\
10min easy
6x
  90s 3k
  2min jog
1mi 10k
5km 5k
10min @ 10k -> 5k
"""


def test_race_efforts_round_trip():
    w = parsed(RACE_TEXT, "run")
    assert format_workout(w) == RACE_TEXT
    assert parsed(format_workout(w), "run") == w
    loose = parsed("10min easy\n6x\n  1:30 @ 3k pace\n  2:00 jog\n1mi @ 10k\n5km 5K\n10min @ 10k -> 5k pace\n", "run")
    assert loose == w


# ---------------------------------------------------------------- flattening


def test_flatten_durations_and_repeats():
    w = parsed("10min easy\n5x\n  3min @ 6:30/mi\n  90s jog\n", "run")
    f = flatten(w, S)
    assert len(f.steps) == 11 and f.reps[1] == (1, 5) and f.reps[-1] == (5, 5) and f.reps[0] is None
    assert f.durations.sum() == 600 + 5 * 270
    assert f.t[0] == 0 and f.t[-1] == 600 + 5 * 270 and np.all(np.diff(f.t) == 1)
    assert np.array_equal(np.diff(f.bounds)[1:], [180, 90] * 5)  # sample 0 opens the first step
    v = f.channels["v"]
    assert np.allclose(v[f.bounds[1] : f.bounds[2]], MI / 390)
    assert np.allclose(v[f.bounds[2] : f.bounds[3]], 1 / S.easy_pace)
    assert np.all(f.channels["g"] == 0)


def test_flatten_distance_steps_and_named_efforts():
    w = parsed("2mi @ 7:00/mi +4%\n1mi threshold\n1km @ 80%\n", "run")
    f = flatten(w, S)
    assert np.allclose(f.durations, [2 * 420, 450, 1000 * S.threshold_pace / 0.8])
    assert np.allclose(f.distances, [2 * MI, MI, 1000])
    assert np.all(f.channels["g"][f.bounds[0] + 1 : f.bounds[1]] == 4.0)
    covered = np.sum(f.channels["v"][1:] * np.diff(f.t))
    assert covered == pytest.approx(3 * MI + 1000, abs=1e-6)
    slower = flatten(w, Settings(easy_pace=S.easy_pace, threshold_pace=500 / MI))
    assert slower.durations[1] == pytest.approx(500)


def test_flatten_ramp_is_linear_in_time():
    f = flatten(parsed("10min @ 9:00/mi -> 7:00/mi\n", "run"), S)
    v = f.channels["v"]
    mid = 0.5 * (f.t[:-1] + f.t[1:])
    expect = MI / 540 + (MI / 420 - MI / 540) * mid / 600
    assert np.allclose(v[1:], expect)
    d = flatten(parsed("1mi @ easy -> threshold\n", "run"), S)
    assert d.durations[0] == pytest.approx(MI / (0.5 * (1 / S.easy_pace + 1 / S.threshold_pace)))


def test_flatten_ride():
    f = flatten(parsed(RIDE_TEXT, "ride"), S)
    w, cad = f.channels["w"], f.channels["cad"]
    assert w[f.bounds[1] + 5] == 250 and cad[f.bounds[1] + 5] == 90
    assert w[f.bounds[2] + 5] == pytest.approx(1.2 * S.ftp) and cad[f.bounds[2] + 5] == 105
    assert w[f.bounds[3] + 5] == 0 and cad[f.bounds[3] + 5] == 0  # rest: coasting
    assert w[f.bounds[-2] + 5] == pytest.approx(EASY_FTP * S.ftp) and cad[f.bounds[-2] + 5] == S.cadence
    assert w[1] == pytest.approx(S.ftp * (0.5 + 0.25 * 0.5 / 900))
    assert "v" not in f.channels and np.all(np.isnan(f.distances))


def test_flatten_partial_last_second():
    f = flatten(parsed("400m @ 6:00/mi\n", "run"), S)
    T = 400 * 360 / MI
    assert f.t[-1] == pytest.approx(T) and f.t[-2] == np.floor(T)
    assert np.sum(f.channels["v"][1:] * np.diff(f.t)) == pytest.approx(400)


# ---------------------------------------------------------------- Zwift


def test_zwo_import():
    imp = read_zwo((DATA / "workout_sample.zwo").read_bytes())
    w = imp.workout
    assert w.name == "Sample over-unders" and w.sport == "ride"
    s = w.steps
    assert s[0] == Step(duration_s=600.0, target=Target("pct", 40.0), ramp_to=Target("pct", 75.0), cadence=85.0)
    assert s[1] == Step(duration_s=300.0, target=Target("pct", 88.0), cadence=90.0)
    assert s[2] == Repeat(4, (Step(duration_s=60.0, target=Target("pct", 120.0), cadence=100.0),
                              Step(duration_s=90.0, target=Target("pct", 50.0), cadence=80.0)))  # fmt: skip
    assert s[3] == Step(duration_s=240.0, target=Target("pct", 60.0), ramp_to=Target("pct", 95.0))
    assert s[4] == Step(duration_s=120.0) and s[5] == Step(duration_s=20.0)
    assert s[6] == Step(duration_s=300.0, target=Target("pct", 70.0), ramp_to=Target("pct", 35.0))
    assert len(s) == 7
    notes = " | ".join(imp.notes)
    assert "free ride" in notes and "max effort" in notes and "<Bogus>" in notes
    assert parsed(format_workout(w), "ride").steps == w.steps


def test_zwo_run_by_distance():
    xml = b"""<workout_file><name>R</name><sportType>run</sportType><durationType>distance</durationType>
    <workout><SteadyState Duration="1000" Power="0.9" pace="2" Cadence="170"/></workout></workout_file>"""
    imp = read_zwo(xml)
    assert imp.workout.sport == "run"
    assert imp.workout.steps == (Step(distance=(1000.0, "m"), target=Target("pct", 90.0)),)
    assert len(imp.notes) == 2  # the pace reference and the run cadence


def test_zwo_rejects_other_xml():
    with pytest.raises(ValueError, match="Zwift"):
        read_zwo(b"<gpx></gpx>")
    with pytest.raises(ValueError, match="Zwift"):
        read_zwo(b"not xml")


# ---------------------------------------------------------------- FIT


def fit_workout(sport, name, steps):
    """FIT workout file bytes from workout_step dicts with raw field values (time in ms, distance in cm, speed
    in mm/s; power below 1000 % FTP, else W + 1000)."""
    sdk = pytest.importorskip("garmin_fit_sdk")
    num = sdk.Profile["mesg_num"]
    e = sdk.Encoder()
    e.write_mesg({"mesg_num": num["FILE_ID"], "type": "workout", "manufacturer": "development", "product": 0,
                  "serial_number": 1, "time_created": datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)})  # fmt: skip
    e.write_mesg({"mesg_num": num["WORKOUT"], "wkt_name": name, "sport": sport, "num_valid_steps": len(steps)})
    for i, s in enumerate(steps):
        e.write_mesg({"mesg_num": num["WORKOUT_STEP"], "message_index": i, **s})
    return bytes(e.close())


RUN_STEPS = [
    dict(duration_type="time", duration_value=600_000, target_type="open", intensity="warmup"),
    dict(duration_type="distance", duration_value=80_000, target_type="speed", target_value=0,
         custom_target_value_low=4000, custom_target_value_high=4200, intensity="active"),
    dict(duration_type="time", duration_value=90_000, target_type="open", intensity="rest"),
    dict(duration_type="repeat_until_steps_cmplt", duration_value=1, target_value=5),
    dict(duration_type="open", target_type="heart_rate", target_value=0, custom_target_value_low=240,
         custom_target_value_high=250),
    dict(duration_type="distance", duration_value=160_934, target_type="speed", target_value=3),
    dict(duration_type="time", duration_value=600_000, target_type="heart_rate", target_value=2, intensity="cooldown"),
]  # fmt: skip


def test_fit_fixture_is_reproducible():
    """The tracked run fixture is this builder's output."""
    assert fit_workout("running", "Repeats", RUN_STEPS) == (DATA / "workout_repeats.fit").read_bytes()


def test_fit_run_import():
    imp = read_fit_workout((DATA / "workout_repeats.fit").read_bytes(), "mi")
    w = imp.workout
    assert (w.name, w.sport) == ("Repeats", "run")
    pace = Target("pace", float(round(MI / 4.1)), "mi")
    assert w.steps == (
        Step(duration_s=600.0),
        Repeat(5, (Step(distance=(0.8, "km"), target=pace), Step(duration_s=90.0, target=Target("effort", "rest")))),
        Step(distance=(1.0, "mi")),
        Step(duration_s=600.0),
    )
    assert len(imp.notes) == 3
    assert "step 5" in imp.notes[0] and "lap button" in imp.notes[0]
    assert "step 6" in imp.notes[1] and "zone" in imp.notes[1]
    assert "step 7" in imp.notes[2] and "heart rate" in imp.notes[2]
    assert parse_workout(format_workout(w), "run")[0].steps == w.steps


def test_fit_ride_import_power_and_cadence():
    data = fit_workout("cycling", "Ride", [
        dict(duration_type="time", duration_value=300_000, target_type="power", target_value=0,
             custom_target_value_low=1240, custom_target_value_high=1260),
        dict(duration_type="time", duration_value=120_000, target_type="power", target_value=0,
             custom_target_value_low=85, custom_target_value_high=95, secondary_target_type="cadence",
             secondary_target_value=0, secondary_custom_target_value_low=88, secondary_custom_target_value_high=92),
        dict(duration_type="time", duration_value=60_000, target_type="cadence", target_value=0,
             custom_target_value_low=95, custom_target_value_high=105),
        dict(duration_type="repeat_until_steps_cmplt", duration_value=0, target_value=3),
        dict(duration_type="distance", duration_value=500_000, target_type="open"),
        dict(duration_type="calories", duration_value=100, target_type="open"),
    ])  # fmt: skip
    imp = read_fit_workout(data)
    assert imp.workout.sport == "ride"
    assert imp.workout.steps == (
        Repeat(3, (Step(duration_s=300.0, target=Target("power", 250.0)),
                   Step(duration_s=120.0, target=Target("pct", 90.0), cadence=90.0),
                   Step(duration_s=60.0, cadence=100.0))),
    )  # fmt: skip
    assert len(imp.notes) == 2 and "distance" in imp.notes[0] and "calories" in imp.notes[1]


def test_fit_nested_repeat_is_unrolled():
    data = fit_workout("running", "N", [
        dict(duration_type="time", duration_value=60_000, target_type="open"),
        dict(duration_type="repeat_until_steps_cmplt", duration_value=0, target_value=2),
        dict(duration_type="time", duration_value=30_000, target_type="open"),
        dict(duration_type="repeat_until_steps_cmplt", duration_value=0, target_value=3),
    ])  # fmt: skip
    imp = read_fit_workout(data)
    assert imp.workout.steps == (Repeat(3, (Step(duration_s=60.0), Step(duration_s=60.0), Step(duration_s=30.0))),)
    assert "unrolled" in imp.notes[0]


def test_fit_rejects_non_workouts():
    with pytest.raises(ValueError):
        read_fit_workout(b"garbage")
    with pytest.raises(ValueError, match="running and cycling"):
        read_fit_workout(fit_workout("swimming", "S", [dict(duration_type="time", duration_value=1000)]))
