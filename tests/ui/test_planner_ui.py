"""Plan panel smoke tests: the real server and browser, map tiles stubbed."""

import re
from pathlib import Path

import httpx
import numpy as np
from playwright.sync_api import expect

from mikes_app.core.curves import GradeCurve

ESC = Path(__file__).parent.parent / "data" / "Escarpment_Race.gpx"


def splits_text(page):
    return page.locator(".plan-splits-table tbody").inner_text()


def setup(app, import_route):
    import_route(ESC)
    app.locator(".plan-metric").first.wait_for()
    rid = httpx.get(app.base + "/api/p/me/routes").json()["routes"][0]["id"]
    return rid


def test_metrics_match_the_api(app, import_route):
    rid = setup(app, import_route)
    expected = httpx.post(f"{app.base}/api/p/me/routes/{rid}/plan", json={}).json()
    for m in expected["metrics"]:
        expect(app.locator(f".plan-metric[data-key={m['key']}] .plan-metric-value")).to_have_text(m["str"])
    expect(app.locator("input.plan-target[name=time]")).to_have_value(expected["targets"]["time"]["text"])
    assert app.locator(".plan-splits-table tbody tr").count() == len(expected["splits"]["rows"])


def test_targets_drive_the_plan(app, import_route):
    setup(app, import_route)
    before = splits_text(app)
    time_in = app.locator("input.plan-target[name=time]")
    time_in.fill("6:00:00")
    time_in.press("Enter")
    expect(app.locator(".plan-metric[data-key=time] .plan-metric-value")).to_have_text("6:00:00")
    assert splits_text(app) != before

    gap_in = app.locator("input.plan-target[name=gap]")
    gap_in.fill("12:00")
    gap_in.press("Enter")
    expect(time_in).not_to_have_value("6:00:00")
    expect(app.locator(".plan-metric[data-key=gap] .plan-metric-value")).to_have_text("12:00 /mi")
    assert app.locator(".plan-error").inner_text() == ""


def test_profile_pointer_moves_map_marker(app, import_route):
    setup(app, import_route)
    over = app.locator("#route-profile .u-over")
    box = over.bounding_box()
    app.mouse.move(box["x"] + box["width"] * 0.2, box["y"] + box["height"] / 2)
    marker = app.locator(".map-cursor")
    expect(marker).to_have_count(1)
    first = marker.evaluate("e => e.closest('.maplibregl-marker').style.transform")
    app.mouse.move(box["x"] + box["width"] * 0.8, box["y"] + box["height"] / 2)
    app.wait_for_function(
        "t => document.querySelector('.map-cursor').closest('.maplibregl-marker').style.transform !== t", arg=first
    )


def test_curve_with_draws_gives_intervals(app, import_route, tmp_path):
    setup(app, import_route)
    assert "(" not in splits_text(app)
    g = np.arange(-20.0, 21.0)
    f = 1.0 + 0.035 * g + 0.0015 * g**2
    rng = np.random.default_rng(3)
    draws = f * (1.0 + np.outer(rng.normal(0, 0.03, 200), g / 20.0) + rng.normal(0, 0.01, (200, 1)))
    GradeCurve(grade=g, f=f, draws=draws, meta={"name": "Bootstrapped"}).save(tmp_path / "boot.dat")

    app.get_by_role("button", name="Import…").nth(1).click()  # the first is the route list's
    app.locator('.modal-layer input[type="file"]').set_input_files(str(tmp_path / "boot.dat"))
    app.locator(".modal-layer").get_by_role("button", name="Import", exact=True).click()
    expect(app.locator(".plan-curve")).to_have_value(
        httpx.get(app.base + "/api/p/me/curves").json()["curves"][-1]["id"]
    )
    expect(app.locator(".plan-splits-head")).to_contain_text("grade-adjustment uncertainty only")
    expect(app.locator(".plan-splits-table tbody tr").nth(3)).to_contain_text("(")
    # The time drives, so the average GAP it requires gets the interval.
    expect(app.locator(".plan-ci").nth(0)).to_be_empty()
    expect(app.locator(".plan-ci").nth(1)).to_have_text(re.compile(r"^\(\d+:\d\d–\d+:\d\d\)$"))


def test_course_download(app, import_route):
    setup(app, import_route)
    with app.expect_download() as dl:
        app.get_by_role("button", name="Download course (.fit)").click()
    data = Path(dl.value.path()).read_bytes()
    assert dl.value.suggested_filename.endswith(".fit")
    assert data[0] == 14 and data[8:12] == b".FIT" and len(data) > 1000


