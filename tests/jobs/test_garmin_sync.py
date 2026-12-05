"""The garmin_sync job against a stub Personal API client: no network, no real key."""

import importlib.util
import io
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import garmin_sync
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)
_spec = importlib.util.spec_from_file_location("fit_job_tests", TESTS / "jobs" / "test_fit_jobs.py")
fj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fj)

KEY = "stub-key-do-not-echo"


def zipped(data):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("x_ACTIVITY.fit", data)
    return buf.getvalue()


class StubClient:
    """Garmin's search pages (100 per page) and zipped downloads, for a fixed set of activities."""

    def __init__(self, activities):
        self.activities = activities  # [(id, type, typeKey, fit bytes)]
        self.searches, self.downloads = [], []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def search_activities(self, start, limit, activity_type, **dates):
        self.searches.append((start, activity_type, dates))
        hits = [a for a in self.activities if a[1] == activity_type]
        return [{"activityId": int(a[0]), "activityType": {"typeKey": a[2]}} for a in hits[start : start + limit]]

    def download_activity(self, aid):
        self.downloads.append(aid)
        return zipped(next(a[3] for a in self.activities if a[0] == aid))


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    return tmp_path


@pytest.fixture
def stub(monkeypatch):
    acts = [
        ("101", "running", "running", fx.synth_run(1, fx.T0)),
        ("102", "running", "trail_running", fx.synth_run(2, fx.T0 + timedelta(days=1), sub_sport="trail")),
        ("201", "cycling", "virtual_ride", fx.synth_ride(1, fx.T0)),
        ("202", "cycling", "road_biking", fx.synth_ride(2, fx.T0)),
    ]
    client = StubClient(acts)
    keys = []

    def make_client(key):
        keys.append(key)
        return client

    monkeypatch.setattr(garmin_sync, "make_client", make_client)
    client.keys = keys
    return client


def test_downloads_new_and_skips_present(root, stub):
    A.set_garmin_key(root, "me", KEY)
    A.add_raw(root, "me", "101", fx.synth_run(1, fx.T0))
    ctx = fj.FakeCtx(root, {"sleep": 0, "days_back": 0})
    res = garmin_sync.run(ctx)
    assert stub.keys == [KEY]
    assert res["downloaded"] == {"run": 1, "ride": 1} and res["present"] == 1
    assert stub.downloads == ["102", "201"]  # 101 present; 202 is not a virtual ride
    assert [e["id"] for e in ctx.of("downloaded")] == ["102", "201"]
    assert A.present_ids(root, "me") == {"101", "102", "201"}
    assert {r["id"]: r["sport"] for r in A.list_activities(root, "me")} == {"101": "run", "102": "run", "201": "ride"}
    assert KEY not in repr(ctx.events) + repr(res)
    assert garmin_sync.run(fj.FakeCtx(root, {"sleep": 0, "days_back": 0}))["downloaded"] == {"run": 0, "ride": 0}


def test_default_search_starts_before_the_newest_activity(root, stub):
    A.set_garmin_key(root, "me", KEY)
    garmin_sync.run(fj.FakeCtx(root, {"sleep": 0, "sports": ["ride"]}))
    assert stub.searches[0][2] == {}  # empty library: every ride
    garmin_sync.run(fj.FakeCtx(root, {"sleep": 0, "sports": ["ride"]}))
    since = stub.searches[-1][2]["start_date"]
    assert since == (fx.T0 - timedelta(days=garmin_sync.OVERLAP_DAYS)).date()


def test_key_sources(root, stub):
    with pytest.raises(ValueError, match="no Garmin key"):
        garmin_sync.run(fj.FakeCtx(root, {"sleep": 0}))
    A.set_garmin_default(root, "me", True)
    garmin_sync.run(fj.FakeCtx(root, {"sleep": 0, "days_back": 0}))
    assert stub.keys == [None]  # the library's own key discovery


def test_arrivals_are_forecast(root, stub):
    ids = fx.seed_runs(root, "me", 4)
    A.set_garmin_key(root, "me", KEY)
    fid = fit_kind.run(fj.FakeCtx(root, {**fj.FAST, "n_boot": 0, "cv": False, "window": {"kind": "single"}}))["fit_id"]
    assert F.get_current(root, "me", "run") == fid and ids
    res = garmin_sync.run(fj.FakeCtx(root, {"sleep": 0, "sports": ["run"], "days_back": 0}))
    assert [f["id"] for f in res["forecasts"]] == ["101"]  # 102 is a trail run; the fit is road only
    assert res["refit"]["run"]["start_from"] == fid


def test_one_sync_at_a_time(root, stub):
    import fcntl

    A.set_garmin_key(root, "me", KEY)
    p = A.activities_dir(root, "me") / ".garmin-sync.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        with pytest.raises(RuntimeError, match="another Garmin sync"):
            garmin_sync.run(fj.FakeCtx(root, {"sleep": 0}))
