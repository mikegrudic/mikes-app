"""A found route's pacing plan as searched, the Settings dialog, and the renamed Pacing Plan tab."""

import json
import re
from pathlib import Path

import httpx
import numpy as np
import pytest
from playwright.sync_api import expect

ESC = Path(__file__).parent.parent / "data" / "Escarpment_Race.gpx"
vm = pytest.importorskip("vertmaxxer")


class Ctx:
    def __init__(self, root, params):
        self.data_root, self.pid, self.params = root, "me", params
        self.job_dir = root / "profiles/me/jobs/20261201-000000-000001"
        self.job_dir.mkdir(parents=True)

    def emit(self, event):
        json.dumps(event, default=lambda x: x.tolist())

    def should_stop(self):
        return False

    def log(self, msg):
        pass


def found_route(root, monkeypatch, gap="12:30"):
    """A route stored by the route_search job for a 3 h budget at ``gap`` GAP, vertmaxxer's solver faked."""
    from vertmaxxer import core

    from mikes_app.jobs.kinds import route_search
    from mikes_app.server.routes_finder import SearchOptions, search_params

    def find_route(start, **kw):
        n = 600
        th = np.linspace(0, 2 * np.pi, n)
        lat, lon = 42.1 + 0.01 * np.sin(th), -74.1 + 0.013 * (np.cos(th) - 1)
        z = 450 + 120 * np.sin(2 * th) + np.cumsum(np.random.default_rng(1).normal(0, 1.0, n))
        dist = np.r_[0, np.cumsum(core._haversine(lat[:-1], lon[:-1], lat[1:], lon[1:]))]
        edges = [{"u": 0, "v": 1, "lat": lat, "lon": lon, "road": False}]
        kw["on_route"](edges, np.array([1]), 240.0, None, 1.0, 0, final=True)
        return vm.Route(lat=lat, lon=lon, z=z, z_raw=z, dist=dist, legs=[("Ridge", dist[-1])], shape="loop",
                        details="one loop", proven=True, z_std=z, street=(th > 1) & (th < 2.5),
                        gap_tables=tuple(core.gap_table(p) for p in kw["gap_model"]))  # fmt: skip

    monkeypatch.setattr(vm, "find_route", find_route)
    opts = SearchOptions.model_validate({"start": [[42.1, -74.1]], "time": "3:00", "gap": gap, "topology": "loop"})
    return route_search.run(Ctx(root, search_params(root, "me", opts)))["route_id"]


def test_found_route_opens_as_searched_and_switches_explicitly(app, tmp_path, monkeypatch):
    rid = found_route(tmp_path / "data", monkeypatch)
    app.reload()
    app.get_by_role("tab", name="Pacing Plan", exact=True).click()
    note = app.locator(".plan-searched-note")
    expect(note).to_contain_text("Planned as searched")
    expect(note).to_contain_text("Strava")
    gap = app.locator("input.plan-target[name=gap]")
    expect(gap).to_have_value("12:30")
    expect(gap).to_have_class(re.compile(r"\bdriver\b"))
    expect(app.locator(".plan-curve")).to_have_value("")  # "Road and trail curves of the search"
    plan = httpx.post(f"{app.base}/api/p/me/routes/{rid}/plan", json={"as_searched": True,
                      "target": {"field": "gap", "text": "12:30"}}).json()  # fmt: skip
    t = next(m for m in plan["metrics"] if m["key"] == "time")["str"]
    expect(app.locator(".plan-metric[data-key=time] .plan-metric-value")).to_have_text(t)

    # nothing flips by itself: only the button makes the plan ordinary
    app.get_by_role("button", name="Plan ordinarily").click()
    expect(note).to_contain_text("Planned ordinarily")
    expect(gap).to_have_value("12:30")  # the GAP still drives it
    saved = httpx.get(f"{app.base}/api/p/me/routes/{rid}/plan/settings").json()["settings"]
    assert saved["as_searched"] is False
    app.get_by_role("button", name="Plan as searched").click()
    expect(note).to_contain_text("Planned as searched")
    expect(app.locator(".plan-metric[data-key=time] .plan-metric-value")).to_have_text(t)

    # moving the smoothing slider is choosing an ordinary plan
    slider = app.locator("input[name=smoothing_m]")
    slider.evaluate("e => { e.value = 100; e.dispatchEvent(new Event('change')); }")
    expect(note).to_contain_text("Planned ordinarily")


def open_settings(app):
    app.locator("#menubar").get_by_text("Profile", exact=True).click()
    app.get_by_text("Settings…").click()
    return app.locator(".dialog")


def test_settings_dialog_changes_route_smoothing(app, import_route):
    import_route(ESC)
    gain = app.locator(".plan-metric[data-key=gain] .plan-metric-value")
    gain.wait_for()
    before = gain.inner_text()
    row_gain = app.locator("#route-list tbody tr").first.locator("td").nth(2)
    list_before = row_gain.inner_text()
    dlg = open_settings(app)
    assert "Route elevation smoothing" in dlg.inner_text() and "Model grade window" in dlg.inner_text()
    dlg.locator("input[name=route_smooth_m]").fill("250")
    dlg.get_by_role("button", name="OK").click()
    expect(gain).not_to_have_text(before)
    want = httpx.get(f"{app.base}/api/p/me/routes").json()["routes"][0]["gain_str"]
    expect(gain).to_have_text(want)
    expect(row_gain).to_have_text(want)
    assert want != list_before
    expect(app.locator(".plan-slider-val").last).to_have_text("250 m")
    assert httpx.get(f"{app.base}/api/p/me/settings").json()["settings"]["route_smooth_m"] == 250
    # the dialog shows the stored values
    dlg = open_settings(app)
    expect(dlg.locator("input[name=route_smooth_m]")).to_have_value("250")
    dlg.get_by_role("button", name="Cancel").click()


def test_finder_advanced_smoothing_is_the_profile_setting(app):
    httpx.put(f"{app.base}/api/p/me/settings", json={"search_smooth_m": 65})
    app.reload()
    app.get_by_role("tab", name="Vertmaxxer").click()
    app.get_by_role("button", name=re.compile("^Advanced…")).click()
    field = app.locator(".dialog").get_by_label("Smoothing (m)")
    expect(field).to_have_value("65")
    field.fill("40")
    app.locator(".dialog").get_by_role("button", name="OK").click()
    expect(app.locator(".dialog")).to_have_count(0)
    assert httpx.get(f"{app.base}/api/p/me/settings").json()["settings"]["search_smooth_m"] == 40


@pytest.mark.parametrize("phone", [False, True])
def test_pacing_plan_tab_label(browser, app_url, phone):
    size = {"width": 390, "height": 844} if phone else {"width": 1400, "height": 900}
    ctx = browser.new_context(viewport=size, has_touch=phone, is_mobile=phone)
    page = ctx.new_page()
    page.goto(app_url)
    page.wait_for_selector("#route-list")
    tab = page.locator(".phone-tabs" if phone else ".side-tabs").get_by_role("tab", name="Pacing Plan", exact=True)
    expect(tab).to_be_visible()
    # the label fits: the tab row does not overflow the screen
    row = page.locator(".phone-tabs [role=tablist]" if phone else ".side-tabs [role=tablist]").first
    box = row.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= size["width"] + 0.5
    assert row.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    ctx.close()
