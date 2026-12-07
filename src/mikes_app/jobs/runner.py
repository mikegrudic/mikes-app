"""Job runner: one child process per job, one heavy job at a time, the rest queued in submission order.

The job directory ``profiles/<pid>/jobs/<jid>/`` is the whole protocol, so jobs outlive the server and a new
runner on the same data root picks up where the last one stopped:

- ``request.json``  {kind, params, profile, created}; written once at submit.
- ``job.json``      status and timestamps. Written by the runner while the job is queued, by the worker while
                    it runs, and by the runner again only once the worker's process is gone.
- ``events.jsonl``  one JSON event per line, appended by the worker.
- ``log.txt``       the worker's stdout and stderr.
- ``result.json``   the return value of the kind's ``run``.
- ``STOP``          present = graceful stop requested.

Kinds listed in ``LIGHT_KINDS`` run alongside the heavy job instead of queueing behind it.
"""

import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from mikes_app.store.fs import NotFound, check_id, jobs_dir, make_unique_dir, now_iso, read_json, write_json

ACTIVE = ("queued", "running")
PUBLIC_KEYS = ("id", "kind", "status", "created", "started", "finished", "error", "n_events", "progress")
KILL_GRACE_S = 3.0
POLL_S = 0.2
LIGHT_KINDS: frozenset[str] = frozenset({"garmin_sync", "place_lookup", "surface_labels"})

_KIND_RE = re.compile(r"[a-z][a-z0-9_]*")


def check_kind(kind: str) -> None:
    """ValueError unless a kind module exists. Never imports it: a kind may pull in a solver or other heavy
    library that belongs only in the worker process."""
    if not isinstance(kind, str) or not _KIND_RE.fullmatch(kind):
        raise ValueError(f"invalid job kind {kind!r}")
    if importlib.util.find_spec(f"mikes_app.jobs.kinds.{kind}") is None:
        raise ValueError(f"unknown job kind {kind!r}")


def _is_heavy(kind: str) -> bool:
    return kind not in LIGHT_KINDS


def _leader_alive(os_pid: int) -> bool:
    """True if ``os_pid`` runs and still leads its own process group, as a worker does (guards against reuse)."""
    try:
        return os.getpgid(os_pid) == os_pid
    except (ProcessLookupError, PermissionError):
        return False


def _public(job: dict) -> dict:
    return {k: job.get(k) for k in PUBLIC_KEYS}


