"""Restarting on the same port: the detached helper waits for a process and a port, then becomes the command; a
``mikes-app serve`` on a temporary data folder restarts for real; the window's run wires the restart to its port."""

import importlib.util
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from mikes_app import desktop, restart
from mikes_app.server import routes_update
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("updates_fakes", Path(__file__).parent / "server" / "updates_fakes.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the helper is for POSIX systems")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(cond, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if v := cond():
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def writer(path):
    """A command that writes its process id to ``path``."""
    return [sys.executable, "-c", f"import os; open({str(path)!r}, 'w').write(str(os.getpid()))"]


def test_helper_waits_for_the_process_to_exit_then_becomes_the_command(tmp_path):
    dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    marker, log = tmp_path / "ran", tmp_path / "restart.log"
    helper = restart.spawn(writer(marker), "127.0.0.1", free_port(), log, pid=dummy.pid)
    try:
        time.sleep(1.0)
        assert not marker.exists() and helper.poll() is None  # still waiting
        dummy.kill()  # and left unreaped: a process that has exited counts as gone though its parent has not waited
        wait_for(marker.exists)
        assert helper.wait(10) == 0
        assert marker.read_text() == str(helper.pid)  # the helper became the command
        assert f"restarting as process {helper.pid}: " in log.read_text()
    finally:
        dummy.kill()
        dummy.wait()
        helper.kill()


def test_helper_waits_for_the_port_to_come_free(tmp_path):
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    port = free_port()
    holder = socket.create_server(("127.0.0.1", port))  # the old server's socket, still open
    marker = tmp_path / "ran"
    helper = restart.spawn(writer(marker), "127.0.0.1", port, tmp_path / "restart.log", pid=gone.pid)
    try:
        time.sleep(1.0)
        assert not marker.exists()
        holder.close()
        wait_for(marker.exists)
    finally:
        holder.close()
        helper.kill()


def test_serve_restarts_on_its_port_with_its_data(tmp_path):
    data, port = (tmp_path / "data").resolve(), free_port()
    url = f"http://127.0.0.1:{port}"
    old = subprocess.Popen(
        [sys.executable, "-c", "from mikes_app.cli import main; main()", "serve", "--port", str(port), "--data",
         str(data), "--no-browser"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    log = data / "restart.log"
    try:
        meta = wait_for(lambda: _meta(url))
        assert meta["data"] == str(data)
        r = httpx.post(url + "/api/restart", timeout=5)
        assert r.status_code == 200 and r.json()["instance"] == meta["instance"]
        again = wait_for(lambda: (m := _meta(url)) and m["instance"] != meta["instance"] and m, timeout=30)
        assert again["data"] == str(data)  # the same data, on the same port
        assert old.wait(1) == 0  # the old server stopped by itself
        assert f"serve --host 127.0.0.1 --port {port} --data {data} --no-browser" in log.read_text()
    finally:
        old.kill()
        old.wait()
        fx.stop_restarted(log)


def _meta(url):
    try:
        r = httpx.get(url + "/api/meta", timeout=1)
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def test_the_window_restarts_onto_its_port_and_closes(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    create_profile(root, "Me", pid="me")
    port = free_port()
    spawned, closed = [], threading.Event()
    monkeypatch.setattr(restart, "spawn", lambda *a: spawned.append(a) or type("P", (), {"pid": 1})())
    monkeypatch.setattr(routes_update, "QUIT_DELAY_S", 0.01)

    def show(url, root, on_close=None):  # the window: it asks for a restart, then waits to be closed
        monkeypatch.setattr(desktop, "_close", closed.set)
        assert httpx.post(url + "api/restart", timeout=5).status_code == 200
        assert closed.wait(5)

    monkeypatch.setattr(desktop, "show", show)
    desktop.run(root, port)
    ((argv, host, p, log),) = spawned
    assert argv == [sys.executable, "-m", "mikes_app.cli", "--port", str(port), "--data", str(root)]
    assert (host, p, log) == ("127.0.0.1", port, root / "restart.log")
