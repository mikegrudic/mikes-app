"""Records a planned run would break: for every window length, the workout's fastest window against the personal
best GAP for that length, read off a monotone best-effort curve, and against the men's world record for the distance
it covers."""

from datetime import date

import numpy as np
import pytest

from mikes_app.core import efforts as E
from mikes_app.core.curves import builtin
from mikes_app.core.pacing import M_TO_MI, world_record_pace_min_per_mi
from mikes_app.core.records import Best, Checked, check, power_curve
from mikes_app.core.workouts import Settings, flatten, parse_workout, step_lines, written, written_index

MI = 1609.344
S = Settings(easy_pace=600 / MI, threshold_pace=450 / MI)
DAYS = [date(2026, 10, d) for d in (1, 2, 3, 4)]
BEST = Best(d=np.array([60.0, 300.0, 600.0, 1200.0]), v=np.array([5.0, 4.5, 4.2, 4.0]), on=DAYS)


def no_grade(grade):
    return np.ones_like(grade)


def speed(pace_s_per_mi):
    return MI / pace_s_per_mi


def run(text, sport="run", best=BEST, factor=no_grade):
    w, errors = parse_workout(text, sport)
    assert not errors, errors
    return check(w, flatten(w, S), factor, best)


def flags(text, **kw):
    return run(text, **kw).flags


def wr_s(m):
    return world_record_pace_min_per_mi(m * M_TO_MI) * 60 * m * M_TO_MI


def beats_best(text, d, best=BEST):
    """Whether the fastest d-second window of a flat workout without open steps beats ``best`` at d, as shown."""
    w, _ = parse_workout(text, "run")
    flat = flatten(w, S)
    v = flat.channels["v"][1 : int(flat.t[-1]) + 1]
    top = max(v[i : i + d].mean() for i in range(len(v) - d + 1))
    return round(MI / top) < round(MI / best.at(d)[0])


def test_best_reads_the_curve_between_its_durations_as_cover_times_does():
    assert BEST.at(300) == (4.5, DAYS[1]) and BEST.at(30) == (5.0, DAYS[0])
    v, on = BEST.at(450)
    assert on == DAYS[2]  # the effort at or after the duration
    t, j = E.cover_times(BEST.v, v * 450, BEST.d)
    assert t == pytest.approx(450) and j == 2
    assert BEST.at(1200) == (4.0, DAYS[3]) and BEST.at(1200.5) is None


def test_two_intervals_together_beat_a_best_neither_beats_alone():
    best = Best(np.array([60.0, 150.0, 600.0, 3600.0]), np.array([speed(300), speed(360), speed(420), speed(480)]),
                DAYS)  # fmt: skip
    text = "10min easy\n1min @ 5:10/mi\n30s easy\n1min @ 5:10/mi\n10min easy\n"
    (f,) = flags(text, best=best)
    assert f.kind == "personal" and abs(f.duration_s - 150) <= 5 and f.on == DAYS[1]
    assert f.speed == pytest.approx(best.at(f.duration_s)[0])
    # both intervals and the jog between, and nothing of the warm-up or cool-down; a window a second later is as fast
    assert (f.start_s, f.steps, f.span_steps, f.spans) == (600, (1, 2, 3), (1, 2, 3), ((600, 750),))
    assert f.gap == pytest.approx(f.distance_m / f.duration_s) and round(MI / f.gap) < round(MI / f.speed)
    # each interval alone is slower than the best for a minute
    assert round(MI / speed(310)) > round(MI / best.at(60)[0])
    assert flags("10min easy\n1min @ 5:10/mi\n10min easy\n", best=best) == []


def test_a_single_fast_step_is_flagged_at_its_own_length():
    (f,) = flags("5min @ 5:50/mi\n5min easy\n")
    assert speed(350) > 4.5 > speed(360)
    assert (f.kind, f.duration_s, f.start_s, f.steps, f.span_steps) == ("personal", 300, 0, (0,), (0,))
    assert f.gap == pytest.approx(speed(350)) and f.distance_m == pytest.approx(300 * speed(350))
    assert (f.speed, f.on, f.graded) == (4.5, DAYS[1], False)
    # a distance step lasts its distance at its pace, a length checked as it is
    (f,) = flags("1mi @ 5:50/mi\n5min easy\n")
    assert f.kind == "personal" and f.duration_s == 350 and f.on == DAYS[2]
    assert f.speed == pytest.approx(BEST.at(350)[0])


