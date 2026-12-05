"""Place names in the Model tab: the library's column, the Sessions table and the Activity box, and Garmin > Look up
places… with its first-time confirmation. The server's Nominatim is a fake on a local port, so the real lookup job
runs and nothing leaves this machine; the made-up starts are at public landmarks."""

import importlib.util
import json
import os
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
from conftest import serve
from playwright.sync_api import expect

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)
fx = mu.fx
_spec = importlib.util.spec_from_file_location("places_api", TESTS / "server" / "test_places_api.py")
pt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pt)

LONG = {
    "display_name": "Llanfairpwllgwyngyll, Isle of Anglesey, Wales, LL61 5UJ, United Kingdom",
    "address": {"village": "Llanfairpwllgwyngyll", "county": "Isle of Anglesey", "state": "Wales",
                "country": "United Kingdom", "country_code": "gb"},
}  # fmt: skip
# (id, day, start, the fake's answer for its cell); the first four are fitted
RUNS = [("1000", 0, (44.59049, -104.71463), pt.HAMLET), ("1001", 2, (40.68925, -74.04451), pt.CITY_SUBURB),
        ("1002", 4, (53.22290, -4.20010), LONG), ("1003", 6, None, None), ("1004", 8, (48.85837, 2.29448), pt.ABROAD)]  # fmt: skip
ANSWERS = {pt.P.cell(*ll): a for _, _, ll, a in RUNS if ll}


class FakeNominatim(ThreadingHTTPServer):
    def __init__(self):
        self.requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(h):
                u = urlsplit(h.path)
                self.requests.append((u.path, u.query, dict(h.headers)))
                q = dict(parse_qsl(u.query))
                body = json.dumps(ANSWERS.get(f"{q.get('lat')},{q.get('lon')}", pt.NOTHING)).encode()
                h.send_response(200)
                h.send_header("Content-Type", "application/json")
                h.end_headers()
                h.wfile.write(body)

            def log_message(h, *a):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"


@pytest.fixture
def nominatim():
    srv = FakeNominatim()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def app_url(tmp_path, nominatim):
    yield from serve(tmp_path, {**os.environ, "MIKES_APP_NOMINATIM": nominatim.url})


def seed(root):
    files = [(f"{a}_ACTIVITY.fit", fx.synth_run(k, fx.T0 + timedelta(days=d), start_ll=ll))
             for k, (a, d, ll, _) in enumerate(RUNS)]  # fmt: skip
    assert not fx.A.add_files(root, "me", files)["skipped"]
    params = {"ids": [r[0] for r in RUNS[:4]], "slow": False, "n_boot": 0, "window": {"kind": "single"}}
    from mikes_app.jobs.kinds import fit as fit_kind

    fit_kind.run(mu.Ctx(root, params))


@pytest.fixture
def model(app, tmp_path):
    seed(tmp_path / "data")
    app.data = tmp_path / "data"
    return app


def open_model(page):
    page.get_by_role("tab", name="Data and Modeling", exact=True).click()
    page.locator(".m-left tbody tr:not(.empty)").first.wait_for()


def lib_row(page, day):
    return page.locator(".m-left tbody tr", has_text=(fx.T0 + timedelta(days=day)).strftime("%Y-%m-%d"))


def place_cell(page, day, where=".m-left"):
    return page.locator(f"{where} tbody tr", has_text=(fx.T0 + timedelta(days=day)).strftime("%Y-%m-%d")).locator(
        "td.m-placecol" if where == ".m-left" else "td.m-perfplace"
    )


def look_up(page):
    page.locator("#menubar").get_by_text("Garmin", exact=True).click()
    page.get_by_role("menuitem", name="Look up places…").click()


def truncated(cell):
    return cell.locator(".m-place").evaluate("e => e.scrollWidth > e.clientWidth")


