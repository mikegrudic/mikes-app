"""The share image's data: the heart-rate axis rule, pace smoothing and its axis, and the endpoint on synthetic runs."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.models import RunGapModel
from hrmodel.sessions import make_session

from mikes_app.server.app import create_app
from mikes_app.server.routes_share import hr_range, pace_range, round_ticks, smoothed_pace
from mikes_app.store import places as P
from mikes_app.store.profiles import create_profile, update_profile

_spec = importlib.util.spec_from_file_location("fits_fixtures", Path(__file__).with_name("test_fits_api.py"))
ft = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ft)
fx = ft.fx

T = np.arange(0, 50 * 60, 1.0)


def wave(t, amp=4.0):
    return amp * np.sin(t / 200)


def test_hr_range_cuts_a_slow_start_ramp():
    """Heart rate climbs from 70 over several minutes: the axis starts above the ramp, and still holds the run."""
    hr = 145 - 75 * np.exp(-T / 150) + wave(T)
    lo, hi = hr_range(T, hr, hr + 1.0)
    steady = hr[T > 600]
    assert lo > hr[T == 180][0] > 115  # the first three minutes run off the bottom
    assert lo <= steady.min() and hi >= steady.max() + 1.0  # every steady minute is on it, the model's too
    assert hi - lo < 25


def test_hr_range_keeps_a_hard_start():
    """A race start: 168 bpm within a minute for the first 8 min, then 140 ± 4. Neither part is cut."""
    hr = np.where(T < 480, 168 - 68 * np.exp(-T / 15), 140 + wave(T))
    lo, hi = hr_range(T, hr)
    assert hi >= 168
    assert lo <= (140 + wave(T))[T >= 480].min()


def test_hr_range_of_a_steady_run_is_not_a_magnifying_glass():
    hr = 150 + 0.5 * np.sin(T / 30)
    lo, hi = hr_range(T, hr)
    assert hi - lo >= 20 and lo < 150 < hi


def test_round_ticks():
    assert [v for v, _ in round_ticks([125.3, 146.9])] == [130, 135, 140, 145]
    assert round_ticks([928, 1972], 3) == [[1000, "1,000"], [1500, "1,500"]]
    assert len(round_ticks([954.7, 1040.0], 3)) > 1  # one tick alone says nothing of the scale


def test_smoothed_pace_leaves_stops_out_and_breaks_at_pauses():
    """3 m/s, a 60 s stop with the watch recording, 3 m/s, then a paused watch (a reset) and 2.5 m/s."""
    t = np.arange(0, 1200, 1.0)
    v = np.where((t >= 300) & (t < 360), 0.0, np.where(t < 800, 3.0, 2.5))
    d = np.r_[0, np.cumsum(v[1:])]
    reset = np.zeros(len(t), bool)
    reset[[0, 800]] = True
    x, pace, gap = smoothed_pace(t, d, np.full(len(t), 0.5), v >= 0.2, reset)
    run1 = (x > 500) & (x < 2000)  # either side of the stop, whose window would hold it
    assert np.allclose(pace[run1], 1 / 3.0, rtol=1e-6)  # no slow dip at the stop
    assert np.allclose(gap[run1], 2 / 3.0, rtol=1e-6)  # factor 0.5: grade-adjusted distance is half
    assert np.isnan(pace[np.flatnonzero(x <= d[799])[-1]])  # the break before the pause
    assert np.allclose(pace[x > d[800] + 200][:-1], 1 / 2.5, rtol=1e-6)


def test_strides_show_in_the_pace_lines_and_on_the_axis():
    """9:00/mi with three 20 s strides at 5:00/mi: the lines reach the strides' pace and the axis keeps them."""
    t = np.arange(0, 1200, 1.0)
    mile = 1609.344
    v = np.full(len(t), mile / 540)
    for a in (300, 600, 900):
        v[(t >= a) & (t < a + 20)] = mile / 300
    d = np.r_[0, np.cumsum(v[1:])]
    reset = np.zeros(len(t), bool)
    reset[0] = True
    _, pace, gap = smoothed_pace(t, d, np.ones(len(t)), np.ones(len(t), bool), reset)
    fastest = np.nanmin(gap) * mile / 60  # min/mi
    assert fastest < 5.05
    assert np.nanmin(pace) * mile / 60 < 5.05
    lo, _ = pace_range([pace * mile / 60, gap * mile / 60], "mi")["range"]
    assert lo <= 5.1  # the strides are on the plot


def test_pace_range_fits_the_bulk():
    run = np.full(900, 9.0) + 0.3 * np.sin(np.arange(900) / 20)
    walk = np.r_[run, np.full(60, 18.0)]  # a 6 % walking break
    axis = pace_range([walk, walk * 0.97], "mi")
    lo, hi = axis["range"]
    assert lo < 8.7 and 9.3 < hi < 18 and axis["invert"] and not axis["join"]  # the walk is off it
    hilly = np.r_[np.full(400, 8.5), np.full(300, 12.8), np.full(200, 7.2)]  # a third of it climbing
    lo, hi = pace_range([hilly, np.full(900, 9.0)], "mi")["range"]
    assert lo <= 7.2 and hi >= 12.8
    assert len(pace_range([np.full(500, 8.3)], "mi")["ticks"]) >= 3


# --- the endpoint ---------------------------------------------------------------------------------------------