def test_a_workout_slower_than_every_best_is_not_flagged():
    assert run("10min easy\n5min @ 6:00/mi\n5min easy\n") == Checked([])
    assert run("5min easy\n4x\n  1min @ 5:30/mi\n  2min jog\n") == Checked([])


def test_paces_are_compared_to_the_second_as_shown():
    record = MI / 361.3  # 6:01 /mi as shown
    best = Best(np.array([300.0]), np.array([record]), [DAYS[0]])
    assert flags("5min @ 6:01/mi\n", best=best) == []
    chk = run("5min @ 6:01/mi\n5min @ 6:00/mi\n", best=best)
    (f,) = chk.flags
    assert (f.duration_s, f.start_s, f.steps, f.speed) == (300, 300, (1,), record)
    assert chk.longest == 300.0  # the windows past it are checked against world records only


def test_longer_than_any_effort_on_record_is_one_note():
    chk = run("30min easy\n20min easy\n")
    assert chk == Checked([], longest=1200.0)
    assert run("20min easy\n").longest is None


def test_targets_that_are_not_a_pace_are_not_checked():
    assert flags("30min\n30min rest\n") == []  # no target; standing still
    assert run("30min\n20min easy\n").longest is None  # no window crosses a step without a target
    assert run("30min @ 400W\n30min @ 120%\n", "ride") == Checked([])


def test_each_repetition_of_a_fast_step_is_marked():
    w, _ = parse_workout("3x\n  5min @ 5:50/mi\n  5min jog\n", "run")
    (f,) = check(w, flatten(w, S), no_grade, BEST).flags
    assert (f.duration_s, f.start_s, f.steps) == (300, 0, (0,))  # the first of equal windows
    assert f.spans == ((0, 300), (600, 900), (1200, 1500)) and f.span_steps == (0, 2, 4)
    assert [written_index(w)[k] for k in f.span_steps] == [0, 0, 0]


def test_a_ramp_counts_second_by_second():
    (f,) = flags("10min @ 6:00/mi -> 5:00/mi\n")
    v0, v1 = speed(360), speed(300)
    v = 0.5 * (v0 + v1)
    # the window ends at the ramp's fast end, at the mean of its seconds' speeds
    assert f.kind == "personal" and f.start_s + f.duration_s == 600
    assert f.gap == pytest.approx(v0 + (v1 - v0) * (1 - f.duration_s / 1200))
    # its fast end beats a best its average does not
    best = Best(np.array([60.0, 300.0, 600.0]), np.array([speed(290), speed(320), speed(325)]), DAYS[:3])
    assert round(MI / v) > 325
    (f,) = flags("10min @ 6:00/mi -> 5:00/mi\n", best=best)
    assert f.start_s + f.duration_s == 600 and f.duration_s < 600


def test_a_grade_counts_through_the_grade_factor():
    assert flags("5min @ 7:00/mi\n") == []
    (f,) = flags("5min @ 7:00/mi +10%\n", factor=lambda g: 1 + 0.03 * g)
    assert f.kind == "personal" and f.graded and f.distance_m == pytest.approx(300 * speed(420) * 1.3)
    # Strava's GAP, used without a fit, past the end of its table
    strava = builtin("strava")
    assert strava.grade[-1] < 40
    f, w = flags("5min @ 7:00/mi +40%\n", factor=strava)
    assert (f.kind, w.kind) == ("personal", "world") and w.graded
    assert f.distance_m == w.distance_m == pytest.approx(300 * speed(420) * strava(np.array([40.0]))[0])


