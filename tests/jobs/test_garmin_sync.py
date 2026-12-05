"""The garmin_sync job against a stub Personal API client, and through Garmin's real client library against a
fake Personal API on a local port: no request leaves this machine, no real key is used."""

import base64
import importlib.util
import io
import json
import socket
import threading
import time
import zipfile
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from mikes_app.jobs import JobError, worker
from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import garmin_sync
from mikes_app.jobs.runner import Runner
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


def activities():
    return [
        ("101", "running", "running", fx.synth_run(1, fx.T0)),
        ("102", "running", "trail_running", fx.synth_run(2, fx.T0 + timedelta(days=1), sub_sport="trail")),
        ("201", "cycling", "virtual_ride", fx.synth_ride(1, fx.T0)),
        ("202", "cycling", "road_biking", fx.synth_ride(2, fx.T0)),
    ]


@pytest.fixture
def stub(monkeypatch):
    client = StubClient(activities())
    keys = []

    def make_client(key, token_cache):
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


def test_no_key_fails_before_contacting_garmin(root, stub):
    with pytest.raises(JobError, match="no Garmin key"):
        garmin_sync.run(fj.FakeCtx(root, {"sleep": 0}))
    assert stub.keys == [] and stub.searches == []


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
        with pytest.raises(JobError, match="Another Garmin sync"):
            garmin_sync.run(fj.FakeCtx(root, {"sleep": 0}))


# --- through the real client library, against a fake Personal API --------------------------------------------

TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
SEARCH_PATH = "/activitylist-service/activities/search/activities"
DOWNLOAD_PATH = "/download-service/files/activity/"


def jwt(exp):
    def part(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part({'exp': exp})}.sig"


