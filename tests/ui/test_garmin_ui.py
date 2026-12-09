"""The Garmin sync dialog from the Garmin menu and the Model tab. The server runs with home in a temp folder holding
a fake key file and Garmin's address pointing nowhere; the sync job itself is answered by the browser, so no job
runs and nothing reaches Garmin."""

import json
import os
import re
from datetime import date, timedelta

import pytest
from conftest import serve
from playwright.sync_api import expect

from mikes_app.store import activities as A

KEY = "fake-key-ui-1111"
KEY2 = "fake-key-ui-2222"
LOCAL = "fake-local-key-ui-3333"
SUMMARY = "Downloaded 1 run; 4 already in the library."
JOB = {"id": "jfake", "kind": "garmin_sync", "created": "2026-12-05T10:00:00+00:00", "started": None, "finished": None,
       "error": None, "n_events": 0, "progress": {"fraction": None, "message": None}}  # fmt: skip


@pytest.fixture
def app_url(tmp_path):
    home = tmp_path / "home"
    (home / ".config/garmin").mkdir(parents=True)
    (home / ".config/garmin/connect-personal-api-key").write_text(LOCAL + "\n")
    env = {k: v for k, v in os.environ.items() if k != A.LOCAL_KEY_ENV}
    env.update(HOME=str(home), GARMIN_PERSONAL_API_BASE_URL="http://127.0.0.1:9")
    yield from serve(tmp_path, env)


@pytest.fixture
def garmin(app, tmp_path):
    """The page with the sync job answered here: ``app.started`` lists the sync jobs asked for, ``app.fits`` the
    fit jobs, and ``app.result`` is the sync's result. Every API response the page sees is kept in ``app.seen``."""
    started, seen, polls, fits = [], [], [], []
    result = {"summary": SUMMARY, "n_new": 1, "refit": None, "forecasts": [], "fit_note": None}

    def jobs(route):
        req = route.request
        path = req.url.split("/api/p/me/jobs", 1)[1]
        if req.method == "POST":
            body = json.loads(req.post_data)
            if body["kind"] == "fit":
                fits.append(body)
                return route.fulfill(status=202, json={**JOB, "id": "jfit", "kind": "fit", "status": "queued"})
            if body["kind"] != "garmin_sync":
                return route.continue_()
            started.append(body)
            return route.fulfill(status=202, json={**JOB, "status": "queued"})
        if path.startswith("?active") and started:
            polls.append(1)  # running on the first poll after the start, then gone: finished
            live = [{**JOB, "status": "running", "progress": {"fraction": 0.5, "message": "Runs: 3 found, 1 new"}}]
            return route.fulfill(json={"jobs": live if len(polls) == 1 else []})
        if path == "/jfake":
            return route.fulfill(json={**JOB, "status": "done"})
        if path == "/jfake/result":
            return route.fulfill(json=result)
        if path.startswith("/jfake/events"):
            return route.fulfill(json={"events": [], "next": 0, "status": "done"})
        route.continue_()

    app.route(re.compile(r".*/api/p/me/jobs.*"), jobs)
    app.on("response", lambda r: seen.append(r.text()) if "/api/" in r.url and r.status != 204 else None)
    app.started, app.seen, app.data, app.fits, app.result = started, seen, tmp_path / "data", fits, result
    return app


def open_from_menu(page):
    page.locator("#menubar").get_by_text("Garmin", exact=True).click()
    page.get_by_text("Sync…").click()
    return page.locator(".dialog")


def open_from_model(page):
    page.get_by_role("tab", name="Data and Modeling", exact=True).click()
    page.get_by_role("button", name="Sync Garmin…").click()
    return page.locator(".dialog")


def no_key_anywhere(page, *keys):
    page.wait_for_timeout(200)
    assert page.seen and not any(k in text for text in page.seen for k in keys)


