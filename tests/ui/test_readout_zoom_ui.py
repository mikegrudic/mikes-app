"""The cursor tooltip on every chart, and drag-to-zoom, in Routes, Model and Predict."""

import importlib.util
import re
from pathlib import Path

import httpx
from playwright.sync_api import expect

TESTS = Path(__file__).resolve().parents[1]
ESC = TESTS / "data" / "Escarpment_Race.gpx"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


model_ui = _load("model_ui", TESTS / "ui" / "test_model_ui.py")
predict_ui = _load("predict_ui", TESTS / "ui" / "test_predict_ui.py")


def hover(page, sel, frac=0.4):
    box = page.locator(f"{sel} .u-over").first.bounding_box()
    page.mouse.move(box["x"] + box["width"] * frac, box["y"] + box["height"] / 2)


def drag(page, sel, a=0.3, b=0.6):
    box = page.locator(f"{sel} .u-over").first.bounding_box()
    y = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + box["width"] * a, y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * (a + b) / 2, y, steps=4)
    page.mouse.move(box["x"] + box["width"] * b, y, steps=4)
    page.mouse.up()


def x_range(page, sel):
    return page.locator(sel).first.evaluate("e => e.chart.xRange()")


def readout(page, sel):
    return page.locator(f"{sel} .chart-tip").first


def test_routes_readout_selection_and_zoom_to_selection(app, import_route):
    import_route(ESC)
    app.locator(".plan-strips .strip[data-strip=pace]").wait_for()
    hover(app, "#route-profile")
    expect(readout(app, "#route-profile")).to_have_text(re.compile(r"^\d+\.\d\d mi\nElevation [\d,]+ ft$"))
    # the strips share the cursor; a pace reads as m:ss, an elapsed time as h:mm:ss
    expect(readout(app, "[data-strip=pace]")).to_have_text(re.compile(r"\d+:\d\d /mi"))
    expect(readout(app, "[data-strip=elapsed]")).to_have_text(re.compile(r"Plan \d+:\d\d:\d\d"))

    full = x_range(app, "#route-profile")
    drag(app, "#route-profile")
    seg = app.locator(".plan-segment")
    expect(seg).to_be_visible()  # a drag still selects a stretch
    assert x_range(app, "#route-profile") == full  # and does not zoom
    seg.get_by_role("button", name="Zoom to selection").click()
    lo, hi = x_range(app, "#route-profile")
    assert full[0] < lo < hi < full[1]
    assert x_range(app, "[data-strip=pace] .plan-strip-plot") == [lo, hi]  # the strips with it
    # a strip drawn afresh (a plan change) keeps the zoom
    app.locator("input.plan-target[name=time]").fill("7:00:00")
    app.locator("input.plan-target[name=time]").press("Enter")
    expect(app.locator(".plan-metric[data-key=time] .plan-metric-value")).to_have_text("7:00:00")
    assert x_range(app, "[data-strip=pace] .plan-strip-plot") == [lo, hi]
    app.locator("#route-profile .u-over").dblclick()
    assert x_range(app, "#route-profile") == full
    assert x_range(app, "[data-strip=pace] .plan-strip-plot") == full


