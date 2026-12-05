"""Browser smoke tests: the real server on a temporary data root, with map tiles answered locally."""

import re
import socket
import subprocess
import sys
import time

import httpx
import pytest

TILE_HOSTS = re.compile(r"https?://[^/]*(nationalmap\.gov|opentopomap\.org|openstreetmap\.org|amazonaws\.com)/")
# A 1x1 transparent PNG.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360606060000000050001a5f645400000000049454e44ae426082"
)


def pytest_collection_modifyitems(items):
    for item in items:
        if "tests/ui/" in str(item.fspath).replace("\\", "/"):
            item.add_marker(pytest.mark.ui)


@pytest.fixture
def app_url(tmp_path):
    """Base URL of a server started for this test on its own data root (profile ``me``)."""
    yield from serve(tmp_path)


def serve(tmp_path, env=None):
    """Start the server on a free port with data in ``tmp_path/data``; yield its URL, then stop it."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    argv = ["serve", "--port", str(port), "--data", str(tmp_path / "data"), "--no-browser"]
    proc = subprocess.Popen(
        [sys.executable, "-c", "from mikes_app.cli import main; main()", *argv],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                if httpx.get(url + "/api/meta", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline or proc.poll() is not None:
                raise RuntimeError("the server did not start")
            time.sleep(0.1)
        yield url
    finally:
        proc.terminate()
        proc.wait(10)


@pytest.fixture
def app(page, app_url):
    """The app's page, loaded. Fails the test if the browser console reported an error."""
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route(TILE_HOSTS, lambda route: route.fulfill(status=200, content_type="image/png", body=PNG))
    page.goto(app_url)
    page.wait_for_selector("#route-list")
    page.base = app_url
    yield page
    assert not errors, errors


@pytest.fixture
def import_route(app):
    """Import a GPX file through the Import dialog and wait for it to be listed and selected."""

    def run(path):
        # the route list's button: the Pacing Plan has an Import… of its own once a plan has drawn
        app.locator(".list-pane").get_by_role("button", name="Import…").click()
        dialog = app.locator(".modal-layer")
        dialog.locator('input[type="file"]').set_input_files(str(path))
        dialog.get_by_role("button", name="Import", exact=True).click()
        dialog.wait_for(state="detached")  # it closes once the route is listed and selected
        app.locator("#route-profile canvas").first.wait_for()

    return run
