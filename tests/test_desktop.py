"""The desktop window's startup and shutdown, without a window: a stray PYTHONPATH, ports, the server thread, a
second window on a running app, the job runner across a close, window geometry and the Reload item."""

import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

import mikes_app
from mikes_app import cli, desktop
from mikes_app.server.app import create_app
from mikes_app.store.fs import read_json
from mikes_app.store.profiles import create_profile


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    return tmp_path.resolve()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serving(root):
    server = desktop.ServerThread(create_app(root), desktop.listen("127.0.0.1", 0))
    assert server.start()
    return server


def refused(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    except OSError:
        return True
    return False


# ---- startup -------------------------------------------------------------------------------------------------


@pytest.mark.skipif(sys.prefix == sys.base_prefix, reason="only in a virtual environment")
def test_site_packages_on_pythonpath_do_not_shadow_the_environment(tmp_path):
    # as a shell that exports another Python's site-packages does; its numpy would come first and fail to import
    other = tmp_path / "lib" / "python3.9" / "site-packages"
    (other / "numpy").mkdir(parents=True)
    (other / "numpy" / "__init__.py").write_text("raise ImportError('the other Python numpy')")
    src = Path(mikes_app.__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(other), str(src)])}
    code = "import mikes_app, numpy; print(numpy.__file__)"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    assert str(tmp_path) not in out.stdout


# ---- ports ---------------------------------------------------------------------------------------------------


def test_listen_keeps_the_port_when_free_and_takes_another_when_busy():
    port = free_port()
    a = desktop.listen("127.0.0.1", port)
    assert a.getsockname()[1] == port
    a.listen()
    b = desktop.listen("127.0.0.1", port)
    assert b.getsockname()[1] not in (port, 0)
    a.close()
    b.close()


def test_app_meta_tells_the_app_from_other_servers():
    assert desktop.app_meta(f"http://127.0.0.1:{free_port()}/") is None  # nothing there

    class Other(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"hello": 1}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    other = http.server.HTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    try:
        assert desktop.app_meta(f"http://127.0.0.1:{other.server_port}/") is None
    finally:
        other.shutdown()
        other.server_close()


# ---- the server thread ---------------------------------------------------------------------------------------


def test_server_answers_before_start_returns_and_stops_with_the_runner(root):
    app = create_app(root)
    server = desktop.ServerThread(app, desktop.listen("127.0.0.1", 0))
    assert server.start()
    meta = desktop.app_meta(server.url)
    assert meta["data"] == str(root)
    assert app.state.runner._thread.is_alive()
    server.stop()
    assert not server.running
    assert not app.state.runner._thread.is_alive()  # the lifespan's shutdown ran
    assert refused(server.port)
    server.stop()  # again: nothing to do


def test_wait_until_up_gives_up():
    url = f"http://127.0.0.1:{free_port()}/"
    t = time.monotonic()
    assert not desktop.wait_until_up(url, timeout=0.3)
    assert not desktop.wait_until_up(url, timeout=30, alive=lambda: False)
    assert time.monotonic() - t < 5


def test_a_running_job_outlives_the_server_and_the_next_one_adopts_it(root):
    server = serving(root)
    job = httpx.post(server.url + "api/p/me/jobs", json={"kind": "fake", "params": {"steps": 50, "interval": 0.1}})
    jid = job.json()["id"]
    jdir = root / "profiles" / "me" / "jobs" / jid
    deadline = time.monotonic() + 20
    while "os_pid" not in read_json(jdir / "job.json") and time.monotonic() < deadline:  # the worker has started
        time.sleep(0.05)
    server.stop()
    worker = read_json(jdir / "job.json")["os_pid"]
    os.kill(worker, 0)  # still running: the window closing does not stop jobs

    again = serving(root)
    try:
        deadline = time.monotonic() + 30
        while (status := httpx.get(again.url + f"api/p/me/jobs/{jid}").json()["status"]) == "running":
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert status == "done"
    finally:
        again.stop()


# ---- run: serve, or open a window on the app already running -------------------------------------------------


@pytest.fixture
def shown(monkeypatch):
    """desktop.show replaced by a recorder; it checks the server answers, then closes the 'window'."""
    calls = []

    def show(url, root, on_close=None):
        calls.append({"url": url, "meta": desktop.app_meta(url), "on_close": on_close})
        if on_close:
            on_close()

    monkeypatch.setattr(desktop, "show", show)
    return calls


def test_run_serves_shows_and_stops_when_the_window_closes(root, shown):
    port = free_port()
    desktop.run(root, port)
    (call,) = shown
    assert call["url"] == f"http://127.0.0.1:{port}/"
    assert call["meta"]["data"] == str(root)  # up before the window opened
    assert call["on_close"] is not None
    assert refused(port)  # and down once it closed


def test_a_second_window_opens_on_the_running_app(root, shown):
    server = serving(root)
    try:
        desktop.run(root, server.port)
        (call,) = shown
        assert call["url"] == server.url and call["on_close"] is None  # no second server; closing leaves it up
        assert desktop.app_meta(server.url) is not None
    finally:
        server.stop()


