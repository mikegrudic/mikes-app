from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from hrmodel.fit import weighted_median

from mikes_app.core import offset as O

OFFSET = 6.0


def clustered(seed=0):
    """Road runs every 3 days over 300 days while the baseline falls 15 bpm (fitness); trail runs only in the last
    60 days, OFFSET above the road level of their day."""
    rng = np.random.default_rng(seed)
    d0 = datetime(2026, 1, 1, 7, tzinfo=UTC)
    tr = np.arange(0.0, 300.0, 3.0)
    tt = np.sort(rng.uniform(240.0, 300.0, 25))

    def level(t):
        return 110.0 - 15.0 * t / 300.0

    t = np.r_[tr, tt]
    h = np.r_[level(tr), level(tt) + OFFSET] + rng.normal(0, 2.0, len(t))
    trail = np.r_[np.zeros(len(tr), bool), np.ones(len(tt), bool)]
    return [d0 + timedelta(days=float(x)) for x in t], h, trail


def test_recovers_the_offset_when_trail_runs_cluster_in_time():
    dates, h, trail = clustered()
    by_date = weighted_median(h[trail], np.ones(trail.sum())) - weighted_median(h[~trail], np.ones((~trail).sum()))
    assert abs(by_date - OFFSET) > 4  # the typical baselines' difference takes in the fitness change
    o = O.trail_offset(dates, h, trail)
    assert o.matched and o.value == pytest.approx(OFFSET, abs=1.0)
    lo, hi = o.interval(95)
    assert lo < OFFSET < hi and hi - lo < 4
    assert len(o.draws) == O.N_BOOT and o.note.startswith(
        "The trail offset: each trail run's baseline minus the road runs' trend"
    )


def test_weights_and_order_do_not_matter_beyond_their_meaning():
    dates, h, trail = clustered(1)
    o = O.trail_offset(dates, h, trail)
    k = np.random.default_rng(2).permutation(len(h))
    assert O.trail_offset([dates[i] for i in k], h[k], trail[k]).value == pytest.approx(o.value)
    w = np.ones(len(h))
    w[np.flatnonzero(trail)[:3]] = 0.0  # out of the window
    keep = w > 0
    assert O.trail_offset(dates, h, trail, w).value == pytest.approx(
        O.trail_offset([d for d, k in zip(dates, keep) if k], h[keep], trail[keep]).value
    )
    w[np.flatnonzero(trail)[3]] = 100.0
    assert O.trail_offset(dates, h, trail, w).value != pytest.approx(o.value)


def test_too_few_road_runs_fall_back_to_the_typical_difference():
    dates, h, trail = clustered()
    keep = np.r_[np.flatnonzero(~trail)[:2], np.flatnonzero(trail)]
    o = O.trail_offset([dates[i] for i in keep], h[keep], trail[keep])
    assert not o.matched and "as 2 road runs are too few for a trend" in o.note
    assert o.value == pytest.approx(np.median(h[keep][trail[keep]]) - np.median(h[keep][~trail[keep]]))
    assert O.trail_offset(dates[:5], h[:5], trail[:5]) is None  # road only
