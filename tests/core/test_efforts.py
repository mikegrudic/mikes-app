"""Mean-maximal (best effort) curves: known answers, pieces cut at pauses, gaps and flagged stretches, envelopes."""

import numpy as np
import pytest
from hrmodel.sessions import make_session

from mikes_app.core import efforts as E
from mikes_app.store.activities import drop_bad

D = E.DURATIONS


def curve(t, x, reset=None, durations=D):
    t, x = np.asarray(t, float), np.asarray(x, float)
    reset = np.zeros(len(t), bool) if reset is None else reset
    ok = np.isfinite(x)
    g = E.to_grid(t, E.piece_starts(t, reset, ok), ok)
    best, start = E.mean_max(x[g.rec], g.room, durations)
    return best, np.where(start >= 0, g.t[np.maximum(start, 0)], np.nan)


def at(best, d, durations=D):
    i = np.searchsorted(durations, d)
    assert durations[i] == d, f"{d} s is not on the grid"
    return best[i]


EVERY = np.arange(1, 4000)  # every whole second, for exact lengths


def test_grid_has_the_key_durations_and_is_log_spaced():
    assert D[0] == 1 and D[-1] == E.MAX_S and set(E.KEY_DURATIONS) <= set(D.tolist())
    assert np.all(np.diff(D) > 0)
    per_decade = np.histogram(np.log10(D[D >= 100]), bins=np.arange(2, 6))[0]
    assert per_decade.min() > 50


def test_constant_effort_gives_a_flat_curve():
    t = np.arange(3600.0)
    best, start = curve(t, np.full(3600, 200.0))
    reach = D <= 3600
    assert np.allclose(best[reach], 200.0) and np.isnan(best[~reach]).all()
    assert np.all(start[reach] + D[reach] <= 3600)


def test_planted_interval_is_found_and_diluted_beyond_its_length():
    t = np.arange(3600.0)
    x = np.full(3600, 100.0)
    x[1000:1300] = 300.0  # 300 s at 300
    best, start = curve(t, x)
    for d in (5, 60, 120, 300):
        assert at(best, d) == pytest.approx(300.0)
        assert 1000 <= at(start, d) <= 1300 - d
    for d in (600, 1200, 1800, 3600):
        assert at(best, d) == pytest.approx((300 * 300 + 100 * (d - 300)) / d)
        s = at(start, d)
        assert s <= 1000 and s + d >= 1300  # the window holds the whole interval


def test_held_samples_count_for_their_step():
    # records every 2 s, each value held until the next: a 4 s window over two records at 300 means 300
    t = np.arange(0, 600, 2.0)
    x = np.full(len(t), 100.0)
    x[100:102] = 300.0  # records at 200 and 202 s cover 200..203
    best, _ = curve(t, x)
    assert at(best, 4) == pytest.approx(300.0)
    assert at(best, 5) == pytest.approx((4 * 300 + 100) / 5)


def test_windows_never_span_a_pause_or_a_gap():
    a = np.arange(0.0, 1800.0)
    t = np.r_[a, a + 1860.0]  # a 61 s pause: the HR model's reset
    s = make_session(t, np.full(len(t), 120.0), {"w": np.full(len(t), 200.0)})
    best, _start = curve(s.t, s.channels["w"], s.reset, EVERY)
    assert at(best, 1800, EVERY) == pytest.approx(200.0) and np.isnan(at(best, 1801, EVERY))
    # a 10 s hole in 1 s records is a gap; a 3 s one is not
    t = np.r_[np.arange(0.0, 1000.0), np.arange(1010.0, 2000.0)]
    best, _ = curve(t, np.full(len(t), 200.0), durations=EVERY)
    assert np.isnan(at(best, 1001, EVERY)) and at(best, 1000, EVERY) == pytest.approx(200.0)
    t = np.r_[np.arange(0.0, 1000.0), np.arange(1003.0, 2000.0)]
    best, _ = curve(t, np.full(len(t), 200.0))
    assert at(best, 1800) == pytest.approx(200.0)
    # a value that is not finite cuts the recording too
    x = np.full(2000, 200.0)
    x[999] = np.nan
    best, _ = curve(np.arange(2000.0), x, durations=EVERY)
    assert np.isnan(at(best, 1001, EVERY)) and at(best, 1000, EVERY) == pytest.approx(200.0)


def test_a_spike_sets_the_record_until_it_is_flagged():
    t = np.arange(1200.0)
    v = np.full(1200, 3.0)
    v[600:606] = 15.0  # a GPS spike
    s = make_session(t, np.full(1200, 140.0), {"v": v, "g": np.zeros(1200)})
    before, start = curve(s.t, s.channels["v"], s.reset)
    assert at(before, 5) == pytest.approx(15.0) and at(start, 5) in (600.0, 601.0)
    assert at(before, 1200) == pytest.approx((1194 * 3 + 6 * 15) / 1200)  # one window holds all of it
    f = drop_bad(s, [[598.0, 608.0]])
    after, start = curve(f.t, f.channels["v"], f.reset, EVERY)
    assert np.nanmax(after) == pytest.approx(3.0) and at(after, 5, EVERY) == pytest.approx(3.0)
    # nothing reaches across the flagged stretch: the longest piece is 0..597 s
    assert at(after, 598, EVERY) == pytest.approx(3.0) and np.isnan(at(after, 599, EVERY))


