"""The map keeps the user's view across a units change, a page reload or the Plan panel's own Units control."""

from pathlib import Path

import httpx
from playwright.sync_api import expect

ESC = Path(__file__).parent.parent / "data" / "Escarpment_Race.gpx"

# Centre and zoom go through localStorage as JSON, which round-trips doubles exactly; this allows only for the map's
# own floating-point arithmetic when it rebuilds its transform from them.
TOL = 1e-9
VIEW = {"center": [-74.0712345, 42.1987654], "zoom": 12.3456}


def map_ready(page):
    page.wait_for_function("window.mikesApp?.map?.loaded && window.mikesApp.route != null")


def view(page):
    return page.evaluate(
        "(() => { const m = window.mikesApp.map.map, c = m.getCenter(); return [c.lng, c.lat, m.getZoom()]; })()"
    )


def move_map(page):
    page.evaluate(f"window.mikesApp.map.map.jumpTo({VIEW})".replace("'", '"'))
    v = view(page)
    assert (
        abs(v[0] - VIEW["center"][0]) < TOL and abs(v[1] - VIEW["center"][1]) < TOL and abs(v[2] - VIEW["zoom"]) < TOL
    )
    return v


def assert_view(page, want):
    got = view(page)
    assert all(abs(a - b) < TOL for a, b in zip(got, want)), (got, want)


def test_metric_units_keep_the_map_view(app, import_route):
    import_route(ESC)
    map_ready(app)
    want = move_map(app)
    app.locator(".menu-title", has_text="View").dispatch_event("pointerdown")
    with app.expect_navigation():
        app.locator(".popup-menu li", has_text="Metric units").click()
    app.wait_for_selector("#route-list tbody tr:not(.empty)")
    expect(app.locator("#route-list tbody tr").first).to_contain_text("km")
    map_ready(app)
    app.wait_for_timeout(300)  # let any late fit or resize land before measuring
    assert_view(app, want)


def test_plan_units_keep_the_map_view(app, import_route):
    import_route(ESC)
    app.locator(".plan-metric").first.wait_for()
    map_ready(app)
    want = move_map(app)
    app.locator("#route-plan select[name=units]").select_option("metric")
    expect(app.locator(".plan-metric[data-key=distance] .plan-metric-value")).to_contain_text("km")
    app.wait_for_timeout(300)
    assert_view(app, want)


def test_fit_button_still_fits(app, import_route):
    import_route(ESC)
    map_ready(app)
    move_map(app)
    app.locator(".map-toolbar button", has_text="Fit").click()
    assert abs(view(app)[2] - VIEW["zoom"]) > 0.1


def switch_profile(page, name):
    page.locator(".menu-title", has_text="Profile").dispatch_event("pointerdown")
    with page.expect_navigation():
        page.locator(".popup-menu").get_by_role("menuitem", name=name, exact=True).click()
    page.wait_for_selector("#route-list")


def test_each_profile_keeps_its_own_map_view(app, import_route):
    other = httpx.post(app.base + "/api/profiles", json={"name": "Other"}).json()
    me = next(p for p in httpx.get(app.base + "/api/meta").json()["profiles"] if p["id"] != other["id"])
    app.reload()
    import_route(ESC)
    map_ready(app)
    want = move_map(app)
    switch_profile(app, "Other")
    app.wait_for_function("window.mikesApp?.map?.loaded")
    assert abs(view(app)[2] - VIEW["zoom"]) > 0.1  # a profile with no routes does not inherit the view
    switch_profile(app, me["name"])
    map_ready(app)
    app.wait_for_timeout(300)
    assert_view(app, want)