def test_first_lookup_asks_once_then_fills_the_column(model, nominatim):
    model.set_viewport_size({"width": 1500, "height": 700})
    open_model(model)
    expect(model.locator(".m-left thead th.m-placecol")).to_have_text("Place")
    expect(model.locator(".m-left thead th").nth(5)).to_have_text("Src")  # Place follows Src
    assert "not looked up yet" in place_cell(model, 0).get_attribute("title")
    # the confirmation says what is sent and to whom; Cancel sends nothing
    look_up(model)
    dialog = model.locator(".dialog")
    expect(dialog).to_contain_text("rounded to about 100 m")
    expect(dialog).to_contain_text("OpenStreetMap Nominatim (nominatim.openstreetmap.org)")
    dialog.get_by_role("button", name="Cancel").click()
    model.wait_for_timeout(500)
    assert nominatim.requests == []
    look_up(model)
    model.locator(".dialog").get_by_role("button", name="Look up").click()
    expect(place_cell(model, 0)).to_have_text("Devils Tower, WY", timeout=30_000)
    # one request per start cell, carrying the rounded pair and the fixed parameters only
    want = {f"lat={c.split(',')[0]}&lon={c.split(',')[1]}&format=jsonv2&zoom=14&accept-language=en" for c in ANSWERS}
    assert {q for _, q, _ in nominatim.requests} == want and len(nominatim.requests) == len(want)
    assert {p for p, _, _ in nominatim.requests} == {"/reverse"}
    # the column: the short label, cut with an ellipsis where long, the full name in the tooltip
    expect(place_cell(model, 2)).to_have_text("New York, NY")
    expect(place_cell(model, 8)).to_have_text("Paris, France")
    long = place_cell(model, 4)
    expect(long).to_have_text("Llanfairpwllgwyngyll, United Kingdom")
    assert truncated(long) and long.get_attribute("title") == LONG["display_name"]
    assert place_cell(model, 0).get_attribute("title") == pt.HAMLET["display_name"]
    expect(place_cell(model, 6)).to_have_text("")  # no GPS
    assert "no GPS position" in place_cell(model, 6).get_attribute("title")
    assert pt.HAMLET["display_name"] in lib_row(model, 0).locator("td").nth(1).get_attribute("title")  # Date
    table, column = model.locator(".m-left .m-table table").bounding_box(), model.locator(".m-left").bounding_box()
    assert table["x"] + table["width"] <= column["x"] + column["width"] + 1
    # agreed once: no confirmation the second time
    look_up(model)
    expect(model.locator(".dialog")).to_contain_text("looked up already")
    model.locator(".dialog").get_by_role("button", name="OK").click()
    n = len(nominatim.requests)
    # an import now looks up its new start by itself
    path = model.data.parent / "2000_ACTIVITY.fit"
    path.write_bytes(fx.synth_run(9, fx.T0 + timedelta(days=12), start_ll=(44.59012, -104.71487)))  # same cell
    path2 = model.data.parent / "2001_ACTIVITY.fit"
    path2.write_bytes(fx.synth_run(8, fx.T0 + timedelta(days=14), start_ll=(36.05440, -112.14010)))
    model.get_by_role("button", name="Import FIT…").click()
    model.locator('.dialog input[type="file"]').set_input_files([str(path), str(path2)])
    model.locator(".dialog").get_by_role("button", name="Import", exact=True).click()
    model.locator(".dialog .message-text").filter(has_text="2 new activities.").wait_for()
    model.locator(".dialog-buttons button").last.click()
    expect(place_cell(model, 12)).to_have_text("Devils Tower, WY")  # its cell's answer is already known
    expect(place_cell(model, 14)).to_have_attribute("title", "OpenStreetMap has no named place near the start.",
                                                    timeout=30_000)  # fmt: skip
    assert len(nominatim.requests) == n + 1
    # so does a Garmin sync that brought something
    new = [("3000_ACTIVITY.fit", fx.synth_run(7, fx.T0 + timedelta(days=16), start_ll=(38.88947, -77.03524)))]
    assert not fx.A.add_files(model.data, "me", new)["skipped"]
    # what follows a sync's end (the sync job itself would need Garmin); started, not awaited
    model.evaluate(
        "() => { import('./js/places.js').then((m) => m.finished(window.mikesApp, {kind: 'garmin_sync', status: 'done'})); }"
    )
    expect(place_cell(model, 16)).to_have_attribute("title", "OpenStreetMap has no named place near the start.",
                                                    timeout=30_000)  # fmt: skip
    assert len(nominatim.requests) == n + 2


