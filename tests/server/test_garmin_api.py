"""The Garmin key API and the guard on sync jobs: a key is set, replaced, removed or copied from this machine's own
Garmin config, and never comes back. Home is a temp folder and every key is fake."""

import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mikes_app.jobs import worker
from mikes_app.jobs.kinds import garmin_sync
from mikes_app.jobs.runner import Runner
from mikes_app.server import routes_activities
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location(
    "garmin_job_tests", Path(__file__).resolve().parents[1] / "jobs" / "test_garmin_sync.py"
)
gj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gj)

KEY = "fake-key-AAAA1111"
KEY2 = "fake-key-BBBB2222"
LOCAL = "fake-local-key-CCCC3333"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv(A.LOCAL_KEY_ENV, raising=False)
    return h


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path / "data", "Me", pid="me")
    return tmp_path / "data"


@pytest.fixture
def client(root, home, monkeypatch):
    monkeypatch.setattr(Runner, "_spawn", lambda self, d: None)  # a submitted job is queued, never run
    with TestClient(create_app(root)) as c:
        yield c


def jobs(root):
    d = root / "profiles/me/jobs"
    return sorted(d.iterdir()) if d.is_dir() else []


def test_no_key_starts_nothing(client, root):
    g = client.get("/api/p/me/garmin").json()
    assert g == {"has_key": False, "local_key": None, "unavailable": None, "key_page": A.GARMIN_KEY_PAGE}
    r = client.post("/api/p/me/jobs", json={"kind": "garmin_sync", "params": {}})
    assert r.status_code == 409 and r.json()["error"] == A.NO_KEY
    assert jobs(root) == []


def test_no_client_library_starts_nothing(client, root, monkeypatch):
    monkeypatch.setattr(routes_activities, "client_installed", lambda: False)
    client.put("/api/p/me/garmin/key", json={"key": KEY})
    why = client.get("/api/p/me/garmin").json()["unavailable"]
    assert "the garmin extra" in why and "git+https://github.com/mikegrudic/mikes-app" in why
    assert client.post("/api/p/me/jobs", json={"kind": "garmin_sync"}).status_code == 409
    assert jobs(root) == []


def test_set_replace_remove(client, root):
    p = root / "profiles/me/secrets/garmin_api_key"
    r = client.put("/api/p/me/garmin/key", json={"key": f"  {KEY}\n"})
    assert r.json()["has_key"] is True and KEY not in r.text
    assert p.read_text() == KEY + "\n" and p.stat().st_mode & 0o077 == 0 and p.parent.stat().st_mode & 0o077 == 0
    A.garmin_token_cache(root, "me").write_text("{}")
    r = client.put("/api/p/me/garmin/key", json={"key": KEY2})
    assert p.read_text() == KEY2 + "\n" and KEY2 not in r.text
    assert not A.garmin_token_cache(root, "me").exists()  # a token from the old key is not reused
    r = client.put("/api/p/me/garmin/key", json={"key": "two words"})
    assert r.status_code == 400 and "two" not in r.text and p.read_text() == KEY2 + "\n"
    assert client.put("/api/p/me/garmin/key", json={"key": "  "}).status_code == 400
    r = client.delete("/api/p/me/garmin/key")
    assert r.json()["has_key"] is False and not p.exists()
    assert client.delete("/api/p/me/garmin/key").json()["has_key"] is False
    assert client.put("/api/p/nobody/garmin/key", json={"key": KEY}).status_code == 404


def test_with_a_key_the_job_starts_without_it(client, root):
    client.put("/api/p/me/garmin/key", json={"key": KEY})
    r = client.post("/api/p/me/jobs", json={"kind": "garmin_sync", "params": {}})
    assert r.status_code == 202 and r.json()["kind"] == "garmin_sync"
    (d,) = jobs(root)
    assert all(KEY not in f.read_text() for f in d.iterdir() if f.is_file())
    for path in ("/api/p/me/garmin", f"/api/p/me/jobs/{d.name}", "/api/p/me/jobs", f"/api/p/me/jobs/{d.name}/events"):
        assert KEY not in client.get(path).text


