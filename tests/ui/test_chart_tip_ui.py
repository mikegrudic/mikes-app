"""The floating cursor tooltip, the pacing plan's pace and elapsed intervals in it, and the Model > Sessions plots'
layout."""

import importlib.util
import re
from pathlib import Path

import httpx
import numpy as np
import pytest
from playwright.sync_api import expect

from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import Track, write_gpx

TESTS = Path(__file__).resolve().parents[1]
ESC = TESTS / "data" / "Escarpment_Race.gpx"
_spec = importlib.util.spec_from_file_location("model_ui", TESTS / "ui" / "test_model_ui.py")
model_ui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(model_ui)
model = model_ui.model  # the fixture


def box(page, sel):
    return page.locator(sel).first.bounding_box()


def tip(page, sel):
    return page.locator(f"{sel} .chart-tip").first


def point(page, sel, fx, fy=0.5):
    b = box(page, f"{sel} .u-over")
    x, y = b["x"] + b["width"] * fx, b["y"] + b["height"] * fy
    page.mouse.move(x, y)
    return x, y


def inside(p, b):
    return b["x"] <= p[0] <= b["x"] + b["width"] and b["y"] <= p[1] <= b["y"] + b["height"]


def test_tip_floats_beside_the_cursor(app, import_route):
    import_route(ESC)
    app.locator("[data-strip=pace] .u-over").wait_for()
    assert app.locator(".chart-readout").count() == 0
    # nothing is reserved under a plot: the chart fills its box
    assert box(app, "[data-strip=pace] .uplot")["height"] == box(app, "[data-strip=pace] .plan-strip-plot")["height"]

    prof = "#route-profile"
    p = point(app, prof, 0.3, 0.4)
    t = tip(app, prof)
    expect(t).to_be_visible()
    expect(t).to_have_text(re.compile(r"^\d+\.\d\d mi\nElevation [\d,]+ ft$"))
    tb, over = t.bounding_box(), box(app, f"{prof} .u-over")
    assert tb["x"] > p[0] and not inside(p, tb)  # to the right of the pointer, not under it
    assert over["y"] <= tb["y"] and tb["y"] + tb["height"] <= over["y"] + over["height"]  # on the plot
    assert tb["y"] < p[1] < tb["y"] + tb["height"]  # level with the pointer
    assert t.evaluate("e => getComputedStyle(e).pointerEvents") == "none"
    assert t.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(255, 255, 225)"
    # the charts of the group each show their own values, at the top of their plots
    for strip, unit in (("pace", r"\d+:\d\d /mi"), ("elapsed", r"Plan \d+:\d\d:\d\d")):
        other = tip(app, f"[data-strip={strip}]")
        expect(other).to_be_visible()
        expect(other).to_contain_text(re.compile(unit))
        assert abs(other.bounding_box()["y"] - box(app, f"[data-strip={strip}] .u-over")["y"]) <= 3

    # near the right edge it flips to the pointer's left
    p = point(app, prof, 0.97, 0.4)
    expect(t).to_have_text(re.compile(r"Elevation"))
    tb = t.bounding_box()
    assert tb["x"] + tb["width"] < p[0] and tb["x"] >= over["x"]

    # gone when the pointer leaves
    app.mouse.move(over["x"] + over["width"] / 2, over["y"] - 60)
    expect(t).to_be_hidden()
    expect(tip(app, "[data-strip=pace]")).to_be_hidden()


def test_touch_scrubbing_shows_the_tip(browser, app_url):
    httpx.post(app_url + "/api/p/me/routes", files={"file": (ESC.name, ESC.read_bytes())})
    ctx = browser.new_context(viewport={"width": 1100, "height": 800}, has_touch=True)
    page = ctx.new_page()
    page.route(re.compile(r"^https?://(?!127\.0\.0\.1)"), lambda r: r.abort())
    page.goto(app_url)
    page.locator("[data-strip=pace] .u-over").wait_for()
    over = box(page, "#route-profile .u-over")
    page.touchscreen.tap(over["x"] + over["width"] * 0.5, over["y"] + over["height"] * 0.6)
    t = tip(page, "#route-profile")
    expect(t).to_have_text(re.compile(r"^\d+\.\d\d mi\nElevation [\d,]+ ft$"))
    assert abs(t.bounding_box()["y"] - over["y"]) <= 3  # at the top, clear of the finger
    expect(tip(page, "[data-strip=pace]")).to_be_visible()
    ctx.close()


