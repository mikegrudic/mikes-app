"""The Pacing Plan's heart-rate strip: off until asked for, fetched only while shown, following the plan, and saying
why when there is no fit to forecast with."""

import importlib.util
import re
from pathlib import Path

from playwright.sync_api import expect

TESTS = Path(__file__).resolve().parents[1]
ESC = TESTS / "data" / "Escarpment_Race.gpx"
_spec = importlib.util.spec_from_file_location("predict_ui", TESTS / "ui" / "test_predict_ui.py")
predict_ui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(predict_ui)

PLOT = "[data-strip=hr] .plan-strip-plot"
MEDIAN = f"() => document.querySelector('{PLOT}')?.chart?.u.data[1]"


def set_time(app, text):
    box = app.locator("input.plan-target[name=time]")
    box.fill(text)
    box.press("Enter")
    expect(app.locator(".plan-metric[data-key=time] .plan-metric-value")).to_have_text(text)


def test_heart_rate_strip(app, import_route, tmp_path):
    calls = []
    app.on("request", lambda r: calls.append(r.url) if r.url.endswith("/plan/hr") else None)
    import_route(ESC)
    app.locator("#route-strips canvas").first.wait_for()
    show = app.locator("#route-show").get_by_text("Heart rate", exact=True)
    strip = app.locator("[data-strip=hr]")
    expect(show).to_be_visible()
    expect(strip).to_have_count(0)  # off by default, and not computed
    assert calls == []

    show.click()  # without a fit: one line saying why and what to do
    expect(app.locator(f"{PLOT}.plan-hr-msg")).to_have_text(
        "There is no run fit yet. Fit the model on Data and Modeling first."
    )
    expect(strip.locator("canvas")).to_have_count(0)

    predict_ui.seed_fit(tmp_path / "data")
    app.reload()  # the strip stays shown
    app.locator(f"{PLOT} canvas").first.wait_for()
    expect(strip.locator(".plan-key")).to_have_text(["median", "68 %", "95 %"])
    assert app.evaluate(f"() => document.querySelector('{PLOT}').chart.u.data.length") == 6  # x, median, two bands
    expect(strip.locator(".plan-hr-note")).to_contain_text("the Predict tab's default: the trend forecast for")
    assert "heat, altitude" in strip.locator(".strip-head").get_attribute("title")
    app.locator(PLOT).scroll_into_view_if_needed()
    b = app.locator(f"{PLOT} .u-over").bounding_box()
    app.mouse.move(b["x"] + b["width"] * 0.5, b["y"] + b["height"] * 0.5)
    expect(strip.locator(".chart-tip")).to_have_text(
        re.compile(r"^\d+\.\d\d mi\nMedian \d+ bpm \(68 %: \d+–\d+, 95 %: \d+–\d+\)$")
    )

    before = app.evaluate(MEDIAN)
    set_time(app, "5:00:00")  # the strip follows the plan
    app.wait_for_function(f"m => {{ const d = ({MEDIAN})(); return d && d.join() !== m.join(); }}", arg=before)

    show.click()  # hidden: no more forecasts
    expect(strip).to_have_count(0)
    n = len(calls)
    set_time(app, "6:00:00")
    app.wait_for_timeout(500)
    assert len(calls) == n
    show.click()  # shown again: one forecast for the plan now on screen
    app.locator(f"{PLOT} canvas").first.wait_for()
    assert len(calls) == n + 1
    with app.expect_response(lambda r: r.url.endswith("/plan")):  # a display-only change does not ask again
        app.locator("label", has_text="Per-unit step averages").click()
    app.locator(f"{PLOT} canvas").first.wait_for()
    app.wait_for_timeout(300)
    assert len(calls) == n + 1
