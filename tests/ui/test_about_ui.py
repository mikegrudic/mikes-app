"""Help > About in the browser: the installed commit, a check against a fake GitHub, the update with a fake uv, and a
restart of the test's own server that the page waits out and reloads from."""

import importlib.util
import os
import re
from pathlib import Path

import pytest
from conftest import PNG, TILE_HOSTS, serve
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location(
    "updates_fakes", Path(__file__).parent.parent / "server" / "updates_fakes.py"
)
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

SHOTS = os.environ.get("MIKES_APP_SHOTS")  # a folder to save screenshots in, when set
# a restarting server refuses connections for a moment; the page expects that
EXPECTED = re.compile(r"Failed to load resource|ERR_CONNECTION_REFUSED|Failed to fetch")


@pytest.fixture
def install():
    return "uv_tool"


@pytest.fixture
def github():
    gh = fx.FakeGitHub()
    gh.answer = (200, {}, fx.comparison(fx.OLD, 3))
    yield gh
    gh.close()


@pytest.fixture
def dist(tmp_path, install):
    if install == "editable":
        fx.git_repo(tmp_path / "checkout")
    return fx.dist_info(tmp_path / "env", install, source=tmp_path / "checkout")


@pytest.fixture
def about(page, tmp_path, github, dist):
    """The app's page on a server that sees the fake install, GitHub and uv."""
    env = {**os.environ, "MIKES_APP_DIST_INFO": str(dist), "MIKES_APP_UPDATES_URL": github.url,
           "MIKES_APP_UPDATES_GIT": str(tmp_path / "no-such-repo"),
           "MIKES_APP_UV": str(fx.fake_uv(tmp_path / "uv", dist))}  # fmt: skip
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and not EXPECTED.search(m.text) else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route(TILE_HOSTS, lambda route: route.fulfill(status=200, content_type="image/png", body=PNG))
    server = serve(tmp_path, env)
    page.goto(next(server))
    page.wait_for_selector("#route-list")
    page.data = tmp_path / "data"
    yield page
    server.close()
    fx.stop_restarted(page.data / "restart.log")
    assert not errors, errors


def open_about(page):
    page.locator("#menubar").get_by_text("Help", exact=True).click()
    page.get_by_text("About Mike’s App…").click()
    dlg = page.locator(".dialog", has_text="About Mike's App")
    expect(dlg).to_be_visible()
    return dlg


def test_about_shows_the_commit_and_what_is_new(about):
    dlg = open_about(about)
    expect(dlg.locator(".about-commit")).to_have_text("Commit 1111111")
    expect(dlg.locator(".about-kind")).to_contain_text("Installed with uv tool")
    expect(dlg.get_by_role("button", name="Update", exact=True)).to_be_visible()
    expect(dlg.get_by_role("button", name="Restart now")).to_be_hidden()
    dlg.get_by_role("button", name="Check for updates").click()
    expect(dlg).to_contain_text("3 new commits on GitHub:")
    expect(dlg.locator(".about-commits li")).to_have_text(
        ["0000003 Change 3 4 Dec 2026", "0000002 Change 2 3 Dec 2026", "0000001 Change 1 2 Dec 2026"]
    )
    expect(dlg.locator(".about-commit")).to_have_text("Commit 1111111, 30 Nov 2026")  # GitHub knows its date
    if SHOTS:
        dlg.screenshot(path=str(Path(SHOTS) / "about_updates.png"))


@pytest.mark.parametrize("install", ["editable"])
def test_a_checkout_is_told_how_to_update_and_offered_no_update(about, tmp_path):
    dlg = open_about(about)
    expect(dlg.locator(".about-kind")).to_contain_text(f"Development checkout ({tmp_path / 'checkout'})")
    expect(dlg).to_contain_text("run `git pull` in it")
    expect(dlg.get_by_role("button", name="Update", exact=True)).to_be_hidden()
    expect(dlg.get_by_role("button", name="Check for updates")).to_be_visible()


@pytest.mark.parametrize("install", ["plain"])
def test_a_copy_without_a_commit_says_it_cannot_compare(about, github):
    dlg = open_about(about)
    expect(dlg.locator(".about-commit")).to_have_text("Commit unknown")
    expect(dlg.get_by_role("button", name="Update", exact=True)).to_be_hidden()
    dlg.get_by_role("button", name="Check for updates").click()
    expect(dlg.locator(".error-text")).to_contain_text("cannot be compared with GitHub")
    assert github.requests == []


def test_update_then_restart_reloads_from_the_new_server(about):
    old = about.evaluate("fetch('api/meta').then((r) => r.json())")["instance"]
    dlg = open_about(about)
    dlg.get_by_role("button", name="Update", exact=True).click()
    expect(dlg).to_contain_text("Updated to commit 2222222.", timeout=30000)
    dlg.get_by_role("button", name="Restart now").click()
    expect(about.locator(".dialog", has_text="Restarting Mike’s App…")).to_be_visible()
    expect(about.locator(".dialog", has_text="Restarting")).to_have_count(0, timeout=40000)  # the page reloaded
    about.wait_for_selector("#route-list")
    new = about.evaluate("fetch('api/meta').then((r) => r.json())")["instance"]
    assert new != old
    expect(open_about(about).locator(".about-commit")).to_have_text("Commit 2222222")  # running the update
