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
from datetime import UTC, date, datetime, timedelta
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
    ids = fx.seed_runs(root, "me", 4, start=fx.T0 - timedelta(days=20))  # the fit's sessions end before 101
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
    answer before answering normally; kind is "token", "search" or "download". ``dates[id]`` (YYYY-MM-DD) is what
    a dated search filters on. ``page_cap`` caps the page size below what was asked; ``repeat_past_end`` answers a
    page past the end with the last page again; ``runaway`` never stops finding activities."""

    def __init__(self, acts, key):
        self.acts, self.key, self.token = acts, key, jwt(time.time() + 86400)
        self.fail, self.log, self.dates = {}, [], {}
        self.page_cap, self.repeat_past_end, self.runaway = None, False, False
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
                    if "startDate" in q:
                        hits = [a for a in hits if q["startDate"] <= fake.dates[a[0]] <= q["endDate"]]
                    start, limit = int(q["start"]), min(int(q["limit"]), fake.page_cap or 10**9)
                    rows = [{"activityId": int(a[0]), "activityType": {"typeKey": a[2]}} for a in hits]
                    if fake.runaway:
                        rows = [
                            {"activityId": 10**7 + start + i, "activityType": {"typeKey": "running"}}
                            for i in range(limit)
                        ]
                        return self.send(200, json.dumps(rows).encode())
                    page = rows[start : start + limit]
                    if not page and fake.repeat_past_end:
                        page = rows[-limit:]
                    return self.send(200, json.dumps(page).encode())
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
    fake.dates = {a[0]: str(fx.T0.date() + timedelta(days=1 if a[0] == "102" else 0)) for a in fake.acts}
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
    assert (
        res["summary"]
        == "Downloaded 2 runs and 1 virtual ride, dated 2026-09-01 to 2026-09-02; 0 already in the library."
    )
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


def run_in_worker(root, monkeypatch, capsys, params=None):
    """Submit a sync as the server does, run its worker in this process, and return the job's files and output."""
    monkeypatch.setattr(Runner, "_spawn", lambda self, d: None)
    runner = Runner(root)
    jid = runner.submit("me", "garmin_sync", params or {"sleep": 0, "days_back": 0})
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


# --- how far back: the default, since a date, everything ----------------------------------------------------

TODAY = date.today()


def backfill(root, stop_after=None, **params):
    """A sync with the given ``since``; ``stop_after`` downloads, Stop is pressed."""
    ctx = fj.FakeCtx(root, {"sleep": 0, **params})
    if stop_after is not None:
        ctx.should_stop = lambda: len(ctx.of("downloaded")) >= stop_after
    return ctx, garmin_sync.run(ctx)


def add_runs(api, n, first=3000, every_days=1):
    """n more runs on Garmin, the k-th dated k * every_days days before today (one small FIT file for all)."""
    data = fx.synth_run(0, fx.T0, minutes=2)
    for k in range(n):
        aid = str(first + k)
        api.acts.append((aid, "running", "running", data))
        api.dates[aid] = str(TODAY - timedelta(days=k * every_days))
    return [str(first + k) for k in range(n)]


def searches(api, activity_type="running"):
    return [r[2] for r in api.log if r[1] == SEARCH_PATH and r[2]["activityType"] == activity_type]


def test_check_params():
    assert garmin_sync.check_params({})["since"] == "latest"
    assert garmin_sync.check_params({"since": "all"})["since"] == "all"
    assert garmin_sync.check_params({"since": "2019-03-02"})["since"] == date(2019, 3, 2)
    assert garmin_sync.check_params({"days_back": 30})["since"] == "latest"  # the older parameter still works
    bad = {
        "yesterday": "since must be", "2026-13-01": "since must be", 5: "since must be", None: "since must be",
        str(TODAY + timedelta(days=1)): "in the future",
    }  # fmt: skip
    for since, msg in bad.items():
        with pytest.raises(ValueError, match=msg):
            garmin_sync.check_params({"since": since})
    with pytest.raises(ValueError, match="not both"):
        garmin_sync.check_params({"since": "all", "days_back": 3})
    for days_back in (-1, "7", 1.5, True):
        with pytest.raises(ValueError, match="days_back"):
            garmin_sync.check_params({"days_back": days_back})
    with pytest.raises(ValueError, match="sports"):
        garmin_sync.check_params({"sports": ["swim"]})