def bootstrapped(tmp_path, base):
    g = np.arange(-20.0, 21.0)
    f = 1.0 + 0.035 * g + 0.0015 * g**2
    rng = np.random.default_rng(3)
    draws = f * (1.0 + np.outer(rng.normal(0, 0.03, 200), g / 20.0) + rng.normal(0, 0.01, (200, 1)))
    path = tmp_path / "boot.dat"
    GradeCurve(grade=g, f=f, draws=draws, meta={"name": "Bootstrapped"}).save(path)
    return httpx.post(base + "/api/p/me/curves", files={"file": (path.name, path.read_bytes())}).json()["id"]


def interval_s(text):
    """The (lo–hi) of a tooltip line, in seconds."""
    return [int(m) * 60 + int(sec) for m, sec in re.findall(r"(\d+):(\d\d)", re.search(r"\((.+)\)", text)[1])]


PACE_RANGE = re.compile(r"^\d+\.\d\d mi\nPlan \d+:\d\d /mi \(\d+:\d\d–\d+:\d\d\)$")
ELAPSED_RANGE = re.compile(r"^\d+\.\d\d mi\nPlan \d+:\d\d:\d\d \(\d+:\d\d:\d\d–\d+:\d\d:\d\d\)$")


def test_plan_tips_carry_the_intervals(app, tmp_path):
    rid = httpx.post(app.base + "/api/p/me/routes", files={"file": (ESC.name, ESC.read_bytes())}).json()["id"]
    cid = bootstrapped(tmp_path, app.base)
    settings = {"curve": cid, "target": {"field": "time", "text": "6:00:00"}}
    assert httpx.put(f"{app.base}/api/p/me/routes/{rid}/plan/settings", json=settings).status_code == 200
    app.reload()
    app.locator("[data-strip=pace] .u-over").wait_for()
    expect(app.locator("[data-strip=pace] .plan-key.band")).to_contain_text("68 %")  # the pace strip has a band
    point(app, "#route-profile", 0.4)
    pace, elapsed = tip(app, "[data-strip=pace]"), tip(app, "[data-strip=elapsed]")
    expect(pace).to_have_text(PACE_RANGE)
    expect(elapsed).to_have_text(ELAPSED_RANGE)

    # 95 %: one band, so still a bare interval, now a wider one
    narrow = pace.inner_text()
    app.locator(".plan-levels label", has_text="95 %").click()
    expect(app.locator("[data-strip=pace] .plan-key.band")).to_contain_text("95 %")
    point(app, "#route-profile", 0.4)
    expect(pace).to_have_text(PACE_RANGE)
    n68, n95 = (interval_s(t) for t in (narrow, pace.inner_text()))
    assert n95[0] <= n68[0] and n95[1] >= n68[1]

    # per-unit steps keep a pace band, from each draw's own pace over each unit
    app.locator("label", has_text="Per-unit step averages").click()
    expect(app.locator("[data-strip=pace] .plan-key.band")).to_be_visible()
    point(app, "#route-profile", 0.4)
    expect(pace).to_have_text(PACE_RANGE)

    # a curve without draws: no band and no interval
    app.locator(".plan-curve").select_option("strava")
    expect(app.locator("[data-strip=pace] .plan-key.band")).to_have_count(0)
    point(app, "#route-profile", 0.4)
    expect(pace).to_have_text(re.compile(r"^\d+\.\d\d mi\nPlan \d+:\d\d /mi$"))
    expect(elapsed).to_have_text(re.compile(r"^\d+\.\d\d mi\nPlan \d+:\d\d:\d\d$"))


@pytest.mark.parametrize("size", [(1100, 700), (1280, 620), (1400, 900)])
def test_session_plots_stay_legible(model, size):
    model.set_viewport_size({"width": size[0], "height": size[1]})
    model.get_by_role("tab", name="Sessions").click()
    model.locator(".m-perf tbody tr", has_text="in-sample").first.click()
    model.locator(".m-sessplots .uplot").nth(3).wait_for()  # HR, error, pace and GAP, grade
    model.wait_for_timeout(300)  # the charts follow their boxes on the next frame
    overs = [model.locator(".m-sessplots .u-over").nth(i).bounding_box() for i in range(4)]
    hr, err, pace, grade = (o["height"] for o in overs)
    assert hr > 120 and err >= 30 and pace >= 40 and grade >= 40
    assert len({round(o["x"]) for o in overs}) == 1 and len({round(o["width"]) for o in overs}) == 1  # one time axis
    assert model.locator(".m-sessplots .u-legend:visible").count() == 0  # keys sit in each plot's heading
    expect(model.locator(".m-s-hr .m-keys")).to_contain_text("Measured")
    expect(model.locator(".m-s-hr .m-keys")).to_contain_text("Held-out (CV)")
    expect(model.locator(".m-s-grade .m-plottitle")).to_contain_text("Grade")
    # the short plots each label at least three y values, at least a line of text apart
    for sel in (".m-res", ".m-s-in .m-in", ".m-s-grade .m-in"):
        labels = y_labels(model, sel)
        assert len(labels) >= 3, (sel, labels)
        ys = sorted(t["y"] for t in labels)
        assert min(np.diff(ys)) >= 11, (sel, labels)  # the axis font is 11 px
    # the details column folds away, and the plots take its width
    model.locator(".m-sidehandle").click()
    expect(model.locator(".m-sessside")).to_be_hidden()
    model.wait_for_function(
        f"document.querySelector('.m-hr .u-over').getBoundingClientRect().width > {overs[0]['width'] + 150}"
    )
    model.locator(".m-sidehandle").click()
    expect(model.locator(".m-sessside")).to_be_visible()


