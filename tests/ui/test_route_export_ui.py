"""Export: the selected route's files from the route list, or the File menu when the side column is folded away."""

import time
from pathlib import Path

import httpx
from playwright.sync_api import expect

from mikes_app.core.gpx import read_gpx

ESC = Path(__file__).parent.parent / "data" / "Escarpment_Race.gpx"
ITEMS = ["GPX", "GPX with plan times", "Course (.fit) for the watch"]
FILES = {
    "GPX": "Escarpment Race Route.gpx",
    "GPX with plan times": "Escarpment Race Route plan.gpx",
    "Course (.fit) for the watch": "Escarpment Race Route.fit",
}


def saved_target(app, rid, text):
    url = f"{app.base}/api/p/me/routes/{rid}/plan/settings"
    deadline = time.monotonic() + 10
    while ((httpx.get(url).json()["settings"] or {}).get("target") or {}).get("text") != text:
        assert time.monotonic() < deadline, "the plan settings were not saved"
        time.sleep(0.1)


def check(path, item):
    data = Path(path).read_bytes()
    if item == "Course (.fit) for the watch":
        assert data[8:12] == b".FIT"
        return
    track, _ = read_gpx(data)
    if item == "GPX":
        assert data == ESC.read_bytes()
    else:
        assert track.time[-1] - track.time[0] == 6 * 3600


def download(app, menu_item):
    with app.expect_download() as dl:
        menu_item.click()
    return dl.value


def test_export_from_any_side_tab_and_with_the_side_folded(app, import_route):
    button = app.locator("#route-list + .button-row .route-export")
    expect(button).to_be_disabled()  # no route yet

    import_route(ESC)
    expect(button).to_be_enabled()
    rid = httpx.get(app.base + "/api/p/me/routes").json()["routes"][0]["id"]
    app.locator(".plan-metric").first.wait_for()
    time_in = app.locator("input.plan-target[name=time]")
    time_in.fill("6:00:00")
    time_in.press("Enter")
    saved_target(app, rid, "6:00:00")

    app.get_by_role("tab", name="Vertmaxxer", exact=True).click()
    for item in ITEMS:
        button.click()
        menu = app.locator(".popup-menu li")
        expect(menu).to_have_text(ITEMS)
        d = download(app, app.locator(".popup-menu").get_by_text(item, exact=True))
        assert d.suggested_filename == FILES[item]
        check(d.path(), item)

    # Folded away, the list and its button go with the side column; the File menu has the same three.
    app.locator(".pane-handle[data-pane=side]").click()
    expect(button).to_be_hidden()
    for item in ITEMS:
        app.locator("#menubar").get_by_text("File", exact=True).click()
        expect(app.locator(".popup-menu li", has_text="Export route: ")).to_have_count(3)
        d = download(app, app.locator(".popup-menu").get_by_text(f"Export route: {item}", exact=True))
        assert d.suggested_filename == FILES[item]
        check(d.path(), item)


def test_the_button_row_fits_the_side_column(app, import_route):
    import_route(ESC)
    for width, height in ((1100, 700), (761, 600)):  # 761 px: the narrowest desktop layout
        app.set_viewport_size({"width": width, "height": height})
        row = app.locator("#route-list + .button-row")
        expect(row.locator(".route-export")).to_be_visible()
        tops = row.locator("button").evaluate_all("bs => bs.map((b) => Math.round(b.getBoundingClientRect().top))")
        assert len(set(tops)) == 1, (width, tops)  # one line
        right = row.locator(".route-export").evaluate("b => b.getBoundingClientRect().right")
        assert right <= app.locator(".side-col").evaluate("c => c.getBoundingClientRect().right")