def test_model_readout_drag_zoom_and_trend_dates(app, tmp_path):
    _, fid = model_ui.seed(tmp_path / "data")
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.get_by_role("tab", name="Sessions").click()
    app.locator(".m-perf tbody tr:not(.empty)").first.click()
    app.locator(".m-hr canvas").first.wait_for()
    hover(app, ".m-hr")
    expect(readout(app, ".m-hr")).to_have_text(re.compile(r"^\d+:\d\d\nMeasured \d+ bpm\nModel"))
    expect(readout(app, ".m-res")).to_have_text(re.compile(r"bpm"))

    full = x_range(app, ".m-hr")
    drag(app, ".m-hr", 0.2, 0.5)
    app.locator(".popup-menu li", has_text="Zoom to").click()  # a drag selects; zoom is one of its choices
    lo, hi = x_range(app, ".m-hr")
    assert full[0] < lo < hi < full[1]
    assert x_range(app, ".m-res") == [lo, hi]  # the session's charts zoom together
    hover(app, ".m-hr", 0.5)
    expect(readout(app, ".m-hr")).to_contain_text("bpm")  # the readout works zoomed
    app.locator(".m-hr .u-over").dblclick()
    assert x_range(app, ".m-hr") == full

    # Trends: From and Through set the visible range, without fitting anything
    posted = []
    app.on("request", lambda r: posted.append(r.url) if r.method == "POST" else None)
    app.get_by_role("tab", name="Trends").click()
    app.locator(".m-base canvas").first.wait_for()
    hover(app, ".m-base", 0.5)
    expect(readout(app, ".m-base")).to_have_text(re.compile(r"^\d{4}-\d\d-\d\d"))
    full = x_range(app, ".m-base")
    app.get_by_label("Show from").fill("2026-09-03")
    app.get_by_label("Show from").dispatch_event("change")
    app.get_by_label("Show through").fill("2026-09-06")
    app.get_by_label("Show through").dispatch_event("change")
    lo, hi = x_range(app, ".m-base")
    assert (lo, hi) != tuple(full) and hi - lo == 4 * 86400
    assert not posted
    n_fits = len(httpx.get(f"{app.base}/api/p/me/fits").json()["fits"])
    assert n_fits == 1
    # a double-click clears the fields and shows everything; a drag fills them
    app.locator(".m-base .u-over").dblclick()
    expect(app.get_by_label("Show from")).to_have_value("")
    expect(app.get_by_label("Show through")).to_have_value("")
    assert x_range(app, ".m-base") == full
    drag(app, ".m-base", 0.3, 0.7)
    expect(app.get_by_label("Show from")).to_have_value(re.compile(r"2026-09-\d\d"))
    expect(app.get_by_label("Show through")).to_have_value(re.compile(r"2026-09-\d\d"))
    assert x_range(app, ".m-base")[1] - x_range(app, ".m-base")[0] < full[1] - full[0]

    # Grade curve: x spans exactly the grades with data
    app.get_by_role("tab", name="Grade adjustment").click()
    app.locator(".m-curve canvas").first.wait_for()
    cv = httpx.get(f"{app.base}/api/p/me/fits/{fid}/curve").json()
    app.wait_for_function("document.querySelector('.m-curve').chart")
    assert x_range(app, ".m-curve") == cv["x_range"] and x_range(app, ".m-minutes") == cv["x_range"]
    hover(app, ".m-curve", 0.5)
    expect(readout(app, ".m-curve")).to_have_text(re.compile(r"^-?\d+ %\nFitted \d\.\d{3} × flat"))
    drag(app, ".m-curve", 0.2, 0.6)
    assert x_range(app, ".m-curve") != cv["x_range"]
    app.locator(".m-curve .u-over").dblclick()
    assert x_range(app, ".m-curve") == cv["x_range"]


def test_predict_readout_and_zoom(app, tmp_path):
    predict_ui.seed_fit(tmp_path / "data")
    app.reload()
    app.wait_for_selector("#route-list")
    predict_ui.open_tab(app)
    predict_ui.type_workout(app, "10min easy\n3x\n  3min @ 6:30/mi\n  2min jog\n5min easy\n")
    app.locator(".pred-totals").filter(has_text="8 steps").wait_for()
    app.locator(".pred-base-value").filter(has_text="±").wait_for()
    app.get_by_role("button", name="Predict", exact=True).click()
    app.locator(".pred-hr-plot canvas").first.wait_for()
    hover(app, ".pred-hr-plot", 0.5)
    expect(readout(app, ".pred-hr-plot")).to_have_text(
        re.compile(r"^\d+:\d\d\nMedian \d+ bpm \(68 %: \d+–\d+, 95 %: \d+–\d+\)")
    )
    expect(readout(app, ".pred-intensity-plot")).to_have_text(re.compile(r"\d+:\d\d /mi$"))
    full = x_range(app, ".pred-hr-plot")
    drag(app, ".pred-hr-plot")
    lo, hi = x_range(app, ".pred-hr-plot")
    assert full[0] < lo < hi < full[1] and x_range(app, ".pred-intensity-plot") == [lo, hi]
    app.locator(".pred-hr-plot .u-over").dblclick()
    assert x_range(app, ".pred-hr-plot") == full