def test_menu_asks_for_a_key_before_any_sync(garmin):
    dlg = open_from_menu(garmin)
    expect(dlg).to_contain_text("This profile has no Garmin key yet")
    expect(dlg.get_by_role("link", name="Garmin Connect > Settings > Personal API token")).to_have_attribute(
        "href", A.GARMIN_KEY_PAGE
    )
    expect(dlg).to_contain_text(".config/garmin/connect-personal-api-key")
    dlg.get_by_role("button", name="Save and sync").click()
    expect(dlg.locator(".error-text")).to_have_text("Paste a key first.")
    assert garmin.started == []
    dlg.get_by_role("button", name="Cancel").click()
    expect(dlg).to_have_count(0)
    assert garmin.started == [] and not A.has_garmin_key(garmin.data, "me")

    dlg = open_from_menu(garmin)
    dlg.get_by_label("Personal API key").fill(KEY)
    dlg.get_by_role("button", name="Save and sync").click()
    box = garmin.locator(".dialog .message-text", has_text=SUMMARY)
    expect(box).to_be_visible()  # the summary once the job has finished
    expect(garmin.locator("#status-msg")).to_have_text(SUMMARY)
    assert len(garmin.started) == 1 and A.garmin_key(garmin.data, "me") == KEY
    no_key_anywhere(garmin, KEY)


def test_use_this_computers_key(garmin):
    dlg = open_from_menu(garmin)
    dlg.get_by_role("button", name="Use this computer’s key").click()
    expect(garmin.locator(".dialog .message-text", has_text=SUMMARY)).to_be_visible()
    assert len(garmin.started) == 1 and A.garmin_key(garmin.data, "me") == LOCAL
    no_key_anywhere(garmin, LOCAL)


def test_model_tab_replaces_and_removes_the_stored_key(garmin):
    A.set_garmin_key(garmin.data, "me", KEY)
    dlg = open_from_model(garmin)
    expect(dlg).to_contain_text("This profile has a Garmin key stored")
    expect(dlg.get_by_role("button", name="Use this computer’s key")).to_have_count(0)
    dlg.get_by_label("Personal API key").fill(KEY2)
    dlg.get_by_role("button", name="Sync", exact=True).click()
    expect(garmin.locator(".dialog .message-text", has_text=SUMMARY)).to_be_visible()
    assert len(garmin.started) == 1 and A.garmin_key(garmin.data, "me") == KEY2
    garmin.locator(".dialog").get_by_role("button", name="OK").click()

    dlg = open_from_model(garmin)
    dlg.get_by_role("button", name="Remove key").click()
    garmin.locator(".dialog", has_text="Remove the Garmin key").get_by_role("button", name="Remove").click()
    expect(garmin.locator(".dialog")).to_have_count(0)
    assert not A.has_garmin_key(garmin.data, "me") and len(garmin.started) == 1

    dlg = open_from_model(garmin)
    expect(dlg).to_contain_text("This profile has no Garmin key yet")
    dlg.get_by_role("button", name="Cancel").click()
    assert len(garmin.started) == 1
    no_key_anywhere(garmin, KEY, KEY2)


def test_how_far_back(garmin):
    A.set_garmin_key(garmin.data, "me", KEY)
    dlg = open_from_menu(garmin)
    expect(dlg.locator("fieldset")).to_contain_text("How far back")
    expect(dlg).to_contain_text("about a second apiece")
    expect(dlg).to_contain_text("Stop keeps what has arrived")
    expect(dlg.get_by_label("New since my latest activity")).to_be_checked()
    dlg.get_by_role("button", name="Sync", exact=True).click()
    expect(garmin.locator(".dialog .message-text", has_text=SUMMARY)).to_be_visible()
    garmin.locator(".dialog").get_by_role("button", name="OK").click()
    assert [b["params"] for b in garmin.started] == [{}]  # the job's default: new since the latest activity

    dlg = open_from_menu(garmin)
    dlg.locator("label", has_text="Since a date").click()
    dlg.get_by_role("button", name="Sync", exact=True).click()
    expect(dlg.locator(".error-text")).to_have_text("Choose a start date.")
    dlg.get_by_label("Start date").fill("2025-01-01")
    dlg.get_by_role("button", name="Sync", exact=True).click()
    expect(garmin.locator(".dialog")).to_have_count(0)
    assert garmin.started[-1]["params"] == {"since": "2025-01-01"}

    dlg = open_from_model(garmin)
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    dlg.get_by_label("Start date").fill(tomorrow)  # typing a date chooses "Since a date"
    expect(dlg.get_by_label("Since a date")).to_be_checked()
    dlg.get_by_role("button", name="Sync", exact=True).click()
    expect(dlg.locator(".error-text")).to_have_text("The start date is in the future.")
    dlg.locator("label", has_text="Everything").click()
    dlg.get_by_role("button", name="Sync", exact=True).click()
    expect(garmin.locator(".dialog")).to_have_count(0)
    assert [b["params"] for b in garmin.started] == [{}, {"since": "2025-01-01"}, {"since": "all"}]
    no_key_anywhere(garmin, KEY)


