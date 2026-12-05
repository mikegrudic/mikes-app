"""Job lifecycle with the ``fake`` kind, driven through the Runner directly."""

import os
import signal
import time

import pytest

from mikes_app.jobs.runner import Runner
from mikes_app.store.fs import read_json
from mikes_app.store.profiles import create_profile


def wait_for(cond, timeout=20.0, what="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    create_profile(tmp_path, "Other", pid="other")
    return tmp_path


@pytest.fixture
def runner(root):
    r = Runner(root)
    r.start()
    yield r
    for pid in ("me", "other"):
        for job in r.list_jobs(pid, active=True):
            r.kill(pid, job["id"])
    r.close()


def status(runner, jid, pid="me"):
    return runner.get(pid, jid)["status"]


def test_run_to_completion_with_events_and_progress(runner, root):
    jid = runner.submit("me", "fake", {"steps": 5, "interval": 0.05})
    wait_for(lambda: status(runner, jid) == "done", what="done")
    job = runner.get("me", jid)
    assert job["n_events"] == 5
    assert job["progress"] == {"fraction": 1.0, "message": "step 5 of 5"}
    assert job["started"] and job["finished"] and job["error"] is None

    events, nxt, st = runner.events("me", jid, 0)
    assert [e["i"] for e in events] == [0, 1, 2, 3, 4] and nxt == 5 and st == "done"
    assert all(e["type"] == "progress" for e in events)
    assert events == sorted(events, key=lambda e: e["t"])
    later, nxt2, _ = runner.events("me", jid, 3)
    assert [e["i"] for e in later] == [3, 4] and nxt2 == 5
    assert runner.events("me", jid, 5)[:2] == ([], 5)

    assert read_json(runner.result_path("me", jid)) == {"steps_done": 5}
    assert "job " in (root / "profiles/me/jobs" / jid / "log.txt").read_text()


def test_progress_visible_while_running(runner):
    jid = runner.submit("me", "fake", {"steps": 200, "interval": 0.05})
    job = wait_for(lambda: (j := runner.get("me", jid))["n_events"] >= 2 and j, what="events")
    assert job["status"] == "running"
    assert 0 < job["progress"]["fraction"] < 1
    runner.kill("me", jid)


def test_graceful_stop_keeps_result(runner):
    jid = runner.submit("me", "fake", {"steps": 500, "interval": 0.05})
    wait_for(lambda: runner.get("me", jid)["n_events"] >= 3, what="events")
    assert runner.stop("me", jid)["status"] == "running"
    wait_for(lambda: status(runner, jid) == "stopped", what="stopped")
    done = read_json(runner.result_path("me", jid))["steps_done"]
    assert 3 <= done < 500


def test_kill_leaves_no_process_including_grandchildren(runner, root):
    jid = runner.submit("me", "fake", {"steps": 1000, "interval": 0.05, "spawn_child": True})
    events = wait_for(lambda: runner.events("me", jid, 0)[0], what="child event")
    child = events[0]["pid"]
    worker = wait_for(lambda: read_json(root / "profiles/me/jobs" / jid / "job.json").get("os_pid"), what="os_pid")
    assert alive(child) and alive(worker)

    job = runner.kill("me", jid)
    assert job["status"] == "killed" and job["finished"]
    assert not alive(worker)
    # the grandchild is reparented on its parent's death and reaped by init shortly after
    wait_for(lambda: not alive(child), timeout=5, what="grandchild gone")
    assert not group_alive(worker)
    with pytest.raises(LookupError):
        runner.result_path("me", jid)


def test_heavy_jobs_queue_in_order(runner):
    a = runner.submit("me", "fake", {"steps": 6, "interval": 0.05})
    b = runner.submit("other", "fake", {"steps": 2, "interval": 0.05})
    c = runner.submit("me", "fake", {"steps": 2, "interval": 0.05})
    assert status(runner, a) == "running"
    assert status(runner, b, "other") == "queued" and status(runner, c) == "queued"
    assert [j["id"] for j in runner.list_jobs("me", active=True)] == [c, a]
    wait_for(lambda: status(runner, c) == "done", what="c done")
    ja, jb, jc = runner.get("me", a), runner.get("other", b), runner.get("me", c)
    assert ja["status"] == jb["status"] == "done"
    assert ja["finished"] <= jb["started"] and jb["finished"] <= jc["started"]
    assert runner.list_jobs("me", active=True) == []


def test_stop_and_kill_queued_job(runner):
    a = runner.submit("me", "fake", {"steps": 200, "interval": 0.05})
    b = runner.submit("me", "fake", {"steps": 2, "interval": 0.05})
    c = runner.submit("me", "fake", {"steps": 2, "interval": 0.05})
    assert runner.stop("me", b)["status"] == "stopped"
    assert runner.kill("me", c)["status"] == "killed"
    runner.kill("me", a)
    time.sleep(0.5)
    assert status(runner, b) == "stopped" and runner.get("me", b)["started"] is None
    assert status(runner, c) == "killed"


def test_failure_reports_message(runner, root):
    jid = runner.submit("me", "fake", {"steps": 5, "interval": 0.01, "fail_at": 2})
    wait_for(lambda: status(runner, jid) == "failed", what="failed")
    job = runner.get("me", jid)
    assert job["error"] == "RuntimeError: fake failure at step 2"
    assert job["n_events"] == 2
    assert "Traceback" in (root / "profiles/me/jobs" / jid / "log.txt").read_text()


def test_unknown_kind_and_bad_params(runner):
    for kind in ("nope", "../fake", "Fake", ""):
        with pytest.raises(ValueError):
            runner.submit("me", kind, {})
    with pytest.raises(ValueError):
        runner.submit("me", "fake", [1, 2])


def test_jobs_are_scoped_to_their_profile(runner):
    jid = runner.submit("me", "fake", {"steps": 1, "interval": 0.01})
    with pytest.raises(LookupError):
        runner.get("other", jid)
    assert runner.list_jobs("other") == []


def test_recovery_after_server_death(root):
    """A job left 'running' by a dead worker becomes failed; a queued job is started by the next runner."""
    old = Runner(root)  # never started: its process 'dies' with the jobs in this state
    a = old.submit("me", "fake", {"steps": 1000, "interval": 0.05})
    b = old.submit("me", "fake", {"steps": 2, "interval": 0.05})
    jobs = root / "profiles/me/jobs"
    os_pid = wait_for(lambda: read_json(jobs / a / "job.json").get("os_pid"), what="os_pid")
    os.killpg(os_pid, signal.SIGKILL)
    os.waitpid(os_pid, 0)  # it is our child; a real dead server leaves no zombie
    assert read_json(jobs / a / "job.json")["status"] == "running"
    assert read_json(jobs / b / "job.json")["status"] == "queued"

    new = Runner(root)
    new.start()
    try:
        ja = new.get("me", a)
        assert ja["status"] == "failed" and "process is gone" in ja["error"]
        wait_for(lambda: new.get("me", b)["status"] == "done", what="queued job done")
    finally:
        new.close()


def test_new_runner_adopts_live_worker(root):
    old = Runner(root)
    jid = old.submit("me", "fake", {"steps": 1000, "interval": 0.05})
    jobs = root / "profiles/me/jobs"
    os_pid = wait_for(lambda: read_json(jobs / jid / "job.json").get("os_pid"), what="os_pid")

    new = Runner(root)
    new.start()
    try:
        assert new.get("me", jid)["status"] == "running"
        queued = new.submit("me", "fake", {"steps": 1, "interval": 0.01})
        assert new.get("me", queued)["status"] == "queued"  # the adopted job holds the heavy slot
        new.stop("me", jid)
        wait_for(lambda: new.get("me", jid)["status"] == "stopped", what="adopted job stopped")
        os.waitpid(os_pid, 0)  # reap: the worker is a child of this test process, not of `new`
        wait_for(lambda: new.get("me", queued)["status"] == "done", what="queued job done")
    finally:
        new.close()


def test_submit_never_imports_the_kind_module(runner):
    # A kind may pull a solver into whatever imports it; only the worker process should.
    import sys

    sys.modules.pop("mikes_app.jobs.kinds.fake", None)
    jid = runner.submit("me", "fake", {"steps": 1, "interval": 0.01})
    wait_for(lambda: status(runner, jid) == "done", what="job done")
    assert "mikes_app.jobs.kinds.fake" not in sys.modules


def test_a_job_error_is_reported_verbatim(runner):
    msg = "No feasible route found: try more miles or another shape"
    jid = runner.submit("me", "fake", {"user_error": msg})
    wait_for(lambda: status(runner, jid) == "failed", what="failed")
    assert runner.get("me", jid)["error"] == msg
