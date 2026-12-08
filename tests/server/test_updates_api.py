"""Help > About on the server: how the app is installed, the check against a fake GitHub, the update job with a
fake uv, and the restart's refusal while jobs run. Nothing here reaches the network or the real installation."""

import importlib.util
import json
import socket
import threading
import time
from importlib.metadata import PathDistribution
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mikes_app import restart, updates
from mikes_app.server import routes_update
from mikes_app.server.app import create_app
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("updates_fakes", Path(__file__).with_name("updates_fakes.py"))
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)


@pytest.fixture
def github(monkeypatch, tmp_path):
    """A fake GitHub API; git ls-remote points at a folder that does not exist, so the fallback fails."""
    gh = fx.FakeGitHub()
    monkeypatch.setenv("MIKES_APP_UPDATES_URL", gh.url)
    monkeypatch.setenv("MIKES_APP_UPDATES_GIT", str(tmp_path / "no-such-repo"))
    yield gh
    gh.close()


@pytest.fixture
def tool(tmp_path, monkeypatch):
    """The app as a uv tool at commit OLD."""
    d = fx.dist_info(tmp_path / "tool", "uv_tool")
    monkeypatch.setenv("MIKES_APP_DIST_INFO", str(d))
    return d


def make_client(root):
    create_profile(root, "Me", pid="me")
    create_profile(root, "Other", pid="other")
    return TestClient(create_app(root))


@pytest.fixture
def client(tmp_path, tool):
    with make_client(tmp_path / "data") as c:
        c.root = tmp_path / "data"
        yield c


