"""Running speed shown as pace: the Sessions view's series, the steady-state response, and the pace axis."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.server.pace import STOPPED_M_PER_S, moving_pace, pace_axis, pace_from_speed
from mikes_app.store.profiles import create_profile, update_profile

_spec = importlib.util.spec_from_file_location("fits_fixtures", Path(__file__).with_name("test_fits_api.py"))
ft = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ft)
fx = ft.fx

# A flat run at known speeds (m/s): running, stopped, running, creeping (89 min/mi), running, walking, fast.
SPEEDS = [3.0, 0.0, 3.0, 0.3, 3.0, 1.0, 4.0]
SECONDS = [300, 60, 240, 60, 240, 120, 180]


def per_mile(v):
    return fmt.M_PER_MI / v / 60.0


@pytest.fixture(scope="module")
def known(tmp_path_factory):
    root = tmp_path_factory.mktemp("pace")
    create_profile(root, "Me", pid="me")
    ids = fx.seed_runs(root, "me", 4)
    fid = ft.run_fit(root, ids=ids, n_boot=0, cv=False)
    t = np.arange(0.0, sum(SECONDS))
    raw = fx.activity_fit(t, np.full(len(t), 130.0), start=fx.T0 + timedelta(days=30),
                          speed=np.repeat(SPEEDS, SECONDS), altitude=np.full(len(t), 300.0))  # fmt: skip
    aid = fx.A.add_files(root, "me", [("9000_ACTIVITY.fit", raw)])["added"][0]["id"]
    return root, fid, aid


def values(series):
    return np.array([np.nan if v is None else v for v in series], float)


def test_session_series_are_pace_and_gap(known):
    root, fid, aid = known
    with TestClient(create_app(root)) as c:
        s = c.get(f"/api/p/me/fits/{fid}/sessions/{aid}").json()
        update_profile(root, "me", units="metric")
        km = c.get(f"/api/p/me/fits/{fid}/sessions/{aid}").json()
        update_profile(root, "me", units="imperial")
    pace, gap, grade = s["inputs"]
    assert (pace["key"], pace["label"], gap["key"], gap["label"]) == ("pace", "Pace, /mi", "gap", "GAP, /mi")
    assert pace["format"] == gap["format"] == fmt.hint("pace", "/mi") and grade["key"] == "grade"
    t = np.array(s["t_min"]) * 60
    p, g = values(pace["values"]), values(gap["values"])
    ends = np.cumsum(SECONDS)
    for v, a, b in zip(SPEEDS, ends - SECONDS, ends, strict=True):
        mid = (t >= a + 10) & (t < b - 10)  # clear of the speed's few-second smoothing at each change
        if v < STOPPED_M_PER_S:  # stopped: a gap in the line
            assert np.isnan(p[mid]).all() and np.isnan(g[mid]).all(), v
        else:
            np.testing.assert_allclose(p[mid], per_mile(v), rtol=1e-6)
            np.testing.assert_array_equal(g[mid], p[mid])  # flat: GAP is pace
    assert np.isnan(p).sum() >= 50

    ax = s["inputs_axis"]
    assert ax["log"] and ax["invert"] and len(ax["ticks"]) >= 3
    lo, hi = ax["range"]
    assert lo <= np.nanmin(p) and np.nanmax(p) <= hi  # the minute of creeping is on the axis
    assert [lab for _, lab in ax["ticks"]][:2] == ["6:00", "7:00"]  # round paces about the fastest, 6:42 /mi

    kp = values(km["inputs"][0]["values"])
    assert km["inputs"][0]["label"] == "Pace, /km" and km["inputs"][0]["format"]["unit"] == "/km"
    np.testing.assert_array_equal(np.isnan(kp), np.isnan(p))  # stopped is a speed, the same in either unit
    np.testing.assert_allclose(kp[np.isfinite(p)], p[np.isfinite(p)] * 1000 / fmt.M_PER_MI)


def test_ride_sessions_have_no_pace_axis(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    files = [(f"{60 + i}_ACTIVITY.fit", fx.synth_ride(i, fx.T0 + timedelta(days=i))) for i in range(4)]
    fx.A.add_files(tmp_path, "me", files)
    fid = ft.run_fit(tmp_path, sport="ride", ids=["60", "61", "62"], cv=False, n_boot=0)
    with TestClient(create_app(tmp_path)) as c:
        s = c.get(f"/api/p/me/fits/{fid}/sessions/63").json()
    assert s["inputs_axis"] is None and [i["format"]["kind"] for i in s["inputs"]] == ["num", "num"]


def test_response_is_heart_rate_against_pace(known):
    root, fid, _ = known
    with TestClient(create_app(root)) as c:
        r = c.get(f"/api/p/me/fits/{fid}").json()["response"]
    x, mid = np.array(r["x"]), np.array(r["mid"])
    # the same speeds as before, as paces, slowest last so that x ascends
    np.testing.assert_allclose(x, per_mile(np.linspace(5.0, 1.5, 71)))
    assert r["x_label"] == "Flat-ground pace (GAP), min/mi" and r["x_format"] == fmt.hint("pace", "/mi")
    assert np.all(np.diff(mid) < 0)  # heart rate falls as pace slows
    ax = r["x_axis"]
    assert ax["log"] and ax["invert"] and ax["range"][0] < x[0] and x[-1] < ax["range"][1]
    assert [lab for _, lab in ax["ticks"]] == ["6:00", "7:00", "8:00", "9:00", "10:00", "12:00", "15:00"]


def test_pace_from_speed_leaves_out_only_stops():
    p = pace_from_speed([0.0, -1.0, np.nan, 0.19, 0.21, 0.38, 3.0], "mi")
    assert np.isnan(p[:4]).all()  # under 0.2 m/s (134 min/mi) is standing still
    np.testing.assert_allclose(p[4:], per_mile(np.array([0.21, 0.38, 3.0])))  # 128, 71 and 9 min/mi
    planned = pace_from_speed([0.0, 0.05, 3.0], "km", recorded=False)  # a plan: only a rest breaks
    np.testing.assert_allclose(planned, [np.nan, 1000 / 0.05 / 60, 1000 / 3.0 / 60])
    np.testing.assert_allclose(moving_pace([9.0, 70.0, 130.0, 140.0, np.inf], "mi"), [9.0, 70.0, 130.0, np.nan, np.nan])
    np.testing.assert_allclose(moving_pace([80.0, 90.0], "km"), [80.0, np.nan])  # 83:20 /km is 0.2 m/s


def test_short_plot_axis_has_round_ticks():
    # a narrow range: finer round steps, the range snapped to the outer two
    ax = pace_axis([[8.2, 8.8]], "mi", least=3)
    assert ax["ticks"] == [[8.0, "8:00"], [8.5, "8:30"], [9.0, "9:00"]] and ax["range"] == [8.0, 9.0]
    # one pace throughout still gets three
    ax = pace_axis([[5.0, 5.0]], "km", least=3)
    assert [lab for _, lab in ax["ticks"]] == ["5:00", "5:05", "5:10"]
    # a wide one: the planner's round paces about the data, however slow
    ax = pace_axis([[7.5, 40.0, np.nan, 90.0]], "mi", least=3)
    assert ax["range"] == [7, 90] and [t for t, _ in ax["ticks"]] == [7, 8, 9, 10, 12, 15, 20, 30, 45, 60, 90]
    # without least: the data padded by 3 %, as the planner draws it
    ax = pace_axis([[8.0, 12.0]], "mi")
    assert ax["range"] == pytest.approx([8.0 * 0.97, 12.0 * 1.03]) and [t for t, _ in ax["ticks"]] == [8, 9, 10, 12]
    assert pace_axis([[np.nan, 0.0]], "mi") == {"log": True, "invert": True}


def test_the_axis_fits_the_bulk_and_any_long_stretch():
    rng = np.random.default_rng(0)
    run = rng.uniform(8.0, 10.0, 3000)
    # a few near-stationary samples (slowing into stops) are off the axis, joined over by the line
    ax = pace_axis([np.r_[run, [40.0, 80.0, 120.0, 130.0]]], "mi", least=3)
    assert ax["join"] and ax["range"] == [8, 10]
    # a long slow stretch (here 5 % of the samples, at 70 min/mi) is on it
    ax = pace_axis([np.r_[run, np.full(150, 70.0)]], "mi", least=3)
    assert ax["range"] == [8, 90]