def test_sessions_table_and_activity_box(model, tmp_path):
    root = model.data
    for _, _, ll, a in RUNS:
        if ll:
            pt.P.save(root, "me", pt.P.cell(*ll), {"label": pt.G.place_label(a["address"]), "name": a["display_name"]})
    model.set_viewport_size({"width": 1100, "height": 700})
    open_model(model)
    shot = os.environ.get("PLACES_SCREENSHOT")  # a path: save the tab as it first shows
    if shot:
        model.screenshot(path=shot)
    # 1100 wide: no room in the library's column, so the place is in the Date tooltip only
    expect(model.locator(".m-left thead th.m-placecol")).to_be_hidden()
    assert pt.HAMLET["display_name"] in lib_row(model, 0).locator("td").nth(1).get_attribute("title")
    table, column = model.locator(".m-left .m-table table").bounding_box(), model.locator(".m-left").bounding_box()
    assert table["x"] + table["width"] <= column["x"] + column["width"] + 1
    model.get_by_role("tab", name="Sessions").click()
    expect(model.locator(".m-perf thead th.m-perfplace")).to_have_text("Place")
    cell = place_cell(model, 4, ".m-perf")
    expect(cell).to_have_text("Llanfairpwllgwyngyll, United Kingdom")
    assert truncated(cell) and cell.get_attribute("title") == LONG["display_name"]
    expect(place_cell(model, 2, ".m-perf")).to_have_text("New York, NY")
    perf = model.locator(".m-perf .table-scroll")
    assert perf.evaluate("e => e.scrollWidth <= e.clientWidth")  # the table still fits its pane
    # the Activity box: a Place row with the full name in its tooltip; none for a start without GPS
    model.locator(".m-perf tbody tr", has_text="2026-09-01").click()
    row = model.locator(".m-sessstats tr", has_text="Place")
    expect(row).to_contain_text("Devils Tower, WY")
    assert row.locator("th").first.inner_text() == "Place"
    assert model.locator(".m-sessstats th").first.inner_text() == "Place"
    assert row.get_attribute("title") == pt.HAMLET["display_name"]
    model.locator(".m-perf tbody tr", has_text="2026-09-07").click()
    model.locator(".m-sessstats th", has_text="Distance").wait_for()
    expect(model.locator(".m-sessstats th", has_text="Place")).to_have_count(0)


# --- the one-time question in the message that reports new activities ----------------------------------------------


def import_fit(page, *files):
    """Import (name, bytes) files through the Model tab's dialog; returns the message that reports them."""
    paths = []
    for name, data in files:
        paths.append(page.data.parent / name)
        paths[-1].write_bytes(data)
    page.get_by_role("button", name="Import FIT…").click()
    page.locator('.dialog input[type="file"]').set_input_files([str(p) for p in paths])
    page.locator(".dialog").get_by_role("button", name="Import", exact=True).click()
    msg = page.locator(".dialog", has_text="new activit")
    msg.wait_for()
    return msg


def consent(page):
    return json.loads((page.data / "profiles/me/profile.json").read_text()).get("place_lookup")


def gps_run(k, day):
    return fx.synth_run(k, fx.T0 + timedelta(days=day), start_ll=RUNS[k % 3][2])


QUESTION = "Name the towns your activities start in? This sends each activity’s start position, rounded to about 100 m"


def test_not_now_is_kept_and_the_menu_still_explains(model, nominatim):
    open_model(model)
    msg = import_fit(model, ("4000_ACTIVITY.fit", gps_run(0, 20)))
    ask = msg.locator(".message-ask")
    expect(ask).to_contain_text(QUESTION)
    expect(ask).to_contain_text("to OpenStreetMap (nominatim.openstreetmap.org), and nothing else.")
    ask.get_by_role("button", name="Not now").click()
    expect(ask).to_contain_text("Places will not be looked up")
    assert consent(model) is False
    msg.locator(".dialog-buttons button").last.click()
    # never asked again, even after a reload
    model.reload()
    open_model(model)
    msg = import_fit(model, ("4001_ACTIVITY.fit", gps_run(1, 21)))
    expect(msg.locator(".message-text")).to_contain_text("1 new activity.")
    expect(msg.locator(".message-ask")).to_have_count(0)
    msg.locator(".dialog-buttons button").last.click()
    # the menu item still explains before sending anything
    look_up(model)
    expect(model.locator(".dialog")).to_contain_text("rounded to about 100 m")
    model.locator(".dialog").get_by_role("button", name="Cancel").click()
    model.wait_for_timeout(300)
    assert nominatim.requests == [] and consent(model) is False