class FakeGarmin:
    """The Personal API endpoints the sync uses, as Garmin documents them: the key exchanged for a JWT, the activity
    search (parent types only) and the original-file download as a zip. ``fail[(kind, id)]`` lists statuses to
    answer before answering normally; kind is "token", "search" or "download"."""

    def __init__(self, acts, key):
        self.acts, self.key, self.token = acts, key, jwt(time.time() + 86400)
        self.fail, self.log = {}, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, status, body=b"", ctype="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def failing(self, kind, ident=None):
                statuses = fake.fail.get((kind, ident)) or fake.fail.get((kind, None))
                if statuses:
                    self.send(statuses.pop(0), b"nope", "text/plain")
                    return True
                return False

            def do_POST(self):
                fake.log.append(("POST", self.path, self.headers.get("Authorization") == f"ApiKey {fake.key}"))
                if self.path != TOKEN_PATH or self.failing("token"):
                    return None if self.path == TOKEN_PATH else self.send(404)
                if self.headers.get("Authorization") != f"ApiKey {fake.key}":
                    return self.send(401, b"invalid key", "text/plain")
                self.send(200, fake.token.encode(), "text/plain")

            def do_GET(self):
                url = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                fake.log.append(("GET", url.path, q))
                if self.headers.get("Authorization") != f"Bearer {fake.token}":
                    return self.send(401, b"bad token", "text/plain")
                if url.path == SEARCH_PATH:
                    if self.failing("search"):
                        return None
                    if q.get("activityType") not in ("running", "cycling"):
                        return self.send(400, b"not a parent type", "text/plain")
                    hits = [a for a in fake.acts if a[1] == q["activityType"]]
                    start, limit = int(q["start"]), int(q["limit"])
                    rows = [{"activityId": int(a[0]), "activityType": {"typeKey": a[2]}} for a in hits]
                    return self.send(200, json.dumps(rows[start : start + limit]).encode())
                if url.path.startswith(DOWNLOAD_PATH):
                    aid = url.path[len(DOWNLOAD_PATH) :]
                    if self.failing("download", aid):
                        return None
                    data = next((a[3] for a in fake.acts if a[0] == aid), None)
                    return self.send(404) if data is None else self.send(200, zipped(data), "application/zip")
                self.send(404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def count(self, method, path):
        return sum(1 for r in self.log if r[0] == method and r[1] == path)


FAKE_KEY = "fake-key-0123456789abcdef"


@pytest.fixture
def api(monkeypatch, tmp_path):
    """A fake Personal API with the stub activities, the profile holding its key, and home in a temp folder."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GARMIN_PERSONAL_API_KEY", raising=False)
    fake = FakeGarmin(activities(), FAKE_KEY)
    monkeypatch.setenv("GARMIN_PERSONAL_API_BASE_URL", fake.url)
    waits = []
    monkeypatch.setattr(garmin_sync, "time", SimpleNamespace(sleep=waits.append))
    fake.waits = waits
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def sync(root, **params):
    ctx = fj.FakeCtx(root, {"sleep": 0, "days_back": 0, **params})
    return ctx, garmin_sync.run(ctx)


def test_sync_through_the_client_library(root, api, tmp_path):
    A.set_garmin_key(root, "me", FAKE_KEY)
    ctx, res = sync(root)
    assert res["downloaded"] == {"run": 2, "ride": 1} and res["found"] == {"run": 2, "ride": 1}
    assert res["summary"] == "Downloaded 2 runs and 1 virtual ride; 0 already in the library."
    assert A.present_ids(root, "me") == {"101", "102", "201"}
    token_posts = [r for r in api.log if r[0] == "POST"]
    assert token_posts == [("POST", TOKEN_PATH, True)]  # the key went in the ApiKey header
    searches = [r[2] for r in api.log if r[1] == SEARCH_PATH]
    assert {q["activityType"] for q in searches} == {"running", "cycling"} and {q["limit"] for q in searches} == {"100"}
    assert [(e["sport"], e["found"], e["new"]) for e in ctx.of("found")] == [("run", 2, 2), ("ride", 1, 1)]
    messages = [e["message"] for e in ctx.of("progress")]
    assert "Runs: 2 found, 2 new; downloading 2 of 2" in messages and messages[-1] == res["summary"]
    cache = A.garmin_token_cache(root, "me")
    assert cache.is_file() and cache.stat().st_mode & 0o077 == 0
    assert not (tmp_path / "home").exists()  # nothing written to the user's own Garmin config
    assert FAKE_KEY not in repr(ctx.events) + repr(res)
    ctx, res = sync(root)
    assert api.count("POST", TOKEN_PATH) == 1  # the cached token is used again
    assert res["summary"] == "No new activities on Garmin Connect; 3 already in the library."


def test_search_window(root, api):
    A.set_garmin_key(root, "me", FAKE_KEY)
    sync(root, days_back=30)
    q = next(r[2] for r in api.log if r[1] == SEARCH_PATH)
    assert q["startDate"] == str(garmin_sync.date.today() - timedelta(days=30))
    assert q["endDate"] == str(garmin_sync.date.today())


def test_rejected_key_says_what_to_do(root, api):
    A.set_garmin_key(root, "me", "fake-key-that-garmin-rejects")
    with pytest.raises(JobError, match="Garmin rejected this profile's key") as e:
        sync(root)
    assert A.GARMIN_KEY_PAGE in str(e.value) and "fake-key" not in str(e.value)
    assert e.value.__cause__ is None and e.value.__context__ is None  # no HTTP details in the traceback either


def test_stale_cached_token_is_dropped(root, api):
    A.set_garmin_key(root, "me", FAKE_KEY)
    sync(root, sports=["ride"])
    api.token = jwt(time.time() + 86400) + "x"  # Garmin no longer honours the cached token
    with pytest.raises(JobError, match="rejected"):
        sync(root, sports=["run"])
    assert not A.garmin_token_cache(root, "me").exists()
    assert sync(root, sports=["run"])[1]["downloaded"] == {"run": 2}


def test_rate_limit_waits_then_retries(root, api):
    A.set_garmin_key(root, "me", FAKE_KEY)
    api.fail[("download", "102")] = [429]
    ctx, res = sync(root, sports=["run"])
    assert res["downloaded"] == {"run": 2}
    assert api.waits.count(1) == garmin_sync.RATE_LIMIT_WAITS[0]  # one-second steps, so Stop is seen
    assert any("fewer requests" in (e.get("message") or "") for e in ctx.of("progress"))


def test_rate_limit_gives_up_and_keeps_what_arrived(root, api):
    A.set_garmin_key(root, "me", FAKE_KEY)
    api.fail[("download", "102")] = [429] * 3
    with pytest.raises(JobError, match="Garmin is limiting requests.*Wait a while and sync again"):
        sync(root, sports=["run"])
    assert A.present_ids(root, "me") == {"101"}
    assert api.waits.count(1) == sum(garmin_sync.RATE_LIMIT_WAITS)


def test_server_error(root, api):
    A.set_garmin_key(root, "me", FAKE_KEY)
    api.fail[("search", None)] = [503]
    with pytest.raises(JobError, match=r"server error \(HTTP 503\)\. Sync again later"):
        sync(root)


def test_activity_without_a_file_is_skipped(root, api):
    A.set_garmin_key(root, "me", FAKE_KEY)
    api.fail[("download", "101")] = [404]
    _, res = sync(root, sports=["run"])
    assert res["downloaded"] == {"run": 1} and res["skipped"] == 1
    assert res["summary"].endswith("Skipped 1 without a FIT file.")


def test_no_network(root, api, monkeypatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed again: nothing listens there
    monkeypatch.setenv("GARMIN_PERSONAL_API_BASE_URL", f"http://127.0.0.1:{port}")
    A.set_garmin_key(root, "me", FAKE_KEY)
    with pytest.raises(JobError, match="Could not reach Garmin Connect. Check the internet connection"):
        sync(root)


def run_in_worker(root, monkeypatch, capsys):
    """Submit a sync as the server does, run its worker in this process, and return the job's files and output."""
    monkeypatch.setattr(Runner, "_spawn", lambda self, d: None)
    runner = Runner(root)
    jid = runner.submit("me", "garmin_sync", {"sleep": 0, "days_back": 0})
    d = root / "profiles/me/jobs" / jid
    worker.main(str(d))
    files = {p.name: p.read_text() for p in d.iterdir() if p.is_file()}
    return files, capsys.readouterr()


def test_worker_never_writes_the_key(root, api, monkeypatch, capsys):
    A.set_garmin_key(root, "me", FAKE_KEY)
    files, out = run_in_worker(root, monkeypatch, capsys)
    assert json.loads(files["job.json"])["status"] == "done"
    assert {"request.json", "job.json", "events.jsonl", "result.json"} <= set(files)
    assert "found" in {json.loads(line)["type"] for line in files["events.jsonl"].splitlines()}
    assert all(FAKE_KEY not in text for text in files.values())
    assert FAKE_KEY not in out.out + out.err


def test_worker_reports_a_rejected_key_plainly(root, api, monkeypatch, capsys):
    A.set_garmin_key(root, "me", "fake-key-that-garmin-rejects")
    files, out = run_in_worker(root, monkeypatch, capsys)
    job = json.loads(files["job.json"])
    assert job["status"] == "failed" and job["error"].startswith("Garmin rejected this profile's key (HTTP 401)")
    assert all("fake-key" not in text for text in files.values())
    assert "fake-key" not in out.out + out.err
