"""Update the app with ``uv tool upgrade mikes-app``, uv's output going to the job's log. Help > About starts it.

Result: ``before`` and ``after`` (``updates.install_info`` on disk), and ``updated``, whether they differ. The
running server keeps the old code until it restarts.
"""

import os
import subprocess
from collections import deque

from mikes_app import updates
from mikes_app.jobs import JobError


def _key(info: dict) -> tuple:
    return info["version"], info["commit"]


def run(ctx):
    before = updates.install_info()
    if before["kind"] != updates.UV_TOOL:
        raise JobError("Only a copy installed with `uv tool install` can update itself.")
    uv = updates.find_uv()
    if not uv:
        places = ", ".join(p.rsplit("/", 1)[0] for p in updates.UV_PLACES)
        raise JobError(f"uv was not found on PATH or in {places}.")
    cmd = [uv, "tool", "upgrade", "mikes-app"]
    ctx.emit({"type": "progress", "message": "uv tool upgrade mikes-app"})
    ctx.log("running " + " ".join(cmd))
    tail = deque(maxlen=1)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}  # fail rather than wait for a password nobody can type
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=env, text=True, encoding="utf-8", errors="replace")  # fmt: skip
    except OSError as e:
        raise JobError(f"Could not run uv: {e}") from None
    with proc:
        for line in proc.stdout:
            print(line, end="", flush=True)
            if line.strip():
                tail.append(line.strip())
    if proc.returncode:
        last = f": {tail[0]}" if tail else ""
        raise JobError(f"uv tool upgrade failed (exit code {proc.returncode}){last}")
    after = updates.install_info()
    ctx.log(f"{before['commit'] or before['version']} -> {after['commit'] or after['version']}")
    return {"before": before, "after": after, "updated": _key(after) != _key(before)}