def test_adopt_key_from_file(client, root, home):
    f = home / ".config/garmin/connect-personal-api-key"
    assert client.get("/api/p/me/garmin").json()["local_key"] is None
    f.parent.mkdir(parents=True)
    f.write_text(LOCAL + "\n")
    r = client.get("/api/p/me/garmin")
    assert r.json()["local_key"] == {"source": "file", "where": str(f)} and LOCAL not in r.text
    assert client.post("/api/p/me/garmin/key/local", json={"source": "environment"}).status_code == 404
    r = client.post("/api/p/me/garmin/key/local", json={"source": "file"})
    assert r.json()["has_key"] is True and LOCAL not in r.text
    assert A.garmin_key(root, "me") == LOCAL and f.read_text() == LOCAL + "\n"
    assert client.post("/api/p/me/jobs", json={"kind": "garmin_sync"}).status_code == 202


def test_adopt_key_from_environment(client, root, home, monkeypatch):
    f = home / ".config/garmin/connect-personal-api-key"
    f.parent.mkdir(parents=True)
    f.write_text(KEY)
    monkeypatch.setenv(A.LOCAL_KEY_ENV, LOCAL)  # Garmin's library prefers the environment; so does the app
    r = client.get("/api/p/me/garmin")
    assert r.json()["local_key"] == {"source": "environment", "where": f"the {A.LOCAL_KEY_ENV} environment variable"}
    assert LOCAL not in r.text
    r = client.post("/api/p/me/garmin/key/local", json={"source": "environment"})
    assert r.json()["has_key"] is True and LOCAL not in r.text
    assert A.garmin_key(root, "me") == LOCAL
    assert client.post("/api/p/me/garmin/key/local", json={"source": "elsewhere"}).status_code == 422


def test_local_key_only_for_a_local_server(client, root, home, monkeypatch):
    monkeypatch.setenv(A.LOCAL_KEY_ENV, LOCAL)
    client.app.state.local_mode = False
    assert client.get("/api/meta").json()["local_mode"] is False
    assert client.get("/api/p/me/garmin").json()["local_key"] is None
    r = client.post("/api/p/me/garmin/key/local", json={"source": "environment"})
    assert r.status_code == 403 and not A.has_garmin_key(root, "me")


@pytest.mark.parametrize(
    "since, error",
    [("someday", "since must be"), ("2026-02-30", "since must be"), (str(date.today() + timedelta(days=1)), "future")],
)
def test_bad_start_date_starts_nothing(client, root, since, error):
    client.put("/api/p/me/garmin/key", json={"key": KEY})
    r = client.post("/api/p/me/jobs", json={"kind": "garmin_sync", "params": {"since": since}})
    assert r.status_code == 400 and error in r.json()["error"] and jobs(root) == []
    r = client.post("/api/p/me/jobs", json={"kind": "garmin_sync", "params": {"since": "all", "days_back": 9}})
    assert r.status_code == 400 and jobs(root) == []


@pytest.fixture
def garmin(monkeypatch, home):
    """The fake Personal API with Garmin's stub activities plus 150 runs, one a day back from today."""
    fake = gj.FakeGarmin(gj.activities(), KEY)
    fake.dates = {a[0]: str(gj.fx.T0.date()) for a in fake.acts}
    gj.add_runs(fake, 150)
    monkeypatch.setenv("GARMIN_PERSONAL_API_BASE_URL", fake.url)
    monkeypatch.setattr(garmin_sync, "time", type("T", (), {"sleep": staticmethod(lambda s: None)}))
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.mark.parametrize(
    "params, runs",
    [({}, 152), ({"since": str(date.today() - timedelta(days=120))}, 121 + 2), ({"since": "all"}, 152)],
)
def test_each_choice_through_the_api(client, root, garmin, params, runs):
    """The default (empty library: a year of runs), since a date, and everything; submitted, then run. Garmin's
    stub runs and ride are dated 2026-09-01, inside every choice; 150 more runs go back a day each from today."""
    client.put("/api/p/me/garmin/key", json={"key": KEY})
    r = client.post("/api/p/me/jobs", json={"kind": "garmin_sync", "params": {**params, "sleep": 0}})
    assert r.status_code == 202
    (d,) = jobs(root)
    assert json.loads((d / "request.json").read_text())["params"] == {**params, "sleep": 0}
    assert worker.main(str(d)) == 0
    res = client.get(f"/api/p/me/jobs/{d.name}/result").json()
    assert res["downloaded"] == {"run": runs, "ride": 1}
    events = client.get(f"/api/p/me/jobs/{d.name}/events").text
    assert KEY not in events and all(KEY not in f.read_text() for f in d.iterdir() if f.is_file())
    assert len(client.get("/api/p/me/activities").json()["activities"]) == runs + res["downloaded"]["ride"]
