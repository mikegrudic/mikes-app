"""Restart on the same port: a detached helper waits for this process to exit and its port to come free, then
starts the app again with the same command line.

The helper is this file's source as it was when the app started, run with ``python -I -c``, so a restart after an
update runs the helper the old process knows rather than whatever the update put on disk. Standard library only.
"""

import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

LOG_FILE = "restart.log"  # in the data folder: the helper's output, then the restarted app's
WAIT_S = 60.0
POLL_S = 0.1

if "__file__" in globals():  # not when run as the helper
    with open(__file__) as _f:
        _SOURCE = _f.read()


@dataclass
class Relaunch:
    """How a running app starts again: its command line and address, and how to end this run of it (close the
    window, or stop the server)."""

    argv: list
    host: str
    port: int
    quit: Callable[[], None]


def app_argv(*args: str) -> list[str]:
    """The command line of ``mikes-app *args`` with this Python."""
    return [sys.executable, "-m", "mikes_app.cli", *args]


def spawn(argv: list, host: str, port: int, log_path, pid: int | None = None) -> subprocess.Popen:
    """Start the helper: once process ``pid`` (this one by default) has exited and ``host:port`` is free, it
    becomes ``argv``. Its output, and then the app's, go to ``log_path``."""
    pid = os.getpid() if pid is None else pid
    cmd = [sys.executable, "-I", "-c", _SOURCE, "--pid", str(pid), "--host", host, "--port", str(port), "--", *argv]
    with open(log_path, "w") as log:
        return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)  # fmt: skip


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # someone else's process
        return True
    return not _zombie(pid)


def _zombie(pid: int) -> bool:
    """Whether ``pid`` has exited but its parent has not yet reaped it."""
    try:
        with open(f"/proc/{pid}/stat") as f:  # Linux: the state follows the parenthesized name
            return f.read().rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        pass
    try:
        out = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)], check=False, capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return out.stdout.strip().startswith("Z")


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        if sys.platform != "win32":  # as the app binds: TIME_WAIT connections do not count
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def _wait(cond, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            return False
        time.sleep(POLL_S)
    return True


def main(args: list[str]) -> int:
    """``--pid PID --host HOST --port PORT [--timeout S] -- COMMAND...``"""
    sep = args.index("--")
    opts = dict(zip(args[:sep:2], args[1:sep:2]))
    cmd = args[sep + 1 :]
    pid, host, port = int(opts["--pid"]), opts["--host"], int(opts["--port"])
    timeout = float(opts.get("--timeout", WAIT_S))

    def say(msg):
        print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)

    if not _wait(lambda: not _alive(pid), timeout):
        say(f"process {pid} still runs after {timeout:g} s; not restarting")
        return 1
    if not _wait(lambda: _port_free(host, port), timeout):
        say(f"port {port} on {host} is still busy after {timeout:g} s; not restarting")
        return 1
    say(f"restarting as process {os.getpid()}: {' '.join(cmd)}")
    os.execv(cmd[0], cmd)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