class Runner:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.RLock()
        self._queue: list[Path] = []
        # job dir -> (Popen, or None for a worker left by an earlier server; os pid = process group id)
        self._running: dict[Path, tuple[subprocess.Popen | None, int]] = {}
        self._heavy: dict[Path, bool] = {}
        self._wake = threading.Event()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        self._recover()

    # -- lifecycle -----------------------------------------------------------------------------------------

    def _recover(self) -> None:
        for f in sorted(self.root.glob("profiles/*/jobs/*/job.json"), key=lambda f: f.parent.name):
            d, job = f.parent, read_json(f)
            if job["status"] == "queued":
                self._queue.append(d)
            elif job["status"] == "running":
                os_pid = job.get("os_pid")
                if os_pid and _leader_alive(os_pid):
                    self._running[d] = (None, os_pid)
                else:
                    msg = "job process is gone (server restart or crash); see log.txt"
                    self._update(d, status="failed", finished=now_iso(), error=msg)
        self.tick()

    def start(self) -> None:
        """Watch running jobs and start queued ones in a background thread."""
        self._thread = threading.Thread(target=self._loop, name="job-runner", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop watching. Running jobs keep running; the next runner adopts them."""
        self._closed.set()
        self._wake.set()
        if self._thread:
            self._thread.join()

    def _loop(self) -> None:
        while not self._closed.is_set():
            self._wake.wait(POLL_S)
            self._wake.clear()
            try:
                self.tick()
            except Exception:
                traceback.print_exc()

    def tick(self) -> None:
        """Reap finished workers and start whatever the queue allows."""
        with self._lock:
            for d, (proc, os_pid) in list(self._running.items()):
                gone = proc.poll() is not None if proc else not _leader_alive(os_pid)
                if gone:
                    del self._running[d]
                    if read_json(d / "job.json")["status"] == "running":
                        how = f" with code {proc.returncode}" if proc else ""
                        msg = f"worker exited{how} without reporting; see log.txt"
                        self._update(d, status="failed", finished=now_iso(), error=msg)
            heavy_busy = any(self._is_heavy(d) for d in self._running)
            for d in list(self._queue):
                heavy = self._is_heavy(d)
                if heavy and heavy_busy:
                    continue
                self._queue.remove(d)
                self._spawn(d)
                heavy_busy |= heavy

    # -- helpers -------------------------------------------------------------------------------------------

    def _is_heavy(self, d: Path) -> bool:
        if d not in self._heavy:
            self._heavy[d] = _is_heavy(read_json(d / "job.json")["kind"])
        return self._heavy[d]

    def _update(self, d: Path, **fields) -> dict:
        job = read_json(d / "job.json")
        job.update(fields)
        write_json(d / "job.json", job)
        return job

    def _spawn(self, d: Path) -> None:
        self._update(d, status="running", started=now_iso())
        env = {**os.environ, "MIKES_APP_HOME": str(self.root), "PYTHONUNBUFFERED": "1"}
        try:
            with open(d / "log.txt", "ab") as log:
                proc = subprocess.Popen(
                    [sys.executable, "-m", "mikes_app.jobs.worker", str(d)],
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    cwd=d,
                    env=env,
                    start_new_session=True,
                )
        except OSError as e:
            self._update(d, status="failed", finished=now_iso(), error=f"could not start worker: {e}")
            return
        self._running[d] = (proc, proc.pid)

    def _kill_group(self, proc: subprocess.Popen | None, pgid: int) -> None:
        """SIGTERM the whole process group, give it KILL_GRACE_S, then SIGKILL whatever is left."""
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + KILL_GRACE_S
        while time.monotonic() < deadline:
            if (proc.poll() is not None) if proc else not _leader_alive(pgid):
                break
            time.sleep(0.05)
        # also reaches grandchildren that ignored SIGTERM or outlived the worker
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        if proc:
            proc.wait()

    def _dir(self, pid: str, jid: str) -> Path:
        d = jobs_dir(self.root, pid) / check_id(jid, "job id")
        if not (d / "job.json").is_file():
            raise NotFound(f"no job {jid!r}")
        return d

    def _job(self, d: Path) -> dict:
        job = _public(read_json(d / "job.json"))
        job["id"] = d.name
        return job

    # -- API -----------------------------------------------------------------------------------------------

    def submit(self, pid: str, kind: str, params: dict | None = None) -> str:
        """Queue a job for profile ``pid`` and return its id. ValueError for an unknown kind."""
        check_kind(kind)
        params = {} if params is None else params
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        jid, d = make_unique_dir(jobs_dir(self.root, pid))
        created = now_iso()
        write_json(d / "request.json", {"kind": kind, "params": params, "profile": pid, "created": created})
        job = {
            "id": jid,
            "kind": kind,
            "profile": pid,
            "status": "queued",
            "created": created,
            "started": None,
            "finished": None,
            "error": None,
            "n_events": 0,
            "progress": {"fraction": None, "message": None},
        }
        write_json(d / "job.json", job)
        with self._lock:
            self._queue.append(d)
            self.tick()
        return jid

    def get(self, pid: str, jid: str) -> dict:
        return self._job(self._dir(pid, jid))

    def list_jobs(self, pid: str, active: bool = False) -> list[dict]:
        """Jobs of a profile, newest first."""
        jobs = [self._job(f.parent) for f in sorted(jobs_dir(self.root, pid).glob("*/job.json"), reverse=True)]
        return [j for j in jobs if j["status"] in ACTIVE] if active else jobs

    def active_everywhere(self) -> list[dict]:
        """Queued and running jobs of every profile, each with its ``profile``."""
        out = []
        for f in sorted(self.root.glob("profiles/*/jobs/*/job.json")):
            try:
                job = read_json(f)
            except (NotFound, ValueError):
                continue
            if job.get("status") in ACTIVE:
                out.append({**self._job(f.parent), "profile": f.parents[2].name})
        return out

    def events(self, pid: str, jid: str, after: int = 0) -> tuple[list[dict], int, str]:
        """Events with ``i >= after``, the ``after`` to pass next time, and the job status."""
        d = self._dir(pid, jid)
        status = read_json(d / "job.json")["status"]  # read first so no event written before it is missed
        out = []
        n = 0
        try:
            with open(d / "events.jsonl") as f:
                for line in f:
                    if not line.endswith("\n"):
                        break  # being written
                    if n >= after:
                        out.append(json.loads(line))
                    n += 1
        except FileNotFoundError:
            pass
        return out, max(n, after), status

    def result_path(self, pid: str, jid: str) -> Path:
        p = self._dir(pid, jid) / "result.json"
        if not p.is_file():
            raise NotFound(f"job {jid!r} has no result")
        return p

    def stop(self, pid: str, jid: str) -> dict:
        """Graceful: a running job sees ``should_stop()`` and returns what it has; a queued one never starts."""
        d = self._dir(pid, jid)
        with self._lock:
            status = read_json(d / "job.json")["status"]
            if status == "queued":
                self._queue.remove(d)
                self._update(d, status="stopped", finished=now_iso())
            elif status == "running":
                (d / "STOP").touch()
        return self._job(d)

    def kill(self, pid: str, jid: str) -> dict:
        """Hard: the job's whole process group is killed; no result."""
        d = self._dir(pid, jid)
        with self._lock:
            job = read_json(d / "job.json")
            if job["status"] == "queued":
                self._queue.remove(d)
                self._update(d, status="killed", finished=now_iso())
            elif job["status"] == "running":
                proc, pgid = self._running.pop(d, (None, job.get("os_pid")))
                if pgid:
                    self._kill_group(proc, pgid)
                if read_json(d / "job.json")["status"] == "running":
                    self._update(d, status="killed", finished=now_iso())
                self.tick()
        return self._job(d)
