"""Model > Best efforts: runs with bands and a comparison line, rides with the work plot, the tooltip naming the
session that set a point, and a click through to that stretch in Sessions."""

import importlib.util
import re
from pathlib import Path

import httpx
from playwright.sync_api import expect

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("model_ui", TESTS / "ui" / "test_model_ui.py")
model_ui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(model_ui)
model = model_ui.model  # the fixture
_spec = importlib.util.spec_from_file_location("efforts_api", TESTS / "server" / "test_efforts_api.py")
efforts_api = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(efforts_api)

POINT = """el => { const u = el.chart.u, i = Math.floor(u.data[0].length * 0.6);
  return { i, x: u.valToPos(u.data[0][i], 'x'), y: u.valToPos(u.data[1][i], 'y') }; }"""


def open_view(page):
    page.set_viewport_size({"width": 1400, "height": 900})
    page.get_by_role("tab", name="Best efforts").click()
    page.locator(".m-eff canvas").first.wait_for()
    page.wait_for_timeout(300)  # the chart follows its box on the next frame


def test_runs_tooltip_and_click_through_to_the_session(model):
    open_view(model)
    head = model.locator("[data-tab=efforts] .m-plothead").first
    expect(head).to_contain_text("Best grade-adjusted pace by duration")
    expect(head).to_contain_text("All (6 runs)")
    expect(head).to_contain_text("68 %")
    assert "parameter draws" in model.locator("[data-tab=efforts] .m-note").inner_text()

    over = model.locator(".m-eff .u-over").bounding_box()
    p = model.locator(".m-eff").evaluate(POINT)
    model.mouse.move(over["x"] + p["x"], over["y"] + p["y"])
    tip = model.locator(".m-eff .chart-tip")
    expect(tip).to_contain_text(re.compile(r"All \(6 runs\) \d+:\d\d /mi \(68 %: \d+:\d\d–\d+:\d\d, 95 %: "))
    expect(tip).to_contain_text("into it")

    # the point's session and stretch, as the server gave them
    line = httpx.get(f"{model.base}/api/p/me/fits/{model.fid}/efforts").json()["lines"][0]
    aid, lo, hi = line["aid"][p["i"]], line["from_min"][p["i"]], line["to_min"][p["i"]]
    assert line["notes"][p["i"]] in tip.inner_text()
    model.mouse.click(over["x"] + p["x"], over["y"] + p["y"])
    expect(model.locator(".m-views > menu > li", has_text="Sessions")).to_have_attribute("aria-selected", "true")
    model.locator(".m-hr canvas").first.wait_for()
    expect(model.locator(".m-sesshead")).to_contain_text(line["notes"][p["i"]].split(",")[0])
    model.wait_for_function(
        f"(() => {{ const r = document.querySelector('.m-hr').chart.xRange(); "
        f"return Math.abs(r[0] - {lo}) < 1e-6 && Math.abs(r[1] - {hi}) < 1e-6; }})()"
    )
    assert model.locator(".m-perf tbody tr.highlighted").count() == 1  # the session is the one selected
    assert aid in httpx.get(f"{model.base}/api/p/me/activities?sport=run").text


def test_comparison_line_and_rides_with_the_work_plot(model, tmp_path):
    open_view(model)
    model.locator(".m-range select").select_option("dates")
    cmp_from = model.locator("input[aria-label='Compare from']")
    expect(cmp_from).to_be_visible()
    cmp_from.fill("2026-09-05")
    cmp_from.dispatch_event("change")
    head = model.locator("[data-tab=efforts] .m-plothead").first
    expect(head).to_contain_text("From 2026-09-05 (4 runs)")
    model.wait_for_function("document.querySelector('.m-eff').chart.u.series.length === 11")  # x, 2 lines, 8 band edges

    efforts_api.seed_rides(tmp_path / "data")
    model.reload()
    model.get_by_role("tab", name="Model", exact=True).click()
    model.locator(".m-left select[name=sport]").select_option("ride")
    model.locator(".m-effwork canvas").first.wait_for()
    head = model.locator("[data-tab=efforts] .m-plothead")
    expect(head.first).to_contain_text("Best power by duration")
    expect(head.first).to_contain_text("Power = work / time")
    expect(head.nth(1)).to_contain_text("Work at best average power")
    expect(head.first).not_to_contain_text("68 %")  # recorded power: no band
    model.wait_for_timeout(300)
    over = model.locator(".m-eff .u-over").bounding_box()
    p = model.locator(".m-eff").evaluate(POINT)
    model.mouse.move(over["x"] + p["x"], over["y"] + p["y"])
    expect(model.locator(".m-eff .chart-tip")).to_contain_text(re.compile(r"rides\) \d+ W\n .*into it"))
    expect(model.locator(".m-effwork .chart-tip")).to_contain_text(re.compile(r"\d kJ"))