FIRST_NOTE = (
    "Your activities are in. Fit the heart-rate model in Data and Modeling to get your own grade adjustment and "
    "fitness metrics."
)
MANY_NOTE = (
    "12 new runs in the last 90 days: refit your model in Data and Modeling to bring your grade adjustment and "
    "metrics up to date."
)


def sync_now(page):
    A.set_garmin_key(page.data, "me", KEY)
    open_from_menu(page).get_by_role("button", name="Sync", exact=True).click()
    return page.locator(".dialog", has_text=page.result["summary"])


def test_first_sync_points_to_data_and_modeling(garmin):
    first = "Downloaded 212 runs and 40 virtual rides, dated 2025-01-04 to 2026-12-04; 0 already in the library."
    garmin.result.update(summary=first, n_new=252, fit_note=FIRST_NOTE, library_was_empty=True)
    box = sync_now(garmin)
    expect(box).to_contain_text(FIRST_NOTE)
    box.get_by_role("button", name="Open Data and Modeling").click()
    expect(garmin.locator(".dialog")).to_have_count(0)
    expect(garmin.get_by_role("tab", name="Data and Modeling", exact=True)).to_have_attribute("aria-selected", "true")
    garmin.get_by_role("button", name="Sync Garmin…").wait_for()


def test_many_recent_with_a_refit_offer_is_one_message(garmin):
    garmin.result.update(fit_note=MANY_NOTE, n_new=12, refit={"run": {"start_from": "f1", "n_boot": 0}})
    garmin.get_by_role("tab", name="Data and Modeling", exact=True).click()  # its own refit offer would listen too
    garmin.get_by_role("button", name="Sync Garmin…").wait_for()
    garmin.get_by_role("tab", name="Routes and Planning", exact=True).click()
    box = sync_now(garmin)
    expect(box).to_contain_text(MANY_NOTE)
    expect(box).to_contain_text("Refit the newest window of the current run fit")
    garmin.wait_for_timeout(1500)  # long enough for a second message to arrive, were there one
    expect(garmin.locator(".dialog")).to_have_count(1)
    assert [b.inner_text() for b in box.locator(".dialog-buttons button").all()] == [
        "Refit", "Open Data and Modeling", "Not now",
    ]  # fmt: skip
    box.get_by_role("button", name="Refit").click()
    expect(garmin.locator(".dialog")).to_have_count(0)
    assert garmin.fits == [{"kind": "fit", "params": {"start_from": "f1", "n_boot": 0}}]
    expect(garmin.get_by_role("tab", name="Data and Modeling", exact=True)).to_have_attribute("aria-selected", "true")


def test_a_ticked_fit_is_offered_the_new_sessions(garmin):
    request = {"start_from": "f1", "replaces": "f1", "ids": ["1", "2", "9"]}
    garmin.result.update(refit={"run": request}, grow={"run": "Cold Spring"})
    box = sync_now(garmin)
    expect(box).to_contain_text("Add the new sessions to “Cold Spring”?")
    expect(box).not_to_contain_text("Refit the newest window")
    assert [b.inner_text() for b in box.locator(".dialog-buttons button").all()] == ["Add", "Not now"]
    box.get_by_role("button", name="Add").click()
    expect(garmin.locator(".dialog")).to_have_count(0)
    assert garmin.fits == [{"kind": "fit", "params": request}]


def test_no_note_no_button(garmin):
    box = sync_now(garmin)
    expect(box).to_be_visible()
    expect(box.get_by_role("button", name="Open Data and Modeling")).to_have_count(0)
    box.get_by_role("button", name="OK").click()
    expect(garmin.locator(".dialog")).to_have_count(0)