def test_envelope_names_the_session_and_the_window():
    t = np.arange(3600.0)
    sprint = np.full(3600, 100.0)
    sprint[2000:2030] = 500.0
    steady = np.full(3600, 250.0)
    short = np.full(600, 280.0)
    curves = [curve(t, sprint), curve(t, steady), curve(t[:600], short)]
    env = E.envelope(np.array([c[0] for c in curves]), np.array([c[1] for c in curves]))
    assert at(env.which, 15) == 0 and at(env.best, 15) == pytest.approx(500.0) and 2000 <= at(env.start, 15) <= 2015
    assert at(env.which, 300) == 2 and at(env.best, 300) == pytest.approx(280.0)
    assert at(env.which, 3600) == 1 and at(env.best, 3600) == pytest.approx(250.0)
    assert at(env.which, 7200) == -1 and np.isnan(at(env.best, 7200)) and np.isnan(at(env.start, 7200))
    top = E.contenders(np.array([c[0] for c in curves]), 3)
    assert top[np.searchsorted(D, 300)].tolist() == [2, 1, 0]
    assert top[np.searchsorted(D, 3600)].tolist() == [1, 0, -1]


def test_window_means_and_constant_work():
    x = np.arange(10.0)
    c = np.r_[0.0, np.cumsum(x)]
    assert E.window_means(c, [0, 5], [2, 5]).tolist() == [0.5, 7.0]
    assert E.window_means(np.stack([c, 2 * c]), [1], [3]).tolist() == [[2.0], [4.0]]
    d = D[D <= 3600]
    assert E.constant_work(20000.0 / d, d) == pytest.approx(20000.0)
    assert E.constant_work(np.full(3, np.nan), D[:3]) is None


# --- the monotone curve and race-distance times ---------------------------------------------------------------


def test_monotone_is_non_increasing_and_keeps_a_curve_that_already_is():
    rng = np.random.default_rng(0)
    raw = np.r_[np.sort(rng.uniform(2, 6, 40))[::-1] + rng.normal(0, 0.3, 40), np.full(5, np.nan)]
    m = E.monotone(raw)
    assert np.all(np.diff(m[:40]) <= 0) and np.all(m[:40] >= raw[:40]) and np.isnan(m[40:]).all()
    already = np.r_[np.linspace(6, 2, 30), np.nan]
    assert np.array_equal(E.monotone(already), already, equal_nan=True)
    # along the last axis, draw by draw
    assert np.array_equal(E.monotone(np.stack([raw, raw])), np.stack([m, m]), equal_nan=True)


def test_a_dip_is_filled_from_the_longer_effort_that_reports_where_it_was_held():
    durations = np.array([5, 10, 20, 40, 80])
    env = E.Envelope(
        best=np.array([6.0, 4.0, 4.5, 3.0, np.nan]),  # 10 s dips below the 20 s best
        which=np.array([0, 1, 2, 1, -1]),
        start=np.array([100.0, 200.0, 300.0, 400.0, np.nan]),
    )
    m = E.monotone_envelope(env, durations)
    assert m.best[:4].tolist() == [6.0, 4.5, 4.5, 3.0] and np.isnan(m.best[4])
    assert m.which.tolist() == [0, 2, 2, 1, -1]  # 10 s inherits session 2's 20 s effort
    assert m.start[1] == 300.0 and m.held[1] == 20 and m.held[2] == 20 and m.held[0] == 5
    assert np.isnan(m.held[4]) and np.isnan(m.start[4])


def test_cover_time_of_a_constant_speed_is_distance_over_speed():
    speed = np.where(D <= 7200, 4.0, np.nan)
    for dist in (1609.344, 5000.0, 21097.5):
        t, j = E.cover_times(speed, dist)
        assert t == pytest.approx(dist / 4.0, rel=1e-12) and D[j - 1] < dist / 4.0 <= D[j]
    # longer than anything the data reach: no value; nor when the first duration already covers it
    t, j = E.cover_times(speed, 4.0 * 7200 + 1)
    assert np.isnan(t) and j == -1
    t, j = E.cover_times(speed, 2.0)
    assert np.isnan(t) and j == -1


def test_cover_time_from_a_planted_fast_interval():
    t = np.arange(3600.0)
    v = np.full(3600, 3.0)
    v[1000:1300] = 5.0  # 300 s at 5 m/s
    best, start = curve(t, v)
    env = E.monotone_envelope(E.envelope(best[None], start[None]))
    tc, _ = E.cover_times(env.best, 1000.0)  # 200 s at 5 m/s, inside the interval
    assert tc == pytest.approx(200.0, rel=1e-9)
    # past the interval the best is diluted: 2000 m in t s with 300 s at 5 and the rest at 3
    tc, _ = E.cover_times(env.best, 2000.0)
    assert tc == pytest.approx((2000.0 - 300.0 * 5.0) / 3.0 + 300.0, rel=1e-9)


def test_cover_time_takes_the_first_crossing():
    durations = np.array([10.0, 20.0, 30.0, 40.0])
    speed = np.array([9.0, 5.5, 3.0, 3.0])  # distance 90, 110, 90, 120: crosses 100 m first between 10 and 20 s
    tc, j = E.cover_times(speed, 100.0, durations)
    assert tc == pytest.approx(15.0) and j == 1
    draws = np.stack([speed, speed, np.array([5.0, 5.0, 4.0, 3.2])])  # third: 50, 100: exactly at 20 s
    tc, j = E.cover_times(draws, 100.0, durations)
    assert tc.tolist() == pytest.approx([15.0, 15.0, 20.0]) and j.tolist() == [1, 1, 1]