def test_look_up_agrees_and_starts_the_lookup(model, nominatim):
    open_model(model)
    msg = import_fit(model, ("4000_ACTIVITY.fit", gps_run(0, 20)))
    msg.locator(".message-ask").get_by_role("button", name="Look up").click()
    expect(msg.locator(".message-ask")).to_contain_text("Looking up places")
    msg.locator(".dialog-buttons button").last.click()
    expect(place_cell(model, 0)).to_have_attribute("title", pt.HAMLET["display_name"], timeout=30_000)
    assert consent(model) is True and len(nominatim.requests) == len(ANSWERS)


def test_closing_the_message_answers_nothing_and_virtual_rides_never_ask(model, nominatim):
    open_model(model)
    msg = import_fit(model, ("4100_ACTIVITY.fit", fx.synth_ride(3, fx.T0 + timedelta(days=20))))
    expect(msg.locator(".message-ask")).to_have_count(0)  # a virtual ride has no start
    msg.locator(".dialog-buttons button").last.click()
    msg = import_fit(model, ("4000_ACTIVITY.fit", gps_run(0, 21)))
    expect(msg.locator(".message-ask")).to_contain_text(QUESTION)
    model.keyboard.press("Escape")
    msg.wait_for(state="detached")
    assert consent(model) is None
    # not again in this page load; asked again after a reload
    msg = import_fit(model, ("4001_ACTIVITY.fit", gps_run(1, 22)))
    expect(msg.locator(".message-ask")).to_have_count(0)
    msg.locator(".dialog-buttons button").last.click()
    model.reload()
    open_model(model)
    msg = import_fit(model, ("4002_ACTIVITY.fit", gps_run(2, 23)))
    expect(msg.locator(".message-ask")).to_contain_text(QUESTION)
    msg.locator(".dialog-buttons button").last.click()
    assert consent(model) is None and nominatim.requests == []


def test_a_sync_asks_in_its_one_message_with_the_fitting_note(model, nominatim):
    from mikes_app.jobs.kinds import garmin_sync

    note = garmin_sync.fit_note(True, {"run": 5, "ride": 0}, {"run": 5})
    assert note
    result = {"summary": "Downloaded 5 runs, dated 2026-09-01 to 2026-09-09; 0 already in the library.",
              "fit_note": note, "ask_places": True, "refit": None, "forecasts": [], "n_new": 5}  # fmt: skip
    model.route("**/api/p/me/jobs/jsync/result", lambda r: r.fulfill(json=result))
    model.set_viewport_size({"width": 1100, "height": 700})
    open_model(model)
    # started, not awaited: it resolves only once its message is closed
    model.evaluate("() => { import('./js/garmin.js').then((m) => m.finished(window.mikesApp, "
                   "{id: 'jsync', kind: 'garmin_sync', status: 'done'})); }")  # fmt: skip
    msg = model.locator(".dialog")
    expect(msg.locator(".message-ask")).to_contain_text(QUESTION)
    expect(msg).to_have_count(1)  # one message: summary, fitting note and the question
    expect(msg.locator(".message-text")).to_contain_text(result["summary"])
    expect(msg.locator(".message-text")).to_contain_text(note)
    expect(msg.get_by_role("button", name="Open Data and Modeling")).to_be_visible()
    if shot := os.environ.get("PLACES_SYNC_SCREENSHOT"):
        model.screenshot(path=shot)
    msg.locator(".message-ask").get_by_role("button", name="Look up").click()
    expect(msg.locator(".message-ask")).to_contain_text("Looking up places")
    msg.get_by_role("button", name="OK").click()
    expect(place_cell(model, 0)).to_have_attribute("title", pt.HAMLET["display_name"], timeout=30_000)
    assert consent(model) is True
