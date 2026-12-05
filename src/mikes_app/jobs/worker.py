"""Run one job: ``python -m mikes_app.jobs.worker <job_dir>``.

The runner starts this in its own process group with stdout and stderr going to ``log.txt``. Once started, the
worker is the only writer of ``job.json`` until it exits.
"""

import importlib
import os
import sys
import time
import traceback
from pathlib import Path

from mikes_app.jobs import JobError
from mikes_app.server.jsonutil import dumps
from mikes_app.store.fs import now_iso, read_json, write_json


class Context:
    """What a job kind's ``run(ctx)`` gets."""

    def __init__(self, job_dir: Path):
        self.job_dir = Path(job_dir).resolve()
        request = read_json(self.job_dir / "request.json")
        self.params: dict = request.get("params") or {}
        self.pid: str = request["profile"]
        self.data_root: Path = self.job_dir.parents[3]  # <root>/profiles/<pid>/jobs/<jid>
        self._job = read_json(self.job_dir / "job.json")
        self._t0 = time.monotonic()
        self._events = open(self.job_dir / "events.jsonl", "a")
        self._n = self._job.get("n_events", 0)

    def emit(self, event: dict) -> None:
        """Append an event; it gets ``i`` (index) and ``t`` (seconds since start). A ``progress`` event's
        ``fraction`` and ``message`` update the job's progress."""
        if not isinstance(event.get("type"), str):
            raise ValueError("an event needs a string 'type'")
        ev = {"i": self._n, "t": round(time.monotonic() - self._t0, 3), **event}
        # one write per line so a reader never sees half an event, only a missing last line
        self._events.write(dumps(ev) + "\n")
        self._events.flush()
        self._n += 1
        self._job["n_events"] = self._n
        if event["type"] == "progress":
            prog = self._job.setdefault("progress", {"fraction": None, "message": None})
            for k in ("fraction", "message"):
                if k in event:
                    prog[k] = event[k]
        self._save()

    def should_stop(self) -> bool:
        return (self.job_dir / "STOP").exists()

    def log(self, msg: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

    def _save(self, **fields) -> None:
        self._job.update(fields)
        write_json(self.job_dir / "job.json", self._job)


def main(job_dir: str) -> int:
    ctx = Context(job_dir)
    ctx._save(os_pid=os.getpid())
    kind = ctx._job["kind"]
    ctx.log(f"job {ctx.job_dir.name}: {kind} {dumps(ctx.params)}")
    try:
        module = importlib.import_module(f"mikes_app.jobs.kinds.{kind}")
        result = module.run(ctx)
    except BaseException as e:
        traceback.print_exc()
        sys.stdout.flush()
        msg = str(e) if isinstance(e, JobError) else f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
        ctx._save(status="failed", error=msg, finished=now_iso())
        return 1
    write_json(ctx.job_dir / "result.json", result)
    status = "stopped" if ctx.should_stop() else "done"
    ctx._save(status=status, finished=now_iso())
    ctx.log(status)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