def test_windows_cover_the_range_newest_first():
    w = garmin_sync.windows(date(2023, 1, 1), date(2026, 12, 5))
    assert w[0][1] == date(2026, 12, 5) and w[-1][0] == date(2023, 1, 1)
    assert all(b - a <= timedelta(days=garmin_sync.WINDOW_DAYS) for a, b in w)
    assert all(w[i + 1][1] == w[i][0] - timedelta(days=1) for i in range(len(w) - 1))  # no gap, no overlap
    assert garmin_sync.windows(TODAY - timedelta(days=365), TODAY) == [(TODAY - timedelta(days=365), TODAY)]


def test_default_is_unchanged(root, api):
    A.set_garmin_key(root, "me", FAKE_KEY)
    backfill(root)  # empty library: a year of runs, every ride
    run_q = searches(api)[0]
    assert {q["startDate"] for q in searches(api)} == {run_q["startDate"]}
    assert run_q["startDate"] == str(TODAY - timedelta(days=365)) and run_q["endDate"] == str(TODAY)
    assert all("startDate" not in q for q in searches(api, "cycling"))
    api.log.clear()
    backfill(root)  # then from a week before the newest of each sport
    newest_run = fx.T0.date() + timedelta(days=1)
    assert searches(api)[0]["startDate"] == str(newest_run - timedelta(days=garmin_sync.OVERLAP_DAYS))


def test_since_a_date(root, api):
    A.set_garmin_key(root, "me", FAKE_KEY)
    ids = add_runs(api, 110, every_days=10)  # back to about three years ago
    since = TODAY - timedelta(days=730)
    ctx, res = backfill(root, since=str(since), sports=["run"])
    spans = list(
        dict.fromkeys((date.fromisoformat(q["startDate"]), date.fromisoformat(q["endDate"])) for q in searches(api))
    )
    assert spans == garmin_sync.windows(since, TODAY) and len(spans) == 2
    want = {a for a in ids if api.dates[a] >= str(since)} | {"101", "102"}
    assert len(want) == 76 and A.present_ids(root, "me") == want
    assert res["found"] == {"run": 76} and res["downloaded"] == {"run": 76}
    assert any("found so far" in (e.get("message") or "") for e in ctx.of("progress"))


@pytest.mark.parametrize("quirk", [None, "page_cap", "repeat_past_end"])
def test_everything_pages_through_a_long_history(root, api, quirk):
    A.set_garmin_key(root, "me", FAKE_KEY)
    add_runs(api, 250)
    if quirk == "page_cap":
        api.page_cap = 40  # fewer per page than asked for: a short page is not the end
    elif quirk == "repeat_past_end":
        api.repeat_past_end = True
    ctx, res = backfill(root, since="all", sports=["run"])
    assert res["found"] == {"run": 252} and res["downloaded"] == {"run": 252} and len(A.present_ids(root, "me")) == 252
    qs = searches(api)
    assert all("startDate" not in q for q in qs)
    step = 40 if quirk == "page_cap" else 100
    assert [int(q["start"]) for q in qs] == [*range(0, 252, step), 252]
    msgs = [e["message"] for e in ctx.of("progress")]
    assert "Runs: 252 found, 252 new; downloading 252 of 252" in msgs


def test_a_search_that_never_ends_is_an_error(root, api, monkeypatch):
    A.set_garmin_key(root, "me", FAKE_KEY)
    monkeypatch.setattr(garmin_sync, "MAX_PAGES", 5)
    api.runaway = True
    with pytest.raises(JobError, match="went on past 500 activities"):
        backfill(root, since="all", sports=["run"])
    assert len(searches(api)) == 5


