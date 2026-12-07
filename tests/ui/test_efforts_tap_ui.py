"""The GAP | TAP switches of Best efforts and of Predict's record check: greyed, saying why, without a joint road +
trail run fit; with one, they change the curve and the warnings, and are remembered."""

import importlib.util
import math
import os
import re
from pathlib import Path

import httpx
from playwright.sync_api import expect

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.store import fits as F

TESTS = Path(__file__).resolve().parents[1]
MI = 1609.344


def _module(name, path):
    spec = importlib.util.spec_from_file_location(name, TESTS / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


jj = _module("joint_jobs", "jobs/test_joint_surfaces.py")
efforts_api = _module("efforts_api", "server/test_efforts_api.py")
SHOTS = os.environ.get("MIKES_APP_SHOTS")  # a folder to save screenshots in, when set
NO_TAP = ("TAP needs a run fit with road and trail grade curves: the run fit has one grade curve; Road + trail with "
          "Separate grade curves gives TAP.")  # fmt: skip


COMMON = {"slow": False, "n_boot": 32, "workers": 1, "window": {"kind": "single", "until": jj.UNTIL}}


def road_fit(root):
    """Road and trail runs, and a current run fit of the road runs alone: one grade curve, no Tap."""
    road, _ = jj.seed_joint(root)
    fit_kind.run(jj.Ctx(root, {**COMMON, "ids": road, "surface": "road"}))


def joint_fit(root):
    """A joint fit of every run, made current."""
    fid = fit_kind.run(jj.Ctx(root, {**COMMON, **jj.SEPARATE}))["fit_id"]
    F.set_current(root, "me", "run", fid)
    return fid


def open_efforts(app):
    app.set_viewport_size({"width": 1400, "height": 900})
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.get_by_role("tab", name="Best efforts").click()
    app.locator(".m-eff canvas").first.wait_for()


def switch(app, scope):
    box = app.locator(f"{scope} .gap-tap")
    return box, box.locator("input[value=gap]"), box.locator("input[value=tap]"), box.locator("label", has_text="TAP")


def test_best_efforts_switch(app, tmp_path):
    root = tmp_path / "data"
    road_fit(root)
    app.reload()
    open_efforts(app)
    box, gap, tap, tap_label = switch(app, "[data-tab=efforts]")
    expect(box).to_be_visible()
    expect(gap).to_be_checked()
    expect(tap).to_be_disabled()
    expect(tap_label).to_have_attribute("title", NO_TAP)

    joint_fit(root)
    app.reload()
    open_efforts(app)
    head = app.locator("[data-tab=efforts] .m-plothead").first
    expect(head).to_contain_text("Best grade-adjusted pace by duration, all runs")
    expect(tap).to_be_enabled()
    expect(tap_label).to_have_attribute("title", re.compile("steady heart-rate equivalence"))
    app.locator(".m-eff").evaluate("el => { window.gapY = JSON.stringify(el.chart.u.data[1]); }")
    tap_label.click()  # 98.css hides the radio itself
    expect(head).to_contain_text("Best terrain-adjusted pace by duration, all runs")
    app.wait_for_function(
        "() => { const c = document.querySelector('.m-eff')?.chart;"
        " return c && JSON.stringify(c.u.data[1]) !== window.gapY; }"
    )
    table = app.locator("[data-tab=efforts] .m-efftablebox")
    expect(table).to_contain_text("Terrain-adjusted distance covered")
    expect(table.locator("th").nth(2)).to_have_text("Record TAP (/mi)")
    assert "steady heart-rate equivalence" in app.locator("[data-tab=efforts] .m-note").last.inner_text()
    # the cursor's readout says TAP
    over = app.locator(".m-eff .u-over").bounding_box()
    app.mouse.move(over["x"] + over["width"] * 0.3, over["y"] + over["height"] / 2)
    expect(app.locator(".m-eff .chart-tip")).to_contain_text(re.compile(r"\d+:\d\d /mi TAP"))
    if SHOTS:
        app.screenshot(path=f"{SHOTS}/best-efforts-tap.png")

    # remembered
    app.reload()
    open_efforts(app)
    expect(tap).to_be_checked()
    expect(head).to_contain_text("Best terrain-adjusted pace by duration")
    box.locator("label", has_text="GAP").click()
    expect(head).to_contain_text("Best grade-adjusted pace by duration")

    # rides: no switch
    efforts_api.seed_rides(root)
    app.reload()
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left select[name=sport]").select_option("ride")
    app.locator(".m-eff canvas").first.wait_for()
    expect(head).to_contain_text("Best power by duration")
    expect(box).to_be_hidden()


def test_predict_records_switch(app, tmp_path):
    root = tmp_path / "data"
    road_fit(root)
    app.reload()
    app.get_by_role("tab", name="Predict", exact=True).click()
    app.locator(".pred-text").wait_for()
    box, gap, tap, tap_label = switch(app, ".pred-records-in")
    expect(app.locator(".pred-records-in")).to_contain_text("Records in")
    app.locator(".pred-text").fill("5min @ 4:00/mi\n10min easy\n")
    expect(tap).to_be_disabled()
    expect(tap_label).to_have_attribute("title", NO_TAP)
    expect(gap).to_be_checked()

    fid = joint_fit(root)
    q = {"sessions": "all", "capability": "false"}
    curve = {m: httpx.get(f"{app.base}/api/p/me/fits/{fid}/efforts", params={**q, "mode": m}).json() for m in ("gap", "tap")}
    gap_s, tap_s = (curve[m]["lines"][0]["y"][curve[m]["x"].index(1200)] * 60 for m in ("gap", "tap"))  # s per mi
    assert tap_s < gap_s - 20
    app.reload()
    app.get_by_role("tab", name="Predict", exact=True).click()
    app.locator(".pred-text").wait_for()
    expect(tap).to_be_enabled()
    expect(tap_label).to_have_attribute("title", re.compile("steady heart-rate equivalence"))
    # between the two curves: a GAP record only
    pace = math.floor((gap_s + tap_s) / 2)
    app.locator(".pred-text").fill(f"20min @ {pace // 60}:{pace % 60:02d}/mi\n")
    warnings = app.locator(".pred-warnings li")
    expect(warnings.first).to_contain_text(re.compile(r"faster than your best \d+:\d\d GAP \("))
    tap_label.click()
    expect(app.locator(".pred-warnings")).to_be_hidden()
    # faster than the TAP record: named
    pace = math.floor(tap_s) - 15
    app.locator(".pred-text").fill(f"10min easy\n20min @ {pace // 60}:{pace % 60:02d}/mi\n10min easy\n")
    expect(warnings.first).to_contain_text(re.compile(r"faster than your best \d+:\d\d TAP \(\d+:\d\d /mi, "))
    expect(app.locator(".pred-warnings")).to_have_attribute("title", re.compile(r", in TAP\.$"))
    if SHOTS:
        app.locator(".pred-workout").screenshot(path=f"{SHOTS}/predict-records-in.png")

    # remembered, and hidden for rides
    app.reload()
    app.get_by_role("tab", name="Predict", exact=True).click()
    expect(tap).to_be_checked()
    app.locator(".pred-workout label", has_text="Ride").click()
    expect(app.locator(".pred-records-in")).to_be_hidden()