def ramp_run(start):
    """A 4 min walk from 68 bpm, then 30 min at about 3 m/s over gentle hills, with a GPS start."""
    rng = np.random.default_rng(5)
    t = np.arange(0, 34 * 60, 1.0)
    v = np.where(t < 240, 1.5, 3.0 + 0.2 * np.sin(t / 120))
    g = 2.5 * np.sin(2 * np.pi * t / 900)
    alt = 300 + np.r_[0, np.cumsum(g[1:] / 100 * v[1:])]
    hr = np.full(len(t), np.nan)
    hr[0] = 68.0
    hr = RunGapModel().predict(fx.RUN_THETA, np.full(len(t), 100.0), make_session(t, hr, {"v": v, "g": g}))
    hr = hr + rng.normal(0, 1.0, len(t))
    north = 41.42 + np.r_[0, np.cumsum(v[1:])] / 111_320
    return fx.activity_fit(t, hr, start=start, speed=v, altitude=alt, position=(north, np.full(len(t), -73.955)))


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    """Synthetic runs and the ramp run (in a cross-validated fit), one more run out of it, and a ride."""
    root = tmp_path_factory.mktemp("share")
    create_profile(root, "Me", pid="me")
    runs = fx.seed_runs(root, "me", 4)
    out = fx.A.add_files(root, "me", [("700_ACTIVITY.fit", ramp_run(fx.T0 + timedelta(days=20))),
                                      ("701_ACTIVITY.fit", fx.synth_run(9, fx.T0 + timedelta(days=21))),
                                      ("702_ACTIVITY.fit", fx.synth_ride(0, fx.T0 + timedelta(days=22)))])  # fmt: skip
    assert not out["skipped"]
    P.save(root, "me", P.cell(41.42, -73.955), {"label": "Cold Spring, NY"})
    fid = ft.run_fit(root, ids=[*runs, "700"], n_boot=0)
    with TestClient(create_app(root)) as c:
        yield {"root": root, "c": c, "fid": fid}


def get(lib, aid, status=200):
    r = lib["c"].get(f"/api/p/me/fits/{lib['fid']}/sessions/{aid}/share")
    assert r.status_code == status, r.text
    return r.json()


def test_share_matches_the_sessions_view(lib):
    j = get(lib, "700")
    base = f"/api/p/me/fits/{lib['fid']}/sessions/700"
    rows = {r["label"]: r["value"] for r in lib["c"].get(base + "/stats").json()["rows"]}
    nums = {r["label"]: r["value"] for r in lib["c"].get(base).json()["numbers"]}
    shown = {s["label"]: f"{s['value']} {s['unit']}".strip() for s in j["stats"]}
    for k in ("Distance", "Moving time", "Avg pace", "Avg GAP", "HR avg / max"):
        assert shown[k] == rows[k]
    assert rows["Gain / loss"].startswith(shown["Gain"].split()[0] + " / ")
    assert shown["Avg pace"].endswith("/mi") and j["stats"][3]["unit"] == "/mi"
    # the held-out line and its error, as This session gives it
    assert j["hr"]["model_label"] == "Predicted (held-out)" and j["hr"]["held_out"]
    assert nums["Held-out RMS error"] in j["model_lines"][0] and "after the first 2 min" in j["model_lines"][0]
    assert j["model_lines"][1].startswith("Fit: ")
    assert j["title"].endswith(" · Cold Spring, NY")
    assert j["filename"] == "2026-09-21 Cold Spring, NY.png"


def test_share_series_and_axes(lib):
    j = get(lib, "700")
    x = np.array(j["hr"]["x"], float)
    assert x[0] == 0 and j["x"]["range"] == [0, pytest.approx(x[-1])] and j["x"]["label"] == "Distance, mi"
    assert float(j["stats"][0]["value"]) == pytest.approx(x[-1], abs=0.01)  # nothing flagged: the whole run
    hr = np.array(j["hr"]["measured"], float)
    lo, hi = j["hr"]["axis"]["range"]
    assert lo > hr[x < 0.1].min() + 20  # the walk's low heart rate is below the axis
    assert all(lo <= v <= hi for v, _ in j["hr"]["axis"]["ticks"])
    pace = np.array(j["pace"]["pace"], float)
    a, b = j["pace"]["axis"]["range"]
    assert a < np.nanmedian(pace) < b and j["pace"]["axis"]["invert"]
    walk = np.nanmax(pace)
    assert walk == pytest.approx(1609.344 / 1.5 / 60, rel=0.02) and walk > b  # the warm-up walk runs off it
    assert j["elevation"]["title"] == "Elevation, ft" and len(j["elevation"]["y"]) == len(x)


def test_share_out_of_sample_and_metric(lib):
    j = get(lib, "701")
    assert j["hr"]["model_label"] == "Predicted (out-of-sample)" and "(out-of-sample)" in j["model_lines"][0]
    assert j["filename"] == "2026-09-22 run.png" and " · " not in j["title"]
    update_profile(lib["root"], "me", units="metric")
    try:
        j = get(lib, "701")
    finally:
        update_profile(lib["root"], "me", units="imperial")
    assert j["x"]["label"] == "Distance, km" and j["pace"]["title"] == "Pace and GAP, /km"
    assert j["elevation"]["title"] == "Elevation, m"


def test_share_is_for_runs_under_a_run_fit(lib):
    assert "runs only" in get(lib, "702", 400)["error"]
