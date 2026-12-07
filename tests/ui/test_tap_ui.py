"""The Pacing Plan's Average TAP target: disabled, saying why, without a joint road + trail run fit; with one, a
linked target like the others, with Average TAP and delta among the numbers."""

import importlib.util
import os
import re
from pathlib import Path

import httpx
import numpy as np
from playwright.sync_api import expect

from mikes_app.core.gpx import read_gpx
from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.store import routes as route_store

TESTS = Path(__file__).resolve().parents[1]
ESC = TESTS / "data" / "Escarpment_Race.gpx"
_spec = importlib.util.spec_from_file_location("joint_jobs", TESTS / "jobs" / "test_joint_surfaces.py")
jj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jj)
SHOTS = os.environ.get("MIKES_APP_SHOTS")  # a folder to save screenshots in, when set


def metric(app, key):
    return app.locator(f".plan-metric[data-key={key}] .plan-metric-value")


def joint_fit(root):
    jj.seed_joint(root)
    params = {**jj.SEPARATE, "slow": False, "n_boot": 0, "window": {"kind": "single", "until": jj.UNTIL}}
    return fit_kind.run(jj.Ctx(root, params))["fit_id"]


def searched_route(app, root, fid):
    """The Escarpment route as a search would store it: road and trail stretches, the fit's own two curves, a TAP
    target saved."""
    cid = {g: httpx.post(f"{app.base}/api/p/me/fits/{fid}/publish", json={"name": f"Mine, {g}", "surface": g,
                                                                          "curve": g}).json()["curve"]["id"]
           for g in ("road", "trail")}  # fmt: skip
    track, _ = read_gpx(ESC)
    rid = route_store.add_route(root, "me", ESC.read_bytes(), name="Escarpment, searched", source="finder",
                                metadata={"search": {"curves": cid}})["id"]  # fmt: skip
    road = np.arange(len(track.lat)) % 400 < 150
    route_store.save_searched(root, "me", rid, track.lat, track.lon, track.ele, road)
    route_store.save_plan(root, "me", rid, route_store.LAST_PLAN,
                          {"as_searched": True, "target": {"field": "tap", "text": "13:00"}})  # fmt: skip
    return rid


def test_average_tap_target(app, import_route, tmp_path):
    import_route(ESC)
    tap = app.locator("input.plan-target[name=tap]")
    expect(tap).to_be_disabled()
    row = app.locator(".plan-row", has=tap).locator("..")
    expect(row).to_have_attribute("title", "Average TAP needs a run fit with road and trail grade curves: "
                                           "there is no run fit yet.")  # fmt: skip
    expect(metric(app, "tap")).to_have_count(0)

    root = tmp_path / "data"
    fid = joint_fit(root)
    app.reload()
    app.locator(".plan-metric").first.wait_for()
    expect(tap).to_be_enabled()
    assert "flat-road-equivalent" in row.get_attribute("title")
    tap.fill("11:00")
    tap.press("Enter")
    expect(metric(app, "tap")).to_have_text("11:00 /mi")
    expect(tap).to_have_class("plan-target driver")
    expect(app.locator(".plan-driver")).to_have_text("Even GAP · Typed: average TAP")
    # a road grade adjustment: no trail, so the TAP is the GAP
    expect(app.locator("input.plan-target[name=gap]")).to_have_value("11:00")
    # trail GAP at the average TAP, in the plan's units with its interval; δ and the offset are in the tooltip
    trail_gap = app.locator(".plan-metric[data-key=trail_gap]")
    expect(trail_gap.locator(".plan-metric-label")).to_have_text("Trail GAP at TAP")
    expect(metric(app, "trail_gap")).to_have_text(re.compile(r"^\d+:\d\d /mi \(\d+:\d\d–\d+:\d\d\)$"))
    tip = trail_gap.get_attribute("title")
    assert "trail offset" in tip and re.search(r"\d+:\d\d /mi slower than the TAP \(δ = \d\.\d\d m/s, ", tip)
    expect(metric(app, "delta")).to_have_count(0)

    # a searched route, road and trail: TAP drives slower trail, so GAP is slower than TAP
    searched_route(app, root, fid)
    app.reload()
    app.locator("#route-list tbody tr", has_text="Escarpment, searched").click()
    expect(app.locator(".plan-searched-note")).to_contain_text("Planned as searched")
    expect(tap).to_have_value("13:00")
    expect(metric(app, "tap")).to_have_text("13:00 /mi")
    gap = app.locator("input.plan-target[name=gap]").input_value()
    assert gap > "13:00"
    expect(app.locator(".plan-splits-table thead")).to_contain_text("TAP (/mi)")
    expect(app.locator(".plan-splits-head")).to_contain_text("Intervals 68 %, grade-adjustment and trail-offset")
    if SHOTS:
        app.set_viewport_size({"width": 1100, "height": 700})
        for name in ("Pace", "Elapsed", "Heart rate"):  # elevation and heart rate, side by side with the numbers
            app.locator("#route-show").get_by_text(name, exact=True).click()
        app.locator("[data-strip=hr] .plan-strip-plot canvas").first.wait_for()
        app.locator("[data-strip=hr]").scroll_into_view_if_needed()
        app.wait_for_timeout(500)
        app.screenshot(path=str(Path(SHOTS) / "tap_plan.png"))
