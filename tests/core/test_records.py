"""Records a planned run's steps would break: a personal best GAP for the step's duration, read off a monotone
best-effort curve, and the men's world record for its distance."""

from datetime import date

import numpy as np
import pytest

from mikes_app.core import efforts as E
from mikes_app.core.curves import builtin
from mikes_app.core.pacing import M_TO_MI, world_record_pace_min_per_mi
from mikes_app.core.records import Best, Flag, check
from mikes_app.core.workouts import Settings, parse_workout, step_lines, written

MI = 1609.344
S = Settings(easy_pace=600 / MI, threshold_pace=450 / MI)
DAYS = [date(2026, 10, d) for d in (1, 2, 3, 4)]
BEST = Best(d=np.array([60.0, 300.0, 600.0, 1200.0]), v=np.array([5.0, 4.5, 4.2, 4.0]), on=DAYS)


def no_grade(grade):
    return np.ones_like(grade)


def flags(text, sport="run", best=BEST, factor=no_grade):
    w, errors = parse_workout(text, sport)
    assert not errors, errors
    return check(w, S, factor, best)


def speed(pace_s_per_mi):
    return MI / pace_s_per_mi


def test_best_reads_the_curve_between_its_durations_as_cover_times_does():
    assert BEST.at(300) == (4.5, DAYS[1]) and BEST.at(30) == (5.0, DAYS[0])
    v, on = BEST.at(450)
    assert on == DAYS[2]  # the effort at or after the duration
    t, j = E.cover_times(BEST.v, v * 450, BEST.d)
    assert t == pytest.approx(450) and j == 2
    assert BEST.at(1200) == (4.0, DAYS[3]) and BEST.at(1200.5) is None


def test_a_step_faster_than_the_best_for_its_duration_is_flagged():
    fast, slow = flags("5min @ 5:50/mi\n5min @ 6:00/mi\n")
    assert speed(350) > 4.5 > speed(360)
    assert fast == [Flag("personal", 300.0, 300 * speed(350), speed=4.5, on=DAYS[1])] and slow == []
    # a distance step lasts its distance at its pace
    ((f,),) = flags("1mi @ 5:50/mi\n")
    assert f.kind == "personal" and f.duration_s == pytest.approx(350) and f.on == DAYS[2]
    assert f.speed == pytest.approx(BEST.at(350)[0])


def test_paces_are_compared_to_the_second_as_shown():
    record = MI / 361.3  # 6:01 /mi as shown
    best = Best(np.array([300.0]), np.array([record]), [DAYS[0]])
    assert flags("5min @ 6:01/mi\n5min @ 6:00/mi\n", best=best) == [[], [Flag("personal", 300.0, 300 * speed(360),
                                                                                    speed=record, on=DAYS[0])]]  # fmt: skip


def test_longer_than_any_effort_on_record():
    (longer,), within = flags("30min easy\n20min easy\n")
    assert (longer.kind, longer.duration_s, longer.speed) == ("longer", 1800.0, None) and within == []


def test_targets_that_are_not_a_pace_are_not_checked():
    assert flags("30min\n30min rest\n") == [[], []]  # no target; standing still
    assert flags("30min @ 400W\n30min @ 120%\n", "ride") == [[], []]


def test_a_repeat_is_checked_once_per_step():
    w, _ = parse_workout("3x\n  5min @ 5:50/mi\n  1min jog\n", "run")
    out = check(w, S, no_grade, BEST)
    assert len(written(w)) == len(out) == 2
    assert [f.kind for f in out[0]] == ["personal"] and out[1] == []


def test_a_ramp_counts_at_its_average_speed():
    ((f,),) = flags("10min @ 6:00/mi -> 5:00/mi\n")
    v = 0.5 * (speed(360) + speed(300))
    assert f.kind == "personal" and f.distance_m == pytest.approx(600 * v)


def test_a_grade_counts_through_the_grade_factor():
    assert flags("5min @ 7:00/mi\n") == [[]]
    ((f,),) = flags("5min @ 7:00/mi +10%\n", factor=lambda g: 1 + 0.03 * g)
    assert f.kind == "personal" and f.distance_m == pytest.approx(300 * speed(420) * 1.3)
    # Strava's GAP, used without a fit, past the end of its table
    strava = builtin("strava")
    assert strava.grade[-1] < 40
    ((f, w),) = flags("5min @ 7:00/mi +40%\n", factor=strava)
    assert w.kind == "world" and f.distance_m == pytest.approx(300 * speed(420) * strava(np.array([40.0]))[0])


def test_world_record_for_the_distance_at_its_gap():
    (f,), slow = flags("5000m @ 3:50/mi\n5000m @ 4:10/mi\n", best=None)
    wr = world_record_pace_min_per_mi(5000 * M_TO_MI) * 60 * 5000 * M_TO_MI
    assert 5000 / speed(230) < wr < 5000 / speed(250)
    assert f.kind == "world" and f.distance_m == pytest.approx(5000) and f.wr_s == pytest.approx(wr) and slow == []
    # under a curve, a world record is also a personal best
    assert [f.kind for f in flags("5000m @ 3:50/mi\n")[0]] == ["personal", "world"]


def test_step_lines_skip_blank_and_repeat_lines():
    text = "10min easy\n\n3x\n  3min @ 6:30/mi\n\n  2min jog\n5min easy\n"
    w, _ = parse_workout(text, "run")
    assert step_lines(text) == [1, 4, 6, 7] and len(written(w)) == 4
