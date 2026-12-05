"""Go to on the map toolbar, with /api/geocode answered by the page so no lookup leaves the machine."""

import json

from playwright.sync_api import expect

COORDS = {
    "results": [{"name": "42.31273, -74.18982", "lat": 42.31273, "lon": -74.18982, "bbox": None, "kind": "coordinates"}]
}
SEVERAL = {
    "results": [
        {
            "name": "Slide Mountain, Ulster County, New York, United States",
            "lat": 41.9992,
            "lon": -74.3859,
            "bbox": [41.99, -74.39, 42.01, -74.38],
            "kind": "place",
        },
        {
            "name": "Slide Mountain, Washoe County, Nevada, United States",
            "lat": 39.3127,
            "lon": -119.8838,
            "bbox": None,
            "kind": "place",
        },
    ]
}


def answer(page, body):
    queries = []

    def handle(route):
        queries.append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    page.route("**/api/geocode?*", handle)
    return queries


def view(page):
    return page.evaluate(
        "(() => { const m = window.mikesApp.map.map, c = m.getCenter(); return [c.lat, c.lng, m.getZoom()]; })()"
    )


def go_to(page, text):
    page.wait_for_function("window.mikesApp?.map?.loaded")
    page.locator(".map-toolbar button", has_text="Go to").click()
    expect(page.locator(".dialog")).to_contain_text("Search by OpenStreetMap Nominatim")
    page.locator(".dialog input").fill(text)
    page.locator(".dialog input").press("Enter")


def test_coordinates_move_the_map_and_drop_a_marker(app):
    queries = answer(app, COORDS)
    go_to(app, "42°18'46\"N 74°11'23\"W")
    expect(app.locator(".dialog")).to_have_count(0)
    assert "q=42%C2%B018" in queries[0]  # the text goes to the server as typed
    lat, lon, zoom = view(app)
    assert abs(lat - 42.31273) < 1e-6 and abs(lon + 74.18982) < 1e-6 and zoom == 14
    place = app.locator(".map-place")
    expect(place).to_have_count(1)
    expect(place).to_contain_text("42.31273, -74.18982")

    # a click on the marker removes it
    place.click()
    expect(place).to_have_count(0)

    # the map's context menu opens on the marker, for that point
    go_to(app, "42.31273, -74.18982")
    app.locator(".map-place-dot").click(button="right")
    menu = app.locator(".popup-menu")
    expect(menu).to_contain_text("Start a search here")
    expect(menu).to_contain_text("Copy 42.31273, -74.18982")
    app.keyboard.press("Escape")
    expect(menu).to_have_count(0)

    # the next Go to replaces the marker
    go_to(app, "42.31273, -74.18982")
    expect(place).to_have_count(1)


def test_several_places_are_listed_to_choose_from(app):
    answer(app, SEVERAL)
    go_to(app, "Slide Mountain")
    rows = app.locator(".goto-results tr")
    expect(rows).to_have_count(2)
    expect(app.locator(".goto-msg")).to_have_text("2 places match. Choose one:")
    before = view(app)
    rows.nth(1).click()
    expect(app.locator(".dialog")).to_have_count(0)
    lat, lon, zoom = view(app)
    assert (lat, lon, zoom) != tuple(before)
    assert abs(lat - 39.3127) < 1e-6 and abs(lon + 119.8838) < 1e-6 and zoom == 14
    expect(app.locator(".map-place")).to_contain_text("Washoe County")

    # one with a bounding box is fitted to it
    go_to(app, "Slide Mountain")
    rows.nth(0).click()
    b = app.evaluate("(() => window.mikesApp.map.map.getBounds().toArray())()")
    assert b[0][0] <= -74.39 and b[0][1] <= 41.99 and b[1][0] >= -74.38 and b[1][1] >= 42.01
    assert abs(view(app)[0] - 42.0) < 0.01


def test_no_places_found(app):
    answer(app, {"results": []})
    go_to(app, "Nowhere at all")
    expect(app.locator(".goto-msg")).to_have_text("No places found for “Nowhere at all”.")
    expect(app.locator(".dialog")).to_have_count(1)
    app.keyboard.press("Escape")
    expect(app.locator(".map-place")).to_have_count(0)