def test_stale_saved_settings_fall_back(page, app_url):
    # Not the `app` fixture: the stale request's 404 is expected and the browser logs it as a console error.
    page.route(re.compile(r"^https?://(?!127\.0\.0\.1)"), lambda r: r.abort())
    r = httpx.post(app_url + "/api/p/me/routes", files={"file": (ESC.name, ESC.read_bytes())})
    rid = r.json()["id"]
    stale = {"curve": "20000101-000000-000000", "target": {"field": "time", "text": "7:00:00"}}
    assert httpx.put(f"{app_url}/api/p/me/routes/{rid}/plan/settings", json=stale).status_code == 200
    page.goto(app_url)
    expect(page.locator(".plan-error")).to_contain_text("showing the defaults")
    expect(page.locator(".plan-metric[data-key=time] .plan-metric-value")).not_to_have_text("7:00:00")
    expect(page.locator(".plan-curve")).to_have_value("")  # the default: without a run fit, the current road one
    expect(page.locator(".plan-curve option:checked")).to_have_text("Current road (Strava)")


def test_selecting_a_route_again_mid_plan_keeps_its_saved_settings(page, app_url):
    page.route(re.compile(r"^https?://(?!127\.0\.0\.1)"), lambda r: r.abort())
    rid = httpx.post(app_url + "/api/p/me/routes", files={"file": (ESC.name, ESC.read_bytes())}).json()["id"]
    saved = {"target": {"field": "time", "text": "7:00:00"}}
    assert httpx.put(f"{app_url}/api/p/me/routes/{rid}/plan/settings", json=saved).status_code == 200
    held = []  # the first two plan requests wait: the first answer then arrives while the second is pending

    def first_two_wait(route):
        if len(held) < 2:
            held.append(route)
        else:
            route.continue_()

    def wait_for(n):
        for _ in range(200):
            if len(held) >= n:
                return
            page.wait_for_timeout(50)
        raise AssertionError(f"{n} plan requests expected, {len(held)} made")

    page.route(f"**/api/p/me/routes/{rid}/plan", first_two_wait)
    page.goto(app_url)
    wait_for(1)
    page.locator("#route-list tbody tr", has_text="Escarpment").click()  # the same route, selected again
    wait_for(2)
    with page.expect_response(lambda r: r.url.endswith(f"/routes/{rid}/plan")):
        held[0].continue_()  # superseded
    page.wait_for_timeout(1000)  # a fallback to the defaults would be planned and saved now
    held[1].continue_()
    time_value = page.locator(".plan-metric[data-key=time] .plan-metric-value")
    expect(time_value).to_have_text("7:00:00")
    page.wait_for_timeout(500)
    assert httpx.get(f"{app_url}/api/p/me/routes/{rid}/plan/settings").json()["settings"]["target"] == saved["target"]


def test_curves_dialog_lists_and_sets_current(app, import_route, tmp_path):
    setup(app, import_route)
    app.get_by_role("tab", name="Vertmaxxer", exact=True).click()
    road = app.locator("#route-find select[aria-label='Road grade adjustment'] option").first
    expect(road).to_have_text("Current (Strava)")
    app.get_by_role("tab", name="Pacing Plan", exact=True).click()
    table = tmp_path / "hill_table.dat"
    table.write_text("-10 0.8\n0 1.0\n10 1.3\n")
    r = httpx.post(
        app.base + "/api/p/me/curves", files={"file": (table.name, table.read_bytes())}, data={"surface": "road"}
    )
    cid = r.json()["id"]

    app.get_by_role("button", name="Manage…").click()
    rows = app.locator(".plan-curves tbody tr")
    expect(rows).to_have_count(4)
    assert [rows.nth(i).locator("td").first.inner_text() for i in range(4)] == [
        "Strava",
        "Minetti 2002",
        "Garmin",
        "hill_table",
    ]
    expect(rows.first).to_contain_text("road, trail")
    rows.first.click()
    expect(app.locator(".dialog").get_by_role("button", name="Delete", exact=True)).to_be_disabled()  # built in
    rows.nth(3).click()
    app.get_by_role("button", name="Set as current road").click()
    expect(rows.nth(3)).to_contain_text("road")
    expect(rows.first).not_to_contain_text("road")
    assert httpx.get(app.base + "/api/p/me/curves").json()["current"] == {"road": cid, "trail": "strava"}
    app.locator(".dialog-buttons button").click()
    # both panels follow without a reload
    expect(app.locator(f".plan-curve option[value='{cid}']")).to_have_text("hill_table · current road")
    expect(road).to_have_text("Current (hill_table)")

    app.get_by_role("button", name="Manage…").click()
    rows.nth(3).click()
    app.locator(".dialog").get_by_role("button", name="Delete", exact=True).click()
    app.locator(".dialog .message-text").filter(has_text="hill_table").wait_for()
    app.get_by_role("button", name="OK").click()
    expect(rows).to_have_count(3)
    assert httpx.get(app.base + "/api/p/me/curves").json()["current"]["road"] == "strava"