def test_a_busy_port_with_other_data_gets_a_server_of_its_own(root, tmp_path_factory, shown):
    other = tmp_path_factory.mktemp("other").resolve()
    create_profile(other, "Other", pid="other")
    server = serving(other)
    try:
        desktop.run(root, server.port)
        (call,) = shown
        assert call["url"] != server.url
        assert call["meta"]["data"] == str(root)
    finally:
        server.stop()


def test_cli_opens_the_window_by_default(tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr(desktop, "run", lambda root, port: got.append((root, port)))
    cli.main(["--data", str(tmp_path / "d")])
    cli.main(["--data", str(tmp_path / "d"), "--port", "9999"])
    assert got == [((tmp_path / "d").resolve(), 8765), ((tmp_path / "d").resolve(), 9999)]
    assert (tmp_path / "d" / "profiles" / "me").is_dir()


# ---- window geometry -----------------------------------------------------------------------------------------

LAPTOP = [(0, 0, 1512, 982)]
DESK = [(0, 0, 1512, 982), (1512, -300, 2560, 1440)]


def test_default_size_fits_the_main_screen_centred():
    assert desktop.window_geometry({}, LAPTOP) == {"width": 1432, "height": 902, "x": None, "y": None}
    assert desktop.window_geometry({}, [(0, 0, 3000, 2000)]) == {"width": 1440, "height": 960, "x": None, "y": None}


def test_saved_geometry_returns_while_the_screens_are_the_same():
    saved = {"x": 1700, "y": 40, "width": 2000, "height": 1200, "screens": [list(s) for s in DESK]}
    assert desktop.window_geometry(saved, DESK) == {"width": 2000, "height": 1200, "x": 1700, "y": 40}
    # the big screen is gone: centred, and no larger than what is left
    assert desktop.window_geometry(saved, LAPTOP) == {"width": 1512, "height": 982, "x": None, "y": None}


def test_odd_saved_values_fall_back():
    small = desktop.window_geometry({"width": 10, "height": 10, "screens": LAPTOP}, LAPTOP)
    assert (small["width"], small["height"]) == desktop.MIN_SIZE
    junk = {"width": "wide", "height": True, "x": float("nan"), "y": None, "screens": [list(s) for s in LAPTOP]}
    assert desktop.window_geometry(junk, LAPTOP) == desktop.window_geometry({}, LAPTOP)


def test_geometry_file_round_trip_and_bad_files(tmp_path):
    path = tmp_path / desktop.GEOMETRY_FILE
    assert desktop.load_geometry(path) == {}
    path.write_text("{not json")
    assert desktop.load_geometry(path) == {}
    path.write_text("[1, 2]")
    assert desktop.load_geometry(path) == {}
    desktop.save_geometry(path, {"x": 1, "y": 2, "width": 1000, "height": 700, "screens": LAPTOP})
    assert desktop.load_geometry(path)["width"] == 1000


class FakeEvent:
    def __init__(self, on):
        self.on = on

    def is_set(self):
        return self.on


class FakeWindow:
    def __init__(self, shown=True, gone=False):
        self.events = type("E", (), {"shown": FakeEvent(shown)})()
        self.gone = gone
        self.loaded = []

    def __getattr__(self, name):
        if name in ("x", "y", "width", "height"):
            if self.gone:
                return None
            return {"x": 10, "y": 20, "width": 1200.0, "height": 800.0}[name]
        raise AttributeError(name)

    def load_url(self, url):
        self.loaded.append(url)


def test_keeper_notes_geometry_except_full_screen_or_gone():
    k = desktop.GeometryKeeper(FakeWindow(), LAPTOP)
    k.measure()
    assert k.geometry == {"x": 10, "y": 20, "width": 1200, "height": 800, "screens": [list(s) for s in LAPTOP]}
    k = desktop.GeometryKeeper(FakeWindow(), LAPTOP)
    k.pause()
    k.measure()
    assert k.geometry is None
    k.resume()
    k.measure()
    assert k.geometry is not None
    for w in (FakeWindow(shown=False), FakeWindow(gone=True)):
        k = desktop.GeometryKeeper(w, LAPTOP)
        k.measure()
        assert k.geometry is None


# ---- reload --------------------------------------------------------------------------------------------------


def test_view_reload_loads_the_app_afresh():
    pytest.importorskip("webview")
    w = FakeWindow()
    (view,) = desktop.menus(w, "http://127.0.0.1:1234/")
    assert view.title == "View"
    (item,) = view.items
    assert item.title == "Reload"
    item.function()
    assert w.loaded == ["http://127.0.0.1:1234/"]


# ---- the window's web-view store (macOS) ---------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "darwin", reason="the store is the macOS web view's")
def test_the_window_store_is_fixed_and_lives_outside_the_environment():
    # a new identifier would be a new, empty store: everyone's window preferences gone
    assert desktop.STORE_ID == "6DA52F18-385F-49FF-AAEE-30D92EF8F732"
    pytest.importorskip("Foundation")
    where = desktop.cocoa_store_dir()
    if where is None:
        pytest.skip("this Python has no bundle identifier")
    assert where.parts[-2:] == ("WebsiteDataStore", desktop.STORE_ID.lower())
    assert where.is_relative_to(Path.home() / "Library" / "WebKit")
    # uv tool upgrade replaces the environment; the store is not in it
    assert not where.is_relative_to(Path(sys.prefix).resolve()) and not where.is_relative_to(Path(sys.prefix))
