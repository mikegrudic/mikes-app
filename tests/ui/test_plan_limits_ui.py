"""Plan panel: limit rows and aid-station stops, drawn from the API's answer and saved with the plan settings."""

from pathlib import Path

import httpx
from playwright.sync_api import expect

ESC = Path(__file__).parent.parent / "data" / "Escarpment_Race.gpx"


def aid_route(tmp_path):
    p = tmp_path / "Escarpment_Race.gpx"
    p.write_bytes(ESC.read_bytes().replace(b"<name>Dutcher Notch</name>", b"<name>AS 3 Dutcher Notch</name>"))
    return p


def setup(app, import_route, tmp_path):
    import_route(aid_route(tmp_path))
    app.locator(".plan-metric").first.wait_for()
    return httpx.get(app.base + "/api/p/me/routes").json()["routes"][0]["id"]


def metric(app, key):
    return app.locator(f".plan-metric[data-key={key}] .plan-metric-value")


def test_limit_rows_add_bind_save_and_remove(app, import_route, tmp_path):
    rid = setup(app, import_route, tmp_path)
    time_in = app.locator("input.plan-target[name=time]")
    time_in.fill("6:00:00")
    time_in.press("Enter")
    expect(metric(app, "time")).to_have_text("6:00:00")

    app.get_by_role("button", name="Add limit").click()
    row = app.locator(".plan-limit").first
    row.locator("select[name=limit-kind]").select_option("vspeed:max_descent")
    expect(row.locator(".plan-unit")).to_have_text("ft/h")
    row.locator("input[name=limit-value]").fill("1500")
    row.locator("input[name=limit-value]").press("Enter")
    expect(metric(app, "limited")).to_contain_text("held back")
    expect(metric(app, "time")).to_have_text("6:00:00")  # the target's time is kept
    expect(app.locator(".strip[data-strip=pace] .plan-key.ribbon")).to_have_text("held back by a limit")
    saved = httpx.get(f"{app.base}/api/p/me/routes/{rid}/plan/settings").json()["settings"]
    assert saved["limits"] == [{"quantity": "vspeed", "bound": "max_descent", "text": "1500"}]

    # after a reload, the route's saved limits come back
    app.reload()
    app.locator("#route-list tbody tr").first.click()
    app.locator(".plan-metric").first.wait_for()
    expect(app.locator(".plan-limit input[name=limit-value]")).to_have_value("1500")
    expect(metric(app, "limited")).to_contain_text("held back")

    app.get_by_role("button", name="Remove").click()
    expect(app.locator(".plan-limit")).to_have_count(0)
    expect(metric(app, "limited")).to_have_count(0)


def test_aid_station_stops(app, import_route, tmp_path):
    setup(app, import_route, tmp_path)
    expect(app.locator(".plan-aid-note")).to_contain_text("1 aid station")
    expect(app.locator(".waypoint.aid .waypoint-label")).to_have_text("AS 3 Dutcher Notch")
    stop = app.locator("input[name=aid_stop_min]")
    stop.fill("10")
    stop.press("Enter")
    expect(metric(app, "stops")).to_have_text("1 × 10:00")
    expect(app.locator(".plan-metric[data-key=pace] .plan-metric-label")).to_have_text("Average pace (moving)")
    aid = app.locator(".plan-splits-table tr.split-aid")
    expect(aid).to_have_count(1)
    expect(app.locator(".plan-splits-table th[data-key=stop]")).to_have_count(1)
    expect(aid.locator("td").nth(-2)).to_have_text("10:00")
