"""From and Through on fits, and the grade-curve chart's limits."""

import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server.app import create_app
from mikes_app.store import fits as F
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("activity_fixtures", Path(__file__).with_name("test_activities_api.py"))
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)


class Ctx:
    def __init__(self, root, params):
        self.data_root, self.pid, self.params = root, "me", params
        self.job_dir = root / "jobs-scratch"
        self.windows = []

    def emit(self, event):
        if event.get("type") == "window":
            self.windows.append(event["date"])
        json.dumps(event, default=lambda x: x.tolist())

    def should_stop(self):
        return False

    def log(self, msg):
        pass


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    fx.seed_runs(tmp_path, "me", 8, every_days=2)  # 2026-09-01, -03, ..., -15
    return tmp_path


def test_single_fit_from_excludes_earlier_sessions(root):
    p = {"slow": False, "n_boot": 0, "cv": False, "compare": False,
         "window": {"kind": "single", "from": "2026-09-06", "until": "2026-09-13"}}  # fmt: skip
    fid = fit_kind.run(Ctx(root, p))["fit_id"]
    fit = F.load_fit(root, "me", fid)
    days = sorted(d.date().isoformat() for d in fit.dates)
    assert days == ["2026-09-07", "2026-09-09", "2026-09-11", "2026-09-13"]
    meta = F.read_meta(root, "me", fid)
    assert meta["window"]["from"] == "2026-09-06" and meta["window"]["until"] == "2026-09-13"
    with TestClient(create_app(root)) as c:
        (row,) = c.get("/api/p/me/fits").json()["fits"]
        assert row["window_str"] == "every session through 2026-09-13, sessions from 2026-09-06"
    # a boxcar reaching further back is still cut at From
    p["window"] = {"kind": "boxcar", "days": 30, "from": "2026-09-10", "until": "2026-09-15"}
    fit = F.load_fit(root, "me", fit_kind.run(Ctx(root, p))["fit_id"])
    assert sorted(d.date().isoformat() for d in fit.dates) == ["2026-09-11", "2026-09-13", "2026-09-15"]


def test_from_after_through_is_refused(root):
    with pytest.raises(ValueError, match="after the Through"):
        F.normalize({"window": {"kind": "single", "from": "2026-09-10", "until": "2026-09-01"}})


def test_rolling_fit_from_and_through_give_exactly_those_end_dates(root):
    p = {"slow": False, "window": {"kind": "boxcar", "days": 6, "from": "2026-09-05", "until": "2026-09-15"},
         "grid": {"step_days": 3}}  # fmt: skip
    ctx = Ctx(root, p)
    fid = rolling_fit.run(ctx)["fit_id"]
    want = [(date(2026, 9, 15) - timedelta(days=3 * k)).isoformat() for k in range(4)]  # 15, 12, 9, 6
    assert ctx.windows == want
    meta = F.read_meta(root, "me", fid)
    assert meta["window"]["from"] == "2026-09-06" and meta["window"]["until"] == "2026-09-15"


def test_grade_curve_limits_are_the_data_range(root):
    p = {"slow": False, "n_boot": 0, "cv": False, "compare": False, "window": {"kind": "single"}}
    fid = fit_kind.run(Ctx(root, p))["fit_id"]
    with TestClient(create_app(root)) as c:
        cv = c.get(f"/api/p/me/fits/{fid}/curve").json()
    g = cv["grade"]
    assert cv["x_range"] == [g[0], g[-1]]
    cg = np.array(cv["comparators"]["grade"])
    inside = (cg >= g[0]) & (cg <= g[-1])
    vals = [cv["f"]] + [cv[k] for k in ("lo95", "hi95", "lo68", "hi68") if cv[k] is not None]
    vals += [np.array(cv["comparators"][k])[inside] for k in ("strava", "garmin", "minetti")]
    v = np.concatenate([np.asarray(x, float) for x in vals])
    lo, hi = v.min(), v.max()
    hair = 0.005 * (hi - lo)
    assert cv["y_range"] == pytest.approx([lo - hair, hi + hair], rel=1e-12)
    assert cv["lo95"] is not None  # the jackknife band is part of the y range
