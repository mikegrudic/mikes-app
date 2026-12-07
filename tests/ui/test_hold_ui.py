"""The Pacing Plan's Hold constant row: pace, GAP or TAP kept even while the target sets the level; TAP disabled,
saying why, without a joint road + trail run fit; the bias greyed while holding pace."""

import importlib.util
import os
from pathlib import Path

import httpx
from playwright.sync_api import expect

TESTS = Path(__file__).resolve().parents[1]
ESC = TESTS / "data" / "Escarpment_Race.gpx"
_spec = importlib.util.spec_from_file_location("tap_ui", TESTS / "ui" / "test_tap_ui.py")
tap_ui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tap_ui)
SHOTS = os.environ.get("MIKES_APP_SHOTS")  # a folder to save screenshots in, when set


def hold(app, label):
    return app.locator(".plan-hold").get_by_label(label, exact=True)


def choose(app, label):
    """98.css draws a radio button on its label."""
    app.locator(".plan-hold label").get_by_text(label, exact=True).click()


def pace_column(app):
    return app.locator(".plan-splits-table tbody tr td:nth-child(4)").all_inner_texts()


def test_hold_constant(app, import_route, tmp_path):
    import_route(ESC)
    app.locator(".plan-metric").first.wait_for()
    note = app.locator(".plan-driver")
    expect(note).to_have_text(
        "Even GAP · Default: twice the world-record time for the route's flat-equivalent distance"
    )
    expect(hold(app, "GAP")).to_be_checked()
    expect(hold(app, "TAP")).to_be_disabled()
    expect(app.locator(".plan-hold label", has_text="TAP")).to_have_attribute(
        "title", "Even TAP needs a run fit with road and trail grade curves: there is no run fit yet."
    )

    time_in = app.locator("input.plan-target[name=time]")
    time_in.fill("6:00:00")
    time_in.press("Enter")
    expect(note).to_have_text("Even GAP · Typed: total time")
    assert len(set(pace_column(app))) > 3  # slower on the climbs

    bias = app.locator(".plan-form input[name=bias]")
    expect(bias).to_be_enabled()
    choose(app, "Pace")
    expect(note).to_have_text("Even pace · Typed: total time")
    expect(time_in).to_have_value("6:00:00")
    expect(time_in).to_have_class("plan-target driver")
    expect(app.locator(".plan-metric[data-key=initial_pace] .plan-metric-label")).to_have_text("Initial pace")
    expect(app.locator(".plan-metric[data-key=initial_gap]")).to_have_count(0)
    assert len(set(pace_column(app))) == 1  # every mile at the same pace
    expect(bias).to_be_disabled()
    assert "nothing to act on" in app.locator(".plan-row", has=app.locator("input[name=bias]")).get_attribute("title")
    rid = httpx.get(app.base + "/api/p/me/routes").json()["routes"][0]["id"]
    url = f"{app.base}/api/p/me/routes/{rid}/plan/settings"
    assert httpx.get(url).json()["settings"]["hold"] == "pace"

    # another target keeps the hold
    gap_in = app.locator("input.plan-target[name=gap]")
    gap_in.fill("14:00")
    gap_in.press("Enter")
    expect(note).to_have_text("Even pace · Typed: average GAP")
    expect(app.locator(".plan-metric[data-key=gap] .plan-metric-value")).to_have_text("14:00 /mi")
    assert len(set(pace_column(app))) == 1

    # with a joint fit, TAP: a found route's trail is slower than its road at the same TAP
    root = tmp_path / "data"
    fid = tap_ui.joint_fit(root)
    tap_ui.searched_route(app, root, fid)
    app.reload()
    app.locator("#route-list tbody tr", has_text="Escarpment, searched").click()
    expect(note).to_have_text("Even TAP · Typed: average TAP")  # saved before holds existed: an even TAP
    expect(hold(app, "TAP")).to_be_enabled()
    expect(hold(app, "TAP")).to_be_checked()
    choose(app, "GAP")
    expect(note).to_have_text("Even GAP · Typed: average TAP")
    expect(app.locator("input.plan-target[name=tap]")).to_have_value("13:00")
    gap_even = app.locator("input.plan-target[name=gap]").input_value()
    choose(app, "TAP")
    expect(note).to_have_text("Even TAP · Typed: average TAP")
    expect(app.locator(".plan-metric[data-key=initial_tap] .plan-metric-label")).to_have_text("Initial TAP")
    # one TAP, one time, whichever is held: the GAP and its time follow
    expect(app.locator("input.plan-target[name=gap]")).to_have_value(gap_even)
    if SHOTS:
        app.set_viewport_size({"width": 1100, "height": 760})
        app.locator(".plan-hold").scroll_into_view_if_needed()
        app.wait_for_timeout(300)
        app.screenshot(path=str(Path(SHOTS) / "hold_tap.png"))
        choose(app, "Pace")
        expect(note).to_have_text("Even pace · Typed: average TAP")
        app.wait_for_timeout(300)
        app.screenshot(path=str(Path(SHOTS) / "hold_pace.png"))