def y_labels(page, sel):
    """The y axis's labelled ticks: text and position, top down."""
    labels = page.locator(sel).first.evaluate(
        """el => { const u = el.chart.u, a = u.axes[1];
            return a._splits.map((v, i) => ({ text: a._values[i], y: u.valToPos(v, 'y') })).filter((t) => t.text !== ''); }"""
    )
    return sorted(labels, key=lambda t: t["y"])


def seconds(mmss):
    m, s = mmss.split(":")
    return int(m) * 60 + int(s)


@pytest.mark.parametrize("size", [(1100, 700), (1280, 620), (1400, 900)])
def test_session_speeds_read_as_pace(model, size):
    model.set_viewport_size({"width": size[0], "height": size[1]})
    model.get_by_role("tab", name="Sessions").click()
    model.locator(".m-perf tbody tr", has_text="in-sample").first.click()
    model.locator(".m-sessplots .uplot").nth(3).wait_for()
    model.wait_for_timeout(300)
    head = model.locator(".m-s-in .m-plothead")
    expect(head).to_contain_text("Pace, /mi")
    expect(head).to_contain_text("GAP, /mi")
    expect(head).not_to_contain_text(re.compile("speed|mph", re.IGNORECASE))
    # three or more m:ss labels a line of text apart, the faster at the top
    labels = y_labels(model, ".m-s-in .m-in")
    assert len(labels) >= 3 and all(re.fullmatch(r"\d+:\d\d", t["text"]) for t in labels), labels
    assert min(np.diff([t["y"] for t in labels])) >= 11, labels
    secs = [seconds(t["text"]) for t in labels]
    assert secs == sorted(secs) and len(set(secs)) == len(secs), labels
    point(model, ".m-s-in .m-in", 0.3)
    expect(tip(model, ".m-s-in .m-in")).to_have_text(re.compile(r"^\d+:\d\d\nPace \d+:\d\d /mi\nGAP \d+:\d\d /mi$"))


def test_session_tips_give_each_unit_once(model):
    model.set_viewport_size({"width": 1400, "height": 900})
    model.get_by_role("tab", name="Sessions").click()
    model.locator(".m-perf tbody tr", has_text="in-sample").first.click()
    model.locator(".m-sessplots .uplot").nth(3).wait_for()
    model.wait_for_timeout(300)
    point(model, ".m-s-in .m-in", 0.5)
    paces = tip(model, ".m-s-in .m-in")
    expect(paces).to_have_text(re.compile(r"^\d+:\d\d\nPace \d+:\d\d /mi\nGAP \d+:\d\d /mi$"))
    expect(tip(model, ".m-s-grade .m-in")).to_have_text(re.compile(r"^\d+:\d\d\nGrade −?\d+\.\d %$"))
    expect(tip(model, ".m-hr")).to_contain_text(re.compile(r"\nMeasured \d+ bpm\n"))


TIMED = TESTS / "data" / "gpx_timed_outback.gpx"


def test_tip_reads_the_recording_all_along(app):
    """Plan and recording sit on different distance grids; the tip has both values at every cursor position the
    recording covers, not one of the two at alternate positions."""
    httpx.post(app.base + "/api/p/me/routes", files={"file": (TIMED.name, TIMED.read_bytes())})
    app.reload()
    app.locator("#route-show").get_by_text("Actual (GPX times)", exact=True).click()
    for name in ("Vert. speed", "GAP"):
        app.locator("#route-show").get_by_text(name, exact=True).click()
    expect(app.locator("[data-strip=pace] .plan-keys")).to_contain_text("Actual (GPX)")
    for key in ("pace", "vspeed", "gap", "elapsed"):
        strip = f"[data-strip={key}]"
        app.locator(f"{strip} .u-over").wait_for()
        missing = {"Plan": 0, "Actual (GPX)": 0}
        n = 60
        for f in np.linspace(0.02, 0.98, n):
            point(app, strip, f)
            for line in tip(app, strip).inner_text().splitlines()[1:]:
                label = next((k for k in missing if line.startswith(k)), None)
                if label and "—" in line:
                    missing[label] += 1
        assert missing["Plan"] == 0, (key, missing)
        assert missing["Actual (GPX)"] <= 2, (key, missing)  # the recording's pause, at most