def test_world_record_for_the_distance_at_its_gap():
    (f,) = flags("5000m @ 3:50/mi\n", best=None)
    assert 5000 / speed(230) < wr_s(5000) < 5000 / speed(250)
    assert (f.kind, f.duration_s, f.start_s) == ("world", 714, 0)  # the whole seconds of the step
    assert f.distance_m == pytest.approx(714 * speed(230)) and f.wr_s == pytest.approx(wr_s(f.distance_m))
    assert flags("5000m @ 4:10/mi\n", best=None) == []
    # under a curve, a world record is also a personal best
    assert [f.kind for f in flags("5000m @ 3:50/mi\n")] == ["personal", "world"]


def test_world_record_windows_span_steps():
    # a mile at 3:50 is slower than the record's mile; two of them, 10 s apart, beat its two miles
    assert 230 > round(wr_s(MI))
    assert flags("1mi @ 3:50/mi\n5min easy\n", best=None) == []
    w, _ = parse_workout("2x\n  1mi @ 3:50/mi\n  10s rest\n", "run")
    (f,) = check(w, flatten(w, S), no_grade, None).flags
    assert f.kind == "world" and f.steps == (0, 1, 2) and f.duration_s < round(f.wr_s)
    assert f.wr_s == pytest.approx(wr_s(f.distance_m)) and f.distance_m > MI


def test_overlapping_flagged_lengths_make_one_flag_at_the_largest_margin():
    text = "5min @ 5:50/mi\n10min easy\n3min @ 5:20/mi\n10min easy\n"
    # windows of a minute up to a few past 3:00 are fastest around the 3:00 step; past them, inside the 5:00 step
    assert all(beats_best(text, d) for d in (60, 120, 180, 200, 240, 300))
    # one flag each, at the length beating its record by the most: the whole step, not the windows around it
    a, b = flags(text)
    assert (a.duration_s, a.start_s, a.steps) == (300, 0, (0,))
    assert (b.duration_s, b.start_s, b.steps) == (180, 900, (2,))


def test_without_a_curve_only_world_records():
    assert run("5min @ 5:50/mi\n5min easy\n", best=None) == Checked([])
    assert run("2h @ 7:00/mi\n", best=None).longest is None
    assert [f.kind for f in flags("5000m @ 3:50/mi\n", best=None)] == ["world"]


def test_step_lines_skip_blank_and_repeat_lines():
    text = "10min easy\n\n3x\n  3min @ 6:30/mi\n\n  2min jog\n5min easy\n"
    w, _ = parse_workout(text, "run")
    assert step_lines(text) == [1, 4, 6, 7] and len(written(w)) == 4
    assert written_index(w) == [0, 1, 2, 1, 2, 1, 2, 3]


def test_the_run_curve_is_the_fastest_window_at_each_length():
    text = "10min easy\n5min @ 5:50/mi\n5min easy\n"
    c = run(text).curve
    w, _ = parse_workout(text, "run")
    v = flatten(w, S).channels["v"][1:1201]
    assert {300, 1200} <= set(c.d.astype(int))  # the step's own length and the whole run
    for d in (1, 60, 300, int(c.d[np.searchsorted(c.d, 450)]), 1200):
        assert c.y[list(c.d).index(d)] == pytest.approx(max(v[i : i + d].mean() for i in range(len(v) - d + 1)))
    assert c.y[list(c.d).index(300)] == pytest.approx(speed(350))
    assert (np.diff(c.y) <= 1e-12).all()


def test_the_power_curve_is_the_highest_mean_power_at_each_length():
    w, errors = parse_workout("10min @ 200W\n3x\n  1min @ 400W\n  1min @ 100W\n", "ride")
    assert not errors
    flat = flatten(w, S)
    c = power_curve(flat)
    p = flat.channels["w"][1:961]
    assert {60, 960} <= set(c.d.astype(int))  # a step's length and the whole ride
    for d in (1, 60, int(c.d[np.searchsorted(c.d, 180)]), int(c.d[np.searchsorted(c.d, 700)]), 960):
        assert c.y[list(c.d).index(d)] == pytest.approx(max(p[i : i + d].mean() for i in range(len(p) - d + 1)))
    assert c.y[list(c.d).index(60)] == pytest.approx(400)
