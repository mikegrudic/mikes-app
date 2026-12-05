"""Where a pace line breaks: never in a plan, and in a recording only where the runner is stopped (a pause, or a
speed within the noise of standing still); and pace axes that one extreme value does not stretch."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core.gpx import Track, write_gpx
from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tp = _load("plan_fixtures", TESTS / "server" / "test_plan_api.py")
ft = _load("fits_fixtures", TESTS / "server" / "test_fits_api.py")
fx = ft.fx
client = tp.client  # the fixture
arr = tp.arr


def per_mile(v):
    return fmt.M_PER_MI / v / 60.0


def strip(j, key):
    return next(s for s in j["strips"] if s["key"] == key)


def test_the_plan_draws_its_slowest_pitches(client):
    """Escarpment's 59 % pitches are planned at up to about 90 min/mi: drawn, inside the axis, no gaps."""
    rid = tp.add(client)
    j = tp.plan_of(client, rid, target={"field": "time", "text": "6:00:00"})
    for key in ("pace", "gap"):
        s = strip(j, key)
        y = arr(s["series"][0]["y"])
        lo, hi = s["y"]["range"]
        assert np.isfinite(y).all(), key
        assert lo <= y.min() and y.max() <= hi, (key, y.max(), hi)
    assert arr(strip(j, "pace")["series"][0]["y"]).max() > 80


def test_one_extreme_point_does_not_stretch_the_axis(client):
    """A flat 5 km route with one 40 m elevation spike: its few extreme paces are sent, but the axis fits the
    rest and the line joins over them rather than running off the plot."""
    n = 1001
    s = np.linspace(0.0, 5000.0, n)
    ele = np.full(n, 300.0)
    ele[500] += 40.0
    track = Track(lat=42.0 + s / 111_195.0, lon=np.full(n, -74.0), ele=ele, time=np.full(n, np.nan), name="Spike")
    rid = client.post("/api/p/me/routes", files={"file": ("spike.gpx", write_gpx(track))}).json()["id"]
    pace = strip(tp.plan_of(client, rid, target={"field": "time", "text": "0:40:00"}), "pace")
    y = arr(pace["series"][0]["y"])
    lo, hi = pace["y"]["range"]
    assert np.isfinite(y).all() and pace["y"]["join"]
    flat = np.median(y)
    assert y.max() > 3 * flat  # the spike is in the data
    assert hi < 2 * flat and lo > flat / 2  # but the axis is the flat route's
    assert np.mean((y < lo) | (y > hi)) < 0.01  # off the axis: a few points at the spike


def test_a_pause_breaks_the_recorded_line_and_only_there(client):
    rid = tp.add(client, tp.TIMED)
    j = tp.plan_of(client, rid, overlay=True, target={"field": "time", "text": "1:00:00"})
    ov = tp.core(tp.TIMED, target=("time", 3600.0)).overlay
    k = int(np.flatnonzero(np.diff(ov.time_s) > 30)[0])  # the recording's 90 s pause
    a, b = ov.distance_m[k] / tp.MI, ov.distance_m[k + 1] / tp.MI
    for key in ("pace", "gap"):
        s = strip(j, key)
        xs, actual = np.array(s["x"]), arr(s["series"][1]["y"])
        inside = (xs > a) & (xs < b)
        assert inside.any() and np.isnan(actual[inside]).all(), key
        own = np.isin(xs, ov.grid_distance_m / tp.MI)  # the recording's own points, not ones joined to the plan's
        near = (xs > a - 0.3) & (xs < b + 0.3) & ~inside & own
        assert near.sum() > 10 and np.isfinite(actual[near]).all(), key  # running either side is drawn


# A flat recording, 1 s records: running, a slow bushwhack at 70 min/mi, standing still with the speed jitter of
# open-sky GPS (Doppler noise of 0.05 m/s per axis), running, a 90 s pause with the watch stopped, running.
RUN, BUSH, STAND, RUN2, PAUSE, RUN3 = 300, 300, 120, 120, 90, 180
BUSH_V = fmt.M_PER_MI / 70.0 / 60.0


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    root = tmp_path_factory.mktemp("stops")
    create_profile(root, "Me", pid="me")
    ids = fx.seed_runs(root, "me", 4)
    fid = ft.run_fit(root, ids=ids, n_boot=0, cv=False)
    rng = np.random.default_rng(1)
    jitter = np.hypot(*rng.normal(0.0, 0.05, (2, STAND)))
    v = np.r_[np.full(RUN, 3.0), np.full(BUSH, BUSH_V), jitter, np.full(RUN2 + RUN3, 3.0)]
    t = np.arange(len(v), dtype=float)
    t[RUN + BUSH + STAND + RUN2 :] += PAUSE
    step = np.r_[0.0, np.diff(t)]
    dist = np.cumsum(np.where(step <= 30, v * step, 0.0))  # the watch adds nothing across the pause
    raw = fx.activity_fit(t, np.full(len(t), 130.0), start=fx.T0 + timedelta(days=30), speed=v,
                          altitude=np.full(len(t), 300.0), distance=dist)  # fmt: skip
    aid = fx.A.add_files(root, "me", [("9200_ACTIVITY.fit", raw)])["added"][0]["id"]
    with TestClient(create_app(root)) as c:
        return c.get(f"/api/p/me/fits/{fid}/sessions/{aid}").json()


def test_a_slow_bushwhack_is_drawn(recorded):
    t = np.array(recorded["t_min"]) * 60
    p = arr(recorded["inputs"][0]["values"])
    bush = (t >= RUN + 5) & (t < RUN + BUSH - 5)
    np.testing.assert_allclose(p[bush], 70.0, rtol=0.01)  # distance in whole cm: 0.6 % at this speed
    assert recorded["inputs_axis"]["range"][1] >= p[bush].max()  # on the axis


def test_standing_still_breaks_the_line(recorded):
    t = np.array(recorded["t_min"]) * 60
    p = arr(recorded["inputs"][0]["values"])
    stand = (t >= RUN + BUSH + 3) & (t < RUN + BUSH + STAND - 3)
    assert np.isnan(p[stand]).all()


def test_a_session_pause_breaks_the_line(recorded):
    t = np.array(recorded["t_min"]) * 60
    p, g = (arr(i["values"]) for i in recorded["inputs"][:2])
    j = int(np.flatnonzero(np.diff(t) > 30)[0]) + 1  # the first record after the pause
    assert np.isnan(p[j]) and np.isnan(g[j])
    assert np.isfinite(p[j - 3 : j]).all() and np.isfinite(p[j + 3 : j + 10]).all()  # running either side