def test_stopped_backfill_resumes(root, api):
    A.set_garmin_key(root, "me", FAKE_KEY)
    add_runs(api, 120)
    _, res = backfill(root, stop_after=30, since="all", sports=["run"])
    assert res["summary"].startswith("Stopped. Downloaded 30 runs") and len(A.present_ids(root, "me")) == 30
    _, res = backfill(root, since="all", sports=["run"])
    assert res["found"] == {"run": 122} and res["downloaded"] == {"run": 92} and res["present"] == 30
    assert len(A.present_ids(root, "me")) == 122
    assert api.count("GET", SEARCH_PATH) > 0 and sum(1 for r in api.log if r[1].startswith(DOWNLOAD_PATH)) == 122


def test_failed_backfill_keeps_what_arrived_and_resumes(root, api):
    A.set_garmin_key(root, "me", FAKE_KEY)
    ids = add_runs(api, 40)
    api.fail[("download", ids[20])] = [503]
    with pytest.raises(JobError, match="server error"):
        backfill(root, since="all", sports=["run"])
    assert len(A.present_ids(root, "me")) == 22  # 101, 102 and the first 20
    _, res = backfill(root, since="all", sports=["run"])
    assert res["downloaded"] == {"run": 20} and len(A.present_ids(root, "me")) == 42


def test_backfill_forecasts_only_sessions_after_the_fit(root, api):
    fx.seed_runs(root, "me", 4)  # T0 .. T0 + 6 d
    fid = fit_kind.run(fj.FakeCtx(root, {**fj.FAST, "n_boot": 0, "cv": False, "window": {"kind": "single"}}))["fit_id"]
    A.set_garmin_key(root, "me", FAKE_KEY)
    api.acts = []
    for k, days in enumerate((-30, -20, -10, 20)):
        aid, when = str(4000 + k), fx.T0 + timedelta(days=days)
        api.acts.append((aid, "running", "running", fx.synth_run(10 + k, when)))
        api.dates[aid] = str(when.date())
    newer = api.acts.pop()
    _, res = backfill(root, since="all", sports=["run"])  # only sessions older than the fit's
    assert res["downloaded"] == {"run": 3} and res["forecasts"] == [] and res["refit"] is None
    assert res["summary"] == (
        f"Downloaded 3 runs, dated {(fx.T0 - timedelta(days=30)).date()} to {(fx.T0 - timedelta(days=10)).date()}; "
        + "4 already in the library."
    )
    assert not F.forecasts_path(root, "me").exists()
    api.acts.append(newer)
    _, res = backfill(root, since="all", sports=["run"])
    assert [f["id"] for f in res["forecasts"]] == ["4003"] and res["refit"]["run"]["start_from"] == fid


def test_worker_backfill_never_writes_the_key(root, api, monkeypatch, capsys):
    A.set_garmin_key(root, "me", FAKE_KEY)
    add_runs(api, 150)
    files, out = run_in_worker(root, monkeypatch, capsys, {"sleep": 0, "since": "all"})
    assert json.loads(files["job.json"])["status"] == "done"
    events = [json.loads(line) for line in files["events.jsonl"].splitlines()]
    assert sum(e["type"] == "downloaded" for e in events) == 153
    assert all(FAKE_KEY not in text for text in files.values()) and FAKE_KEY not in out.out + out.err


# --- the note suggesting a fit or refit --------------------------------------------------------------------

FIRST_NOTE = "Fit the heart-rate model in Data and Modeling to get your own grade adjustment and fitness metrics."


def recent_acts(n_runs, n_rides=0, days_ago=0, first=6000):
    """Runs and virtual rides started ``days_ago`` + k days before now, one per day."""
    now = datetime.now(UTC).replace(microsecond=0)
    runs = [(str(first + k), "running", "running", fx.synth_run(k, now - timedelta(days=days_ago + k), minutes=2))
            for k in range(n_runs)]  # fmt: skip
    rides = [(str(first + 500 + k), "cycling", "virtual_ride", fx.synth_ride(k, now - timedelta(days=days_ago + k)))
             for k in range(n_rides)]  # fmt: skip
    return runs + rides


