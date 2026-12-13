"""A workout from Predict used on a route: Use on a route… lands on the route's Pacing Plan held to it; the workout is
edited there, checked by line, and Clear or a typed target returns the plan to a target."""

import os
from pathlib import Path

import httpx
from playwright.sync_api import expect

TESTS = Path(__file__).resolve().parents[1]
ESC = TESTS / "data" / "Escarpment_Race.gpx"
SHOTS = os.environ.get("MIKES_APP_SHOTS")  # a folder to save screenshots in, when set
TEXT = "2mi easy\n3x\n  10min @ 9:00/mi\n  1mi @ 11:00/mi\n10min @ 90%\n"
DEFAULT = "Even GAP · Default: twice the world-record time for the route's flat-equivalent distance"


def saved(app):
    rid = httpx.get(app.base + "/api/p/me/routes").json()["routes"][0]["id"]
    return httpx.get(f"{app.base}/api/p/me/routes/{rid}/plan/settings").json()["settings"]


def test_use_on_a_route_then_clear(app, import_route):
    import_route(ESC)
    app.locator(".plan-metric").first.wait_for()
    note = app.locator(".plan-driver")
    expect(note).to_have_text(DEFAULT)
    open_link = app.get_by_role("button", name="Hold to a workout…")
    expect(open_link).to_be_visible()
    expect(app.locator(".plan-workout")).to_be_hidden()

    # Predict: a ride is refused, a run is sent
    app.get_by_role("tab", name="Predict", exact=True).click()
    app.locator(".pred-side label", has_text="Ride").click()
    app.get_by_role("button", name="Use on a route…").click()
    dlg = app.locator(".modal-layer")
    expect(dlg.locator(".pred-use-errors")).to_have_text(
        "A ride workout cannot pace a route: its steps are power, not pace."
    )
    dlg.get_by_role("button", name="OK").click()
    expect(dlg).to_be_visible()  # refused: stays open
    dlg.get_by_role("button", name="Cancel").click()
    expect(dlg).to_have_count(0)

    app.locator(".pred-side label", has_text="Run").click()
    app.locator(".pred-text").fill(TEXT)
    app.get_by_role("button", name="Use on a route…").click()
    expect(dlg.locator("select.pred-use-route option:checked")).to_contain_text("Escarpment")
    expect(dlg.get_by_label("GAP", exact=True)).to_be_checked()
    tap = dlg.get_by_label("TAP", exact=True)
    expect(tap).to_be_disabled()
    expect(dlg.locator("label", has_text="TAP")).to_have_attribute(
        "title", "Even TAP needs a run fit with road and trail grade curves: there is no run fit yet."
    )
    if SHOTS:
        app.set_viewport_size({"width": 1100, "height": 760})
        app.wait_for_timeout(200)
        app.screenshot(path=str(Path(SHOTS) / "use_on_a_route.png"))
    dlg.get_by_role("button", name="OK").click()
    expect(dlg).to_have_count(0)

    # on the route's Pacing Plan, held to it
    expect(app.get_by_role("tab", name="Routes and Planning", exact=True)).to_have_attribute("aria-selected", "true")
    expect(note).to_have_text("Held to the workout (GAP), 8 steps")
    text = app.locator(".plan-workout textarea")
    expect(text).to_have_value(TEXT)
    expect(open_link).to_be_hidden()
    expect(app.locator(".plan-workout-note")).to_contain_text("before the finish; its last step carries on to it.")
    expect(app.locator(".plan-form input[name=fatigue_pct]")).to_be_disabled()
    expect(app.locator(".plan-row", has=app.locator("input[name=split_pct]"))).to_have_attribute(
        "title", "Held to a workout, each step sets its own pace: fatigue, split and limits are not used."
    )
    expect(app.locator("input.plan-target.driver")).to_have_count(0)  # every field is a result
    expect(app.locator(".plan-metric[data-key=initial_gap]")).to_have_count(0)
    expect(app.locator("#status-msg")).to_have_text("The Pacing Plan holds the workout's paces as GAP.")
    s = saved(app)
    assert s["workout"] == TEXT and s["hold"] == "gap" and s["target"] is None
    if SHOTS:
        app.locator(".plan-workout").scroll_into_view_if_needed()
        app.wait_for_timeout(300)
        app.screenshot(path=str(Path(SHOTS) / "plan_held_to_a_workout.png"))

    # edited here: a good workout replans; one with errors is marked by line and the plan stays
    time_in = app.locator("input.plan-target[name=time]")
    before = time_in.input_value()
    text.fill(TEXT + "10min @ 10:00/mi\n")
    expect(note).to_have_text("Held to the workout (GAP), 9 steps")
    expect(time_in).not_to_have_value(before)
    text.fill("10min easy\n20min @ 150bpm\n")
    expect(app.locator(".plan-workout .plan-wk-gutter .bad")).to_have_text("!2")
    expect(app.locator(".plan-workout .plan-wk-errors")).to_contain_text("Line 2: 20min @ 150bpm: a heart-rate target")
    expect(note).to_have_text("Held to the workout (GAP), 9 steps")

    # Clear: back to the target
    app.locator(".plan-workout").get_by_role("button", name="Clear").click()
    expect(note).to_have_text(DEFAULT)
    expect(app.locator(".plan-workout")).to_be_hidden()
    expect(open_link).to_be_visible()
    expect(app.locator(".plan-form input[name=fatigue_pct]")).to_be_enabled()
    assert_saved_workout(app, None)

    # Hold to a workout… opens it empty; typing a target then asks before clearing it
    open_link.click()
    expect(text).to_have_value("")
    expect(text).to_be_focused()
    text.fill("5mi @ 9:30/mi\n")
    expect(note).to_have_text("Held to the workout (GAP), 1 step")
    time_in.fill("5:00:00")
    time_in.press("Enter")
    confirm = app.locator(".modal-layer")
    expect(confirm).to_contain_text("A target replaces the workout the plan is held to. Clear the workout?")
    confirm.get_by_role("button", name="OK").click()
    expect(note).to_have_text("Even GAP · Typed: total time")
    expect(time_in).to_have_value("5:00:00")
    expect(app.locator(".plan-workout")).to_be_hidden()
    assert_saved_workout(app, None)


def assert_saved_workout(app, value):
    for _ in range(50):  # the panel saves its settings once the plan is drawn
        if saved(app)["workout"] == value:
            return
        app.wait_for_timeout(100)
    assert saved(app)["workout"] == value
