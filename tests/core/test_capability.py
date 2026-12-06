"""Capability estimate on synthetic runners whose true curve is in the shape family: recovery from one near
all-out effort, monotone with its band around it, regimes, anchor, spikes and race times."""

import numpy as np
import pytest

from mikes_app.core import capability as C
from mikes_app.core import efforts as E

TRUE = (0.073, np.log(11.0), 0.08)  # the prior's central shape


def true_v(t):
    """4 m/s for an hour."""
    return 4.0 * np.exp(C.family(np.log(np.asarray(t, float)), *TRUE))


def session(segs, seed=0, spike=None):
    """(best, start, tail) of a run of segments [(seconds, speed)] with 2 % pacing noise; ``spike`` (at, seconds,
    extra m/s) adds a GPS jump."""
    rng = np.random.default_rng(seed)
    v = np.concatenate([np.full(int(s), sp) for s, sp in segs])
    v = v * np.exp(np.convolve(rng.normal(0, 0.02, len(v) + 19), np.ones(20) / np.sqrt(20), "valid"))
    if spike:
        at, n, extra = spike
        v[at : at + n] += extra
    t = np.arange(len(v), dtype=float)
    g = E.to_grid(t, E.piece_starts(t, np.zeros(len(t), bool), np.ones(len(t), bool)))
    best, i = E.mean_max(v[g.rec], g.room)
    return best, np.where(i >= 0, g.t[np.maximum(i, 0)], np.nan), np.array([len(v), v.mean(), 0.0])


JOG = 0.7 * true_v(3600)
TRIAL = [(600, JOG), (1200, true_v(1200)), (600, JOG)]  # 20 min all-out after a 10 min warm-up
REP = [(900, JOG), (180, 0.96 * true_v(180)), (900, JOG)]  # 3 min nearly all-out: the flattest shapes touch it


def season(spike=None):
    """Easy runs, a 20 min time trial (session 3), a long run and a hard 3 min rep; ``spike`` goes into the first
    easy run."""
    runs = [[(2700, 0.72 * true_v(2700))]] * 3 + [TRIAL] + [[(6000, 0.72 * true_v(6000))]] + [REP]
    out = [session(r, seed=i, spike=spike if i == 0 else None) for i, r in enumerate(runs)]
    return tuple(np.array(a) for a in zip(*out, strict=True))


@pytest.fixture(scope="module")
def cap():
    return C.estimate(*season())


def at(cap, t, what="v"):
    return float(np.exp(np.interp(np.log(t), np.log(cap.d), np.log(getattr(cap, what)))))


def test_one_near_all_out_effort_sets_the_curve_at_untested_durations(cap):
    for t in (120, 300, 3600, 5400):  # inside the runs' range, never run hard
        assert cap.regime[np.searchsorted(cap.d, t)] == "untested"
        assert at(cap, t) == pytest.approx(float(true_v(t)), rel=0.03)
    assert at(cap, 4 * 3600) == pytest.approx(float(true_v(4 * 3600)), rel=0.05)  # past the longest run


def test_monotone_with_the_band_around_it(cap):
    assert cap.d[0] == C.T_MIN and cap.d[-1] >= C.T_MAX
    assert np.all(np.diff(cap.v) <= 0)
    for lo, hi in ((cap.lo95, cap.lo68), (cap.lo68, cap.v), (cap.v, cap.hi68), (cap.hi68, cap.hi95)):
        assert np.all(lo <= hi * (1 + 1e-12))
    assert np.all(cap.hi95 > cap.lo95)


def test_regimes(cap):
    beyond = cap.regime == "beyond"
    assert cap.longest == 6000 and np.array_equal(beyond, cap.d > 6000)
    assert cap.regime[np.searchsorted(cap.d, 1200)] == "tested"  # the time trial
    ok = ~beyond
    tested = cap.record[ok] >= C.TESTED * cap.v[ok]
    assert np.array_equal(cap.regime[ok] == "tested", tested) and tested.any() and not tested.all()
    assert np.all(np.isnan(cap.record[beyond]))


def test_the_anchor_is_the_time_trial(cap):
    who, start, held = cap.anchor
    assert who == 3
    assert 1000 <= held <= 1250 and 600 - 60 <= start and start + held <= 1800 + 60


def test_a_spike_below_the_record_changes_nothing_and_one_above_it_is_the_anchor(cap):
    """A GPS jump (5 m/s more for 6 s) in an easy run stays under the time trial's record, so the estimate, which
    rests on the record alone, does not move. A jump that does set the record is named as the anchor."""
    low = C.estimate(*season(spike=(600, 6, 5.0)))
    assert np.array_equal(low.v, cap.v) and low.anchor == cap.anchor
    high = C.estimate(*season(spike=(600, 30, 9.0)))
    assert high.anchor[0] == 0 and high.anchor[2] < 300 and at(high, 3600) > at(cap, 3600)


def test_race_time_is_where_the_curve_covers_the_distance(cap):
    for dist in (1609.344, 5000.0, 10000.0, 42195.0):
        t, lo, hi = cap.race(dist)
        assert at(cap, t) * t == pytest.approx(dist, rel=2e-3)
        assert lo <= t <= hi
        assert at(cap, lo, "hi68") * lo == pytest.approx(dist, rel=2e-3)
    assert np.isnan(cap.race(200.0)[0]) and np.isnan(cap.race(300e3)[0])  # under 1 min, over 12 h


def test_deterministic_and_none_without_a_minute(cap):
    again = C.estimate(*season())
    assert np.array_equal(again.v, cap.v) and np.array_equal(again.lo95, cap.lo95)
    best, start, tail = session([(50, 4.0)])
    assert C.estimate(best[None], start[None], tail[None]) is None