def wait_for(cond, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if v := cond():
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


# ---- how it is installed -------------------------------------------------------------------------------------


def test_install_kind_from_the_dist_info(tmp_path):
    info = updates.install_info(PathDistribution(fx.dist_info(tmp_path / "tool", "uv_tool")))
    assert info == {"version": "0.1.0", "kind": "uv_tool", "commit": fx.OLD, "date": None,
                    "source": "https://github.com/mikegrudic/mikes-app"}  # fmt: skip

    head = fx.git_repo(tmp_path / "checkout")
    info = updates.install_info(
        PathDistribution(fx.dist_info(tmp_path / "dev", "editable", source=tmp_path / "checkout"))
    )
    assert info["kind"] == "editable" and info["source"] == str(tmp_path / "checkout")
    assert info["commit"] == head and info["date"].startswith("2026-11-30T09:00:00")

    info = updates.install_info(PathDistribution(fx.dist_info(tmp_path / "pip", "pip_git")))
    assert (info["kind"], info["commit"]) == ("other", fx.OLD)  # from git, but not by uv: no update from the app
    info = updates.install_info(PathDistribution(fx.dist_info(tmp_path / "wheel", "plain")))
    assert (info["kind"], info["commit"], info["source"]) == ("other", None, None)


def test_about_says_what_runs_and_what_an_update_installed_since(client, tool):
    a = client.get("/api/about").json()
    assert (a["kind"], a["commit"], a["version"]) == ("uv_tool", fx.OLD, "0.1.0")
    assert a["can_update"] and not a["can_restart"] and a["pending"] is None and a["howto"] is None
    fx.set_commit(tool, fx.NEW)
    a = client.get("/api/about").json()
    assert a["commit"] == fx.OLD and a["pending"] == {"version": "0.1.0", "commit": fx.NEW}
    meta = client.get("/api/meta").json()
    assert len(meta["instance"]) == 32


def test_about_for_a_checkout_says_how_to_update_it(tmp_path, monkeypatch):
    fx.git_repo(tmp_path / "checkout")
    monkeypatch.setenv(
        "MIKES_APP_DIST_INFO", str(fx.dist_info(tmp_path / "dev", "editable", source=tmp_path / "checkout"))
    )
    with make_client(tmp_path / "data") as c:
        a = c.get("/api/about").json()
        assert a["kind"] == "editable" and not a["can_update"] and "git pull" in a["howto"]
        r = c.post("/api/p/me/update")
        assert r.status_code == 409 and "git pull" in r.json()["error"]
        assert c.get("/api/p/me/jobs").json()["jobs"] == []  # nothing ran


# ---- the check -----------------------------------------------------------------------------------------------


def test_up_to_date(client, github):
    github.answer = (200, {}, fx.comparison(fx.OLD, 0))
    r = client.post("/api/updates/check").json()
    assert r["up_to_date"] and r["behind_by"] == 0 and r["commits"] == [] and r["note"] is None
    assert r["date"] == "2026-11-30T09:00:00Z"  # the installed commit's, which the dist-info lacks
    (req,) = github.requests
    assert req["path"] == f"/repos/mikegrudic/mikes-app/compare/{fx.OLD}...main"
    assert req["headers"]["User-Agent"] == "mikes-app/0.1.0 (update check)"


def test_new_commits_newest_first(client, github):
    github.answer = (200, {}, fx.comparison(fx.OLD, 3))
    r = client.post("/api/updates/check").json()
    assert not r["up_to_date"] and r["behind_by"] == 3
    assert [c["subject"] for c in r["commits"]] == ["Change 3", "Change 2", "Change 1"]
    assert r["commits"][0]["date"] == "2026-12-04T12:00:00Z" and r["head"] == r["commits"][0]["sha"]

    github.answer = (200, {}, fx.comparison(fx.OLD, 25))
    r = client.post("/api/updates/check").json()
    assert r["behind_by"] == 25 and len(r["commits"]) == updates.MAX_LISTED == 20
    assert r["commits"][0]["subject"] == "Change 25" and r["commits"][-1]["subject"] == "Change 6"


def test_a_failing_api_falls_back_to_git(client, github, tmp_path, monkeypatch):
    head = fx.git_repo(tmp_path / "remote")
    monkeypatch.setenv("MIKES_APP_UPDATES_GIT", str(tmp_path / "remote"))
    github.answer = (500, {}, {"message": "boom"})
    r = client.post("/api/updates/check").json()
    assert (r["head"], r["up_to_date"], r["behind_by"], r["commits"]) == (head, False, None, [])
    assert "HTTP 500" in r["note"]


def test_offline_and_rate_limited_are_messages(client, github, tmp_path, monkeypatch):
    with socket.socket() as s:  # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    monkeypatch.setenv("MIKES_APP_UPDATES_URL", f"http://127.0.0.1:{closed}/repos/x/y")
    r = client.post("/api/updates/check")
    assert r.status_code == 502
    msg = r.json()["error"]
    assert msg.startswith("Could not check for updates: GitHub could not be reached") and "git ls-remote failed" in msg

    monkeypatch.setenv("MIKES_APP_UPDATES_URL", github.url)
    github.answer = (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1800000000"}, {"message": "limit"})
    r = client.post("/api/updates/check")
    assert r.status_code == 502 and "limit on requests from this address is used up until" in r.json()["error"]


def test_no_commit_no_check(tmp_path, monkeypatch, github):
    monkeypatch.setenv("MIKES_APP_DIST_INFO", str(fx.dist_info(tmp_path / "wheel", "plain")))
    with make_client(tmp_path / "data") as c:
        r = c.post("/api/updates/check")
    assert r.status_code == 409 and "cannot be compared" in r.json()["error"]
    assert github.requests == []


# ---- the update job ------------------------------------------------------------------------------------------


def job_of(client, jid, pid="me"):
    return wait_for(
        lambda: (j := client.get(f"/api/p/{pid}/jobs/{jid}").json())["status"] not in ("queued", "running") and j
    )


def log_of(client, jid, pid="me"):
    return (client.root / "profiles" / pid / "jobs" / jid / "log.txt").read_text()


def test_update_runs_uv_tool_upgrade_as_a_job(client, tool, tmp_path, monkeypatch):
    uv = fx.fake_uv(tmp_path / "uv", tool)
    monkeypatch.setenv("MIKES_APP_UV", str(uv))
    job = client.post("/api/p/me/update")
    assert job.status_code == 202 and job.json()["kind"] == "app_update"
    jid = job.json()["id"]
    assert job_of(client, jid)["status"] == "done"
    assert json.loads(Path(str(uv) + ".args").read_text()) == ["tool", "upgrade", "mikes-app"]
    r = client.get(f"/api/p/me/jobs/{jid}/result").json()
    assert r["updated"] and r["before"]["commit"] == fx.OLD and r["after"]["commit"] == fx.NEW
    assert "Updated mikes-app v0.1.0 -> v0.1.0" in log_of(client, jid)  # uv's output, in the job's log
    assert client.get("/api/about").json()["pending"]["commit"] == fx.NEW


def test_a_failing_upgrade_fails_the_job_with_uvs_last_words(client, tool, tmp_path, monkeypatch):
    monkeypatch.setenv("MIKES_APP_UV", str(fx.fake_uv(tmp_path / "uv", tool, code=2)))
    jid = client.post("/api/p/me/update").json()["id"]
    job = job_of(client, jid)
    assert job["status"] == "failed"
    assert job["error"] == "uv tool upgrade failed (exit code 2): error: Failed to fetch: network unreachable"
    assert "network unreachable" in log_of(client, jid)
    assert client.get("/api/about").json()["pending"] is None


def test_update_waits_for_running_jobs(client, tool, tmp_path, monkeypatch):
    monkeypatch.setenv("MIKES_APP_UV", str(fx.fake_uv(tmp_path / "uv", tool)))
    monkeypatch.setattr(client.app.state.runner, "_spawn", lambda d: None)  # the job stays queued
    client.post("/api/p/other/jobs", json={"kind": "fake", "params": {}})
    r = client.post("/api/p/me/update")
    assert (
        r.status_code == 409 and r.json()["error"] == "Jobs are running: fake (Other). Update once they have finished."
    )


# ---- restart -------------------------------------------------------------------------------------------------


@pytest.fixture
def relaunch(client, monkeypatch):
    """The client's app as the command line would start it, with the helper and the quit recorded."""
    spawned, quit = [], threading.Event()
    rl = restart.Relaunch(["mikes-app", "serve"], "127.0.0.1", 9, quit=quit.set)
    client.app.state.relaunch = rl
    monkeypatch.setattr(restart, "spawn", lambda *a: spawned.append(a) or type("P", (), {"pid": 4321})())
    monkeypatch.setattr(routes_update, "QUIT_DELAY_S", 0.01)
    return spawned, quit


def test_restart_is_refused_while_a_job_runs(client, relaunch):
    spawned, quit = relaunch
    jid = client.post("/api/p/other/jobs", json={"kind": "fake", "params": {"steps": 200, "interval": 0.1}}).json()[
        "id"
    ]
    wait_for(lambda: client.get(f"/api/p/other/jobs/{jid}").json()["status"] == "running")
    r = client.post("/api/restart")
    assert (
        r.status_code == 409 and r.json()["error"] == "Jobs are running: fake (Other). Restart once they have finished."
    )
    assert spawned == [] and not quit.is_set()

    client.post(f"/api/p/other/jobs/{jid}/kill")
    r = client.post("/api/restart")
    assert r.status_code == 200 and r.json()["instance"] == client.get("/api/meta").json()["instance"]
    ((argv, host, port, log),) = spawned
    assert (argv, host, port, log) == (["mikes-app", "serve"], "127.0.0.1", 9, client.root / "restart.log")
    assert quit.wait(5)
    assert client.post("/api/restart").json()["error"] == "The app is already restarting."


def test_restart_needs_the_command_line(client):
    r = client.post("/api/restart")
    assert r.status_code == 409 and "not started by the mikes-app command" in r.json()["error"]


def test_uv_is_found_where_installers_put_it_without_path(tmp_path, monkeypatch):
    """An app started from the Dock or Spotlight has a bare PATH; uv in, say, Homebrew's bin is still found."""
    from mikes_app import updates

    assert "/opt/homebrew/bin/uv" in updates.UV_PLACES
    monkeypatch.delenv("MIKES_APP_UV", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    brew = tmp_path / "brew" / "uv"
    brew.parent.mkdir()
    monkeypatch.setattr(updates, "UV_PLACES", (str(tmp_path / "none" / "uv"), str(brew)))
    assert updates.find_uv() is None
    brew.write_text("#!/bin/sh\n")
    brew.chmod(0o755)
    assert updates.find_uv() == str(brew)
