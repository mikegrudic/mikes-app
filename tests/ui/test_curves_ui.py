"""The grade-adjustment library opens without a route: from the Profile menu and the Vertmaxxer side tab."""

import httpx
from playwright.sync_api import expect

from mikes_app.core.curves import GradeCurve


def test_grade_adjustments_without_a_route(app, tmp_path):
    from mikes_app.store import curves as curve_store

    root = tmp_path / "data"
    old = curve_store.add_curve(root, "me", GradeCurve.load("strava"), "Old fit", "fitted", "road")["id"]
    app.reload()
    app.wait_for_selector("#route-list")
    app.locator("#menubar").get_by_text("Profile", exact=True).click()
    app.get_by_role("menuitem", name="Grade adjustments…").click()
    rows = app.locator(".plan-curves tbody tr")
    expect(rows).to_have_count(4)
    app.get_by_role("button", name="Delete unused…").click()
    expect(app.locator(f".plan-unused #unused-{old}")).to_be_checked()
    app.get_by_role("button", name="Delete ticked").click()
    expect(rows).to_have_count(3)
    assert old not in [c["id"] for c in httpx.get(app.base + "/api/p/me/curves").json()["curves"]]
    app.locator(".dialog-buttons").get_by_role("button", name="Close").click()

    app.get_by_role("tab", name="Vertmaxxer", exact=True).click()
    app.get_by_role("button", name="Grade adjustments…").click()
    expect(rows).to_have_count(3)
