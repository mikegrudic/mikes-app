"""Timestamps on a track count as a recording only if the implied pace is humanly possible."""

from dataclasses import replace
from pathlib import Path

import numpy as np

from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import read_gpx
from mikes_app.core.pacing import plan

DATA = Path(__file__).parent.parent / "data"


def test_export_time_stamps_are_not_taken_for_a_recording():
    track, _ = read_gpx(DATA / "gpx_timed_outback.gpx")
    curve = GradeCurve.load("strava")
    recorded = plan(track, curve)
    assert recorded.timed and recorded.overlay is not None
    assert recorded.default_time_s == float(np.nanmax(track.time) - np.nanmin(track.time))

    # A route builder stamps every point within the minute it wrote the file.
    stamped = replace(track, time=track.time[0] + np.linspace(0.0, 61.0, len(track.time)).round())
    untimed = replace(track, time=np.full(len(track.time), np.nan))
    p, q = plan(stamped, curve), plan(untimed, curve)
    assert not p.timed and p.overlay is None
    assert p.default_time_s == q.default_time_s > 600.0
    assert p.time_s == q.time_s