# (spanGaps, nulls inside the series' first and last values, values) of each uPlot series of a strip, x excluded
SERIES = """el => el.chart.u.series.slice(1).map((s, k) => {
  const y = el.chart.u.data[k + 1], ok = y.map((v) => v != null && Number.isFinite(v));
  const a = ok.indexOf(true), b = ok.lastIndexOf(true);
  return [!!s.spanGaps, a < 0 ? 0 : ok.slice(a, b + 1).filter((v) => !v).length, ok.filter(Boolean).length];
})"""


@pytest.mark.parametrize("steps", [False, True])
def test_a_stop_breaks_the_recorded_line_and_nothing_else(app, tmp_path, steps):
    """No strip bridges a gap. The recording's pause is a run of empty points in its pace and GAP (so a break in
    those lines); the plan, the other recorded series and the bands have no empty points inside their span."""
    rid = httpx.post(app.base + "/api/p/me/routes", files={"file": (TIMED.name, TIMED.read_bytes())}).json()["id"]
    settings = {"curve": bootstrapped(tmp_path, app.base), "overlay": True, "step_averages": steps}
    assert httpx.put(f"{app.base}/api/p/me/routes/{rid}/plan/settings", json=settings).status_code == 200
    app.reload()
    for name in ("Grade", "Effort", "Vert. speed", "GAP"):
        app.locator("#route-show").get_by_text(name, exact=True).click()
    expect(app.locator("[data-strip=pace] .plan-keys")).to_contain_text("Actual (GPX)")
    seen = {}
    for key in ("grade", "effort", "pace", "elapsed", "vspeed", "gap"):
        plot = app.locator(f"[data-strip={key}] .plan-strip-plot")
        plot.locator("canvas").first.wait_for()
        seen[key] = plot.evaluate(SERIES)
        assert all(not span for span, _, _ in seen[key]), (key, seen[key])
    holes = {k: [h for _, h, _ in v] for k, v in seen.items()}
    assert holes["grade"] == holes["effort"] == [0]
    assert holes["elapsed"] == [0, 0, 0, 0]  # plan, recording, band
    assert holes["pace"] == [0, 0, 0, 0] if steps else holes["pace"][0] == 0 and holes["pace"][1] > 0
    assert holes["pace"][2:] == [0, 0]  # the band
    assert holes["vspeed"] == [0, 0]
    assert holes["gap"] == [0, 0] if steps else holes["gap"][0] == 0 and holes["gap"][1] > 0


def test_an_off_axis_value_is_joined_over_and_still_read(app):
    """A flat route with one elevation spike: the few paces there are off the pace axis, so the plan's line joins
    over them instead of running off the plot, and the tip still reads them."""
    n = 1001
    s = np.linspace(0.0, 5000.0, n)
    ele = np.full(n, 300.0)
    ele[500] += 40.0
    track = Track(lat=42.0 + s / 111_195.0, lon=np.full(n, -74.0), ele=ele, time=np.full(n, np.nan), name="Spike")
    httpx.post(app.base + "/api/p/me/routes", files={"file": ("spike.gpx", write_gpx(track))})
    app.reload()
    plot = app.locator("[data-strip=pace] .plan-strip-plot")
    plot.locator(".u-over").wait_for()
    # uPlot joins over undefined and breaks at null
    off = plot.evaluate(
        """el => { const u = el.chart.u, y = u.data[1], i = y.flatMap((v, k) => (v === undefined ? [k] : []));
            return { n: i.length, nulls: y.filter((v) => v === null).length, x: u.data[0][i[0]], top: u.scales.y.max }; }"""
    )
    assert 0 < off["n"] < 20 and off["nulls"] == 0, off
    plot.evaluate("(el, x) => el.chart.setCursor(x)", off["x"])
    text = tip(app, "[data-strip=pace]").inner_text()
    m = re.search(r"Plan (\d+):(\d\d) /mi", text)
    assert m and int(m[1]) + int(m[2]) / 60 > off["top"], (text, off)