def with_old_library(root):
    """A library that already has one activity, imported from a FIT file long ago."""
    A.add_files(root, "me", [("99_ACTIVITY.fit", fx.synth_run(0, fx.T0 - timedelta(days=400)))])


def sync_stub(root, monkeypatch, acts, **params):
    client = StubClient(acts)
    monkeypatch.setattr(garmin_sync, "make_client", lambda key, cache: client)
    A.set_garmin_key(root, "me", KEY)
    return garmin_sync.run(fj.FakeCtx(root, {"sleep": 0, "days_back": 0, **params}))


def test_first_sync_suggests_a_fit(root, monkeypatch):
    res = sync_stub(root, monkeypatch, activities())  # dated 2026-09-01, more than 90 days back
    assert res["library_was_empty"] is True and res["recent"] == {"run": 0, "ride": 0}
    assert res["fit_note"] == "Your activities are in. " + FIRST_NOTE


def test_first_sync_of_one_sport_names_it(root, monkeypatch):
    res = sync_stub(root, monkeypatch, activities(), sports=["run"])
    assert res["fit_note"] == "Your runs are in. " + FIRST_NOTE


def test_first_sync_that_brings_nothing_has_no_note(root, monkeypatch):
    res = sync_stub(root, monkeypatch, [])
    assert res["library_was_empty"] is True and res["n_new"] == 0 and res["fit_note"] is None


def test_imported_files_count_as_a_library(root, monkeypatch):
    with_old_library(root)
    res = sync_stub(root, monkeypatch, activities())
    assert res["library_was_empty"] is False and res["fit_note"] is None


def test_eleven_recent_suggest_a_refit(root, monkeypatch):
    with_old_library(root)
    res = sync_stub(root, monkeypatch, recent_acts(11, days_ago=1))
    assert res["recent"] == {"run": 11, "ride": 0} and garmin_sync.MANY_RECENT == 10
    assert res["fit_note"] == (
        "11 new runs in the last 90 days: refit your model in Data and Modeling to bring your grade adjustment and "
        + "metrics up to date."
    )


def test_recent_of_both_sports_are_activities(root, monkeypatch):
    with_old_library(root)
    res = sync_stub(root, monkeypatch, recent_acts(6, 6))
    assert res["recent"] == {"run": 6, "ride": 6} and res["fit_note"].startswith("12 new activities in the last 90")


def test_ten_recent_are_not_many(root, monkeypatch):
    with_old_library(root)
    res = sync_stub(root, monkeypatch, recent_acts(10) + recent_acts(5, days_ago=95, first=7000))
    assert res["recent"] == {"run": 10, "ride": 0} and res["n_new"] == 15 and res["fit_note"] is None


def test_many_old_have_no_note(root, monkeypatch):
    with_old_library(root)
    res = sync_stub(root, monkeypatch, recent_acts(30, 3, days_ago=91), since="all", days_back=None)
    assert res["n_new"] == 33 and res["recent"] == {"run": 0, "ride": 0} and res["fit_note"] is None


def test_stopped_sync_keeps_the_note(root, monkeypatch):
    with_old_library(root)
    client = StubClient(recent_acts(20))
    monkeypatch.setattr(garmin_sync, "make_client", lambda key, cache: client)
    A.set_garmin_key(root, "me", KEY)
    ctx = fj.FakeCtx(root, {"sleep": 0, "days_back": 0})
    ctx.should_stop = lambda: len(ctx.of("downloaded")) >= 12
    res = garmin_sync.run(ctx)
    assert res["summary"].startswith("Stopped.") and res["recent"]["run"] == 12
    assert res["fit_note"].startswith("12 new runs")
