"""The Pacing Plan's As recorded group, for a route recorded with times only, and the note naming where the target
came from: typed, or the default."""

import importlib.util
import os
import re
from pathlib import Path

import httpx
from playwright.sync_api import expect

TESTS = Path(__file__).resolve().parents[1]
ESC = TESTS / "data" / "Escarpment_Race.gpx"
TIMED = TESTS / "data" / "gpx_timed_outback.gpx"
_spec = importlib.util.spec_from_file_location("tap_ui", TESTS / "ui" / "test_tap_ui.py")
tap_ui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tap_ui)
SHOTS = os.environ.get("MIKES_APP_SHOTS")  # a folder to save screenshots in, when set
WORLD = "Even GAP · Default: twice the world-record time for the route's flat-equivalent distance"
RECORDED = "Even GAP · Default: the GPX's elapsed time (0:43:10)"


def cell(app, row, key):
    return app.locator(f".plan-recorded tr[data-key={row}] td[data-key={key}]")


def metric(app, key):
    return app.locator(f".plan-metric[data-key={key}] .plan-metric-value")


def seconds(pace):
    m, s = pace.split()[0].split(":")
    return int(m) * 60 + int(s)


def shot(app, name):
    if SHOTS:
        app.set_viewport_size({"width": 1200, "height": 800})
        app.wait_for_timeout(400)
        app.screenshot(path=str(Path(SHOTS) / name))


def test_as_recorded_and_the_targets_source(app, tmp_path):
    for path in (ESC, TIMED):
        httpx.post(app.base + "/api/p/me/routes", files={"file": (path.name, path.read_bytes())})
    app.reload()
    routes = app.locator("#route-list tbody tr")
    note = app.locator(".plan-driver")
    group = app.locator(".plan-recorded")

    routes.filter(has_text="Escarpment").click()
    expect(metric(app, "distance")).to_have_text("17.32 mi")
    expect(note).to_have_text(WORLD)
    expect(group).to_have_count(0)  # no times, nothing recorded
    shot(app, "untimed.png")

    routes.filter(has_text="Synthetic").click()
    expect(note).to_have_text(RECORDED)
    expect(group).to_be_visible()
    expect(group.locator(".plan-recorded-title")).to_have_text("As recorded")
    expect(cell(app, "elapsed", "time")).to_have_text("43:10")
    expect(cell(app, "moving", "time")).to_have_text("41:32")  # the recording's pause left out
    expect(cell(app, "elapsed", "gap")).to_have_text(metric(app, "gap").inner_text())  # the default is its time
    expect(cell(app, "elapsed", "tap")).to_have_text("—")
    assert "there is no run fit yet" in cell(app, "moving", "tap").get_attribute("title")
    # its source in the tooltip, out of the way of the map
    expect(group).to_have_attribute(
        "title", re.compile(r"^From the GPX's timestamps\. GAP by Strava; no TAP: there is no run fit yet\.\n\n")
    )
    assert "0.2 m/s" in group.locator("tr[data-key=moving] th").get_attribute("title")
    gap = cell(app, "moving", "gap").inner_text()

    # a typed target moves the plan, not the recording; Default brings back the recording's time
    time_in = app.locator("input.plan-target[name=time]")
    time_in.fill("1:00:00")
    time_in.press("Enter")
    expect(note).to_have_text("Even GAP · Typed: total time")
    expect(metric(app, "time")).to_have_text("1:00:00")
    expect(cell(app, "elapsed", "time")).to_have_text("43:10")
    expect(cell(app, "moving", "gap")).to_have_text(gap)
    app.locator(".plan-hold label").get_by_text("Pace", exact=True).click()
    expect(note).to_have_text("Even pace · Typed: total time")
    app.get_by_role("button", name="Default", exact=True).click()
    expect(note).to_have_text(RECORDED.replace("GAP", "pace", 1))
    expect(metric(app, "time")).to_have_text("43:10")
    expect(cell(app, "moving", "gap")).to_have_text(gap)

    # with a joint fit and its trail curve, the whole route is trail: TAP, faster than GAP, in the group and splits
    root = tmp_path / "data"
    fid = tap_ui.joint_fit(root)
    trail = httpx.post(f"{app.base}/api/p/me/fits/{fid}/publish",
                       json={"name": "Mine, trail", "surface": "trail", "curve": "trail"}).json()["curve"]["id"]  # fmt: skip
    rid = next(r["id"] for r in httpx.get(app.base + "/api/p/me/routes").json()["routes"] if "Synthetic" in r["name"])
    settings = {"curve": trail, "overlay": True}
    assert httpx.put(f"{app.base}/api/p/me/routes/{rid}/plan/settings", json=settings).status_code == 200
    app.reload()  # back on the route it showed, so not clicked again: a second selection would race the first
    expect(group).to_have_attribute("title", re.compile("GAP by Mine, trail; TAP by the model"))
    for row in ("elapsed", "moving"):
        expect(cell(app, row, "tap")).to_have_text(re.compile(r"^\d+:\d\d /mi$"))
        tap, gap = (seconds(cell(app, row, k).inner_text()) for k in ("tap", "gap"))
        assert tap < gap, (row, tap, gap)
    app.get_by_role("tab", name="Splits", exact=True).click()
    expect(app.locator(".plan-splits-table thead")).to_contain_text("Actual TAP")
    app.get_by_role("tab", name="Plots", exact=True).click()
    shot(app, "timed_with_tap.png")
    # per unit, the GAP strip carries the recording's TAP too
    app.locator("#route-show").get_by_text("GAP", exact=True).click()
    keys = app.locator("[data-strip=gap] .plan-keys")
    expect(keys).not_to_contain_text("Actual TAP")
    app.locator(".plan-form label", has_text="Per-unit step averages").click()
    expect(keys).to_contain_text("Actual TAP (GPX)")
    if SHOTS:
        app.locator("[data-strip=gap]").scroll_into_view_if_needed()
        shot(app, "gap_steps_tap.png")
