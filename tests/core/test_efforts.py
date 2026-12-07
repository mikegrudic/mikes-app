"""Mean-maximal (best effort) curves: known answers, pieces cut at pauses, gaps and flagged stretches, envelopes; and
TAP effort per sample."""

import numpy as np
import pytest
from hrmodel.sessions import make_session

from mikes_app.core import efforts as E
from mikes_app.core.pacing import STOPPED_M_PER_S, Tap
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


def test_window_means():
    x = np.arange(10.0)
    c = np.r_[0.0, np.cumsum(x)]
    assert E.window_means(c, [0, 5], [2, 5]).tolist() == [0.5, 7.0]
    assert E.window_means(np.stack([c, 2 * c]), [1], [3]).tolist() == [[2.0], [4.0]]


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


# --- TAP: trail samples at the flat-road speed of the same steady heart rate ----------------------------------

# p_d = 0: k_ss = k + d tau_w = 24 at every pace, so a 6 bpm offset is delta = 0.25 m/s and u = w + delta
TAP = Tap(offset=6.0, k=12.0, slow=12.0, p_d=0.0)
DELTA = 0.25


def trail_run(n=3600, seed=0):
    """GAP speed per second of a run with a road stretch, trail with stops in it, and the trail mask."""
    rng = np.random.default_rng(seed)
    w = rng.uniform(2.0, 4.0, n)
    trail = np.zeros(n, bool)
    trail[600:3000] = True
    w[1200:1260] = 0.0  # a stop on trail
    w[2000:2010] = 0.1  # shuffling, under STOPPED_M_PER_S
    w[300:320] = 0.0  # a stop on road
    return w, trail


def test_tap_effort_is_gap_raised_by_delta_on_moving_trail():
    w, trail = trail_run()
    u = E.tap_effort(w, trail, TAP)
    moving = trail & (w >= STOPPED_M_PER_S)
    assert np.allclose(u[moving], w[moving] + DELTA, rtol=0, atol=1e-12)
    assert np.array_equal(u[~trail], w[~trail])  # road: its GAP, a stop included
    # an all-trail moving run: the TAP curve is the GAP curve raised by delta at every duration
    t = np.arange(1800.0)
    w = np.random.default_rng(1).uniform(2.0, 4.0, 1800)
    gap, _ = curve(t, w)
    tap, _ = curve(t, E.tap_effort(w, np.ones(1800, bool), TAP))
    ok = np.isfinite(gap)
    assert np.allclose(tap[ok], gap[ok] + DELTA, rtol=0, atol=1e-9)


def test_stops_on_trail_stay_zero():
    w, trail = trail_run()
    u = E.tap_effort(w, trail, TAP)
    assert (u[1200:1260] == 0).all() and (u[2000:2010] == 0).all()
    # so a window over the stop gains delta on its moving seconds only
    assert u[1180:1280].mean() == pytest.approx(w[1180:1280].mean() + DELTA * 40 / 100, abs=1e-12)
    # missing values stay missing
    w[50] = np.nan
    trail[50] = True
    assert np.isnan(E.tap_effort(w, trail, TAP)[50])


def test_a_road_run_is_the_same_in_both():
    w, _ = trail_run()
    assert np.array_equal(E.tap_effort(w, np.zeros(len(w), bool), TAP), w)


def test_each_draw_takes_its_own_offset_and_intervals_widen_with_them():
    """Draw j of the Tap converts with its own offset; offsets that vary widen the spread of the best efforts."""
    w, trail = trail_run()
    t = np.arange(len(w), dtype=float)
    k = np.arange(40)
    fixed = np.c_[np.full(40, 6.0), np.full(40, 12.0), np.full(40, 12.0), np.zeros(40)]
    spread = fixed.copy()
    spread[:, 0] = 6.0 + 2.0 * np.sin(k)  # offsets from 4 to 8 bpm
    for j in (0, 7):
        u = E.tap_effort(w, trail, Tap(6.0, 12.0, 12.0, 0.0, draws=spread), j)
        moving = trail & (w >= STOPPED_M_PER_S)
        assert np.allclose(u[moving], w[moving] + spread[j, 0] / 24, atol=1e-12)

    def widths(draws):
        tap = Tap(6.0, 12.0, 12.0, 0.0, draws=draws)
        best = np.array([curve(t, E.tap_effort(w, trail, tap, j))[0] for j in range(40)])
        lo, hi = np.percentile(best[:, (D >= 60) & (D <= len(w))], [16, 84], axis=0)
        return hi - lo

    assert np.max(widths(fixed)) == 0
    assert np.all(widths(spread) > 0.02)