def test_delete_unused_grade_adjustments(app, import_route, tmp_path):
    """Delete unused… offers the stored curves that are not current and no search used, fitted ones ticked."""
    from mikes_app.store import curves as curve_store
    from mikes_app.store import routes as R

    root = tmp_path / "data"
    base = GradeCurve.load("strava")
    fitted = curve_store.add_curve(root, "me", base, "Old fit", "fitted", "road")["id"]
    imported = curve_store.add_curve(root, "me", base, "My table", "imported", "road")["id"]
    searched = curve_store.add_curve(root, "me", base, "Searched with", "fitted", "trail")["id"]
    meta = {"search": {"curves": {"road": "strava", "trail": searched}}}
    R.add_route(root, "me", ESC.read_bytes(), source="finder", metadata=meta)
    setup(app, import_route)
    app.get_by_role("button", name="Manage…").click()
    expect(app.locator(".plan-curves tbody tr", has_text="Searched with")).to_contain_text("1 search")
    app.get_by_role("button", name="Delete unused…").click()
    unused = app.locator(".plan-unused")
    expect(unused.locator("label")).to_have_count(2)
    expect(unused.locator(f"#unused-{fitted}")).to_be_checked()
    expect(unused.locator(f"#unused-{imported}")).not_to_be_checked()
    app.get_by_role("button", name="Delete ticked").click()
    expect(app.locator(".plan-curves tbody tr", has_text="Old fit")).to_have_count(0)
    ids = [c["id"] for c in httpx.get(app.base + "/api/p/me/curves").json()["curves"]]
    assert fitted not in ids and imported in ids and searched in ids


GAP_Y = "el => JSON.stringify(el.chart.u.data[1])"


def test_bias_moves_the_gap_strip_not_the_flat_equivalent(app, import_route):
    setup(app, import_route)
    time_in = app.locator("input.plan-target[name=time]")
    time_in.fill("6:00:00")
    time_in.press("Enter")
    expect(app.locator(".plan-metric[data-key=time] .plan-metric-value")).to_have_text("6:00:00")
    app.locator("#route-show").get_by_text("GAP", exact=True).click()  # 98.css hides the checkbox: click its label
    gap_plot = app.locator("[data-strip=gap] .plan-strip-plot")
    gap_plot.locator("canvas").wait_for()
    before = gap_plot.evaluate(GAP_Y)
    flat = app.locator(".plan-metric[data-key=flat] .plan-metric-value").inner_text()
    avg_gap = app.locator(".plan-metric[data-key=gap] .plan-metric-value").inner_text()

    slider = app.locator("input[name=bias]")
    assert "climbs and descents" in slider.locator("xpath=..").get_attribute("title")
    slider.evaluate(
        "el => { el.value = '0.02'; el.dispatchEvent(new Event('input')); el.dispatchEvent(new Event('change')); }"
    )
    app.wait_for_function(
        "b => { const el = document.querySelector('[data-strip=gap] .plan-strip-plot');"
        " return el && el.chart && JSON.stringify(el.chart.u.data[1]) !== b; }",
        arg=before,
    )
    expect(app.locator(".plan-slider-val").first).to_have_text("+0.020")
    expect(app.locator(".plan-metric[data-key=flat] .plan-metric-value")).to_have_text(flat)
    expect(app.locator(".plan-metric[data-key=gap] .plan-metric-value")).to_have_text(avg_gap)
    expect(app.locator(".plan-metric[data-key=time] .plan-metric-value")).to_have_text("6:00:00")
    assert "bias" in app.locator(".plan-metric[data-key=flat]").get_attribute("title")


def test_road_and_trail_say_when_unknown_and_can_be_set(app, import_route):
    setup(app, import_route)  # no map data in tests, so the route is not labelled
    note = app.locator(".plan-surface-note")
    expect(note).to_have_class(re.compile("plan-unknown"))
    expect(note).to_contain_text("Not known:")
    app.locator("select.plan-surface").select_option("trail")
    expect(note).to_have_text("All trail, as set here: the route's own road and trail are not used.")
    expect(note).not_to_have_class(re.compile("plan-unknown"))
