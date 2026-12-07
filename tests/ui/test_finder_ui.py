"""Vertmaxxer panel smoke tests. The finder's search, job and network requests are answered with canned responses, so
no solver runs; the rest of the app is the real server."""

import json
import os
import re
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import expect
from conftest import PNG, TILE_HOSTS

GPX = Path(__file__).parent.parent / "data" / "Escarpment_Race.gpx"
JID = "20261204-120000-000001"
START = (42.31273, -74.18982)


def grid_network(n=6, step=0.002):
    """An n x n grid around START: east-west trails, north-south roads."""
    lat0, lon0 = START
    edges = []
    for i in range(n):
        for j in range(n - 1):
            edges.append(
                {"lat": [lat0 + i * step] * 2, "lon": [lon0 + j * step, lon0 + (j + 1) * step], "kind": "trail"}
            )
            edges.append(
                {"lat": [lat0 + j * step, lat0 + (j + 1) * step], "lon": [lon0 + i * step] * 2, "kind": "road"}
            )
    lats = [x for e in edges for x in e["lat"]]
    lons = [x for e in edges for x in e["lon"]]
    return {"edges": edges, "bbox": {"lat": [min(lats), max(lats)], "lon": [min(lons), max(lons)]}}


def route_event(i, edges, gain, bound, trace, final=False):
    return {"i": i, "t": trace[-1][0], "type": "route", "network": 1, "edges": edges, "runs": [1] * len(edges),
            "gain_m": gain * 0.3048, "bound_m": bound * 0.3048, "gain_str": f"{gain:,} ft",
            "bound_str": f"{bound:,} ft", "elapsed_s": trace[-1][0], "elapsed_str": "0:05", "final": final,
            "status": None, "trace": trace, "unit": "ft"}  # fmt: skip


EVENTS = [
    {"i": 0, "t": 0.1, "type": "progress", "message": "downloading trails and elevation"},
    {"i": 1, "t": 2.0, "type": "network", "n": 1, "file": "network-1.json", "n_edges": 60},
]
ROUTES = [
    route_event(2, [0, 1, 2, 3], 500, 1500, [[2.5, 500.0, 1500.0]]),
    route_event(3, [0, 1, 2, 3, 4, 5, 6], 900, 1100, [[4.0, 800.0, 1200.0], [5.5, 900.0, 1100.0]]),
]


class FakeSearch:
    """Answers the finder's requests for one job. ``release(events)`` makes events available to the next poll;
    ``finish(status, result, error)`` ends the job."""

    def __init__(self, page, kind="route_search"):
        self.page = page
        self.posts = []  # (path, json body)
        self.available = []
        self.result = None
        self.job = {"id": JID, "kind": kind, "status": "running", "created": "2026-12-04T12:00:00-05:00",
                    "started": "2026-12-04T12:00:00-05:00", "finished": None, "error": None, "n_events": 0,
                    "progress": {"fraction": None, "message": None}}  # fmt: skip
        self.submitted = False
        page.route(re.compile(r".*/api/p/me/finder/search$"), self._submit)
        page.route(re.compile(r".*/api/p/me/routes/[^/]+/spurify$"), self._submit)
        page.route(re.compile(r".*/api/p/me/jobs(\?.*)?$"), self._list)
        page.route(re.compile(rf".*/api/p/me/jobs/{JID}(/[a-z]+)?(\?.*)?$"), self._job)
        page.route(re.compile(rf".*/api/p/me/finder/jobs/{JID}/network/1$"), self._network)

    def _json(self, route, obj, status=200):
        route.fulfill(status=status, content_type="application/json", body=json.dumps(obj))

    def _submit(self, route):
        self.posts.append((route.request.url, route.request.post_data_json))
        self.submitted = True
        self._json(route, self.job, 202)

    def _list(self, route):
        if route.request.method == "POST":
            return route.fallback()
        live = self.submitted and self.job["status"] == "running"
        self._json(route, {"jobs": [self.job] if live else []})

    def _job(self, route):
        url = route.request.url
        if url.endswith(("/stop", "/kill")):
            self.posts.append((url, None))
            return self._json(route, self.job)
        if "/events" in url:
            after = int(re.search(r"after=(\d+)", url).group(1))
            evs = [e for e in self.available if e["i"] >= after]
            return self._json(route, {"events": evs, "next": after + len(evs), "status": self.job["status"]})
        if url.endswith("/result"):
            return self._json(route, self.result) if self.result else self._json(route, {"error": "none"}, 404)
        self._json(route, self.job)

    def _network(self, route):
        self._json(route, grid_network())

    def release(self, events):
        self.available += events

    def finish(self, status="done", result=None, error=None):
        self.result = result
        self.job = {**self.job, "status": status, "error": error, "finished": "2026-12-04T12:01:00-05:00"}

    def posted(self, suffix):
        return [b for u, b in self.posts if u.endswith(suffix)]


def open_find(app):
    app.get_by_role("tab", name="Vertmaxxer", exact=True).click()
    app.locator("#route-find .finder-search").wait_for()
    return app.locator("#route-find")


def map_state(app):
    return app.evaluate(
        """() => {
          const d = window.mikesApp.map._data;
          const g = d.live.geometry;
          return {network: d.network.features.length, live: g ? g.coordinates.length : 0};
        }"""
    )


def fill_basic(find):
    find.locator("input[name=start]").first.fill(f"{START[0]}, {START[1]}")
    find.get_by_label("Distance", exact=True).fill("6")


def test_pick_on_map_fills_the_start(app):
    find = open_find(app)
    find.get_by_role("button", name="Pick on map").click()
    canvas = app.locator("#route-map canvas").first
    box = canvas.bounding_box()
    canvas.click(position={"x": box["width"] / 2, "y": box["height"] / 2})
    value = find.locator("input[name=start]").first.input_value()
    assert re.fullmatch(r"-?\d+\.\d{5}, -?\d+\.\d{5}", value), value
    assert app.locator(".finder-pin.start").count() == 1


def test_my_location_fills_the_start(app):
    app.context.grant_permissions(["geolocation"])
    app.context.set_geolocation({"latitude": 42.31273, "longitude": -74.18982})
    find = open_find(app)
    find.locator(".finder-locate-small").click()
    app.wait_for_function("document.querySelector('#route-find input[name=start]').value !== ''")
    assert find.locator("input[name=start]").first.input_value() == "42.31273, -74.18982"


def test_my_location_in_the_desktop_window_says_why_not(app):
    # the desktop window's web view never answers a location request; pywebview marks its pages with this object
    app.context.grant_permissions(["geolocation"])
    app.context.set_geolocation({"latitude": 42.31273, "longitude": -74.18982})
    app.add_init_script("window.pywebview = {}")
    app.reload()
    app.wait_for_selector("#route-list")
    find = open_find(app)
    find.locator(".finder-locate-small").click()
    box = app.locator(".modal-layer")
    box.wait_for()
    assert "desktop window cannot get this device's location" in box.inner_text()
    assert find.locator("input[name=start]").first.input_value() == ""


def test_advanced_options_reach_the_request(app):
    fake = FakeSearch(app)
    find = open_find(app)
    fill_basic(find)
    find.get_by_role("button", name="Advanced…").click()
    dlg = app.locator(".dialog")
    dlg.get_by_label("Turnaround cost (ft)").fill("50")
    dlg.locator("th label", has_text="Marked only").click()
    dlg.get_by_label("Elevation").select_option("terrarium")
    dlg.get_by_role("button", name="OK").click()
    assert find.get_by_role("button", name="Advanced… (3 set)").is_visible()
    find.get_by_role("button", name="Search").click()
    app.wait_for_function("document.querySelector('#route-find .finder-progress').hidden === false")
    body = fake.posted("/finder/search")[0]
    assert body["turn_penalty"] == 50 and body["marked_only"] is True and body["dem"] == "terrarium"
    assert body["start"] == [f"{START[0]}, {START[1]}"] and body["distance"] == 6 and body["topology"] == "lollipop"
    assert body["roads"] is False and body["max_road_fraction"] is None and body.get("smooth") is None


def test_search_draws_network_and_improving_route_then_stop_keeps_it(app):
    fake = FakeSearch(app)
    find = open_find(app)
    fill_basic(find)
    find.get_by_role("button", name="Search").click()
    fake.release(EVENTS)
    app.wait_for_function("window.mikesApp.map._data.network.features.length === 60")
    assert find.locator(".finder-status").inner_text() == "downloading trails and elevation"

    fake.release(ROUTES[:1])
    app.wait_for_function("!!window.mikesApp.map._data.live.geometry")
    assert map_state(app)["live"] == 4
    progress = find.locator(".finder-progress")
    assert "500 ft" in progress.inner_text() and "1,500 ft" in progress.inner_text()

    fake.release(ROUTES[1:])
    app.wait_for_function("window.mikesApp.map._data.live.geometry.coordinates.length === 7")
    assert "900 ft" in progress.inner_text() and "1,100 ft" in progress.inner_text()
    n = app.evaluate("() => document.querySelector('#route-find .finder-chart canvas') !== null")
    assert n
    # the y scale fits gains 500-900 and the bound after its first, loose value (1,500), not from zero
    lo, hi = app.evaluate("() => { const s = document.querySelector('#route-find .finder-chart').chart.u.scales.y; "
                          "return [s.min, s.max]; }")  # fmt: skip
    assert 400 < lo < 500 and 1200 < hi < 1400

    find.locator(".finder-stop").click()
    app.wait_for_function("document.querySelector('#route-find .finder-stop').textContent === 'Kill'")
    assert fake.posted(f"/jobs/{JID}/stop") == [None] and not fake.posted(f"/jobs/{JID}/kill")


def test_a_search_with_turnarounds_shows_the_score_its_bound_is_on(app):
    fake = FakeSearch(app)
    find = open_find(app)
    fill_basic(find)
    find.get_by_role("button", name="Search").click()
    fake.release(EVENTS)
    app.wait_for_function("window.mikesApp.map._data.network.features.length === 60")
    progress = find.locator(".finder-progress")
    expect(progress.locator("tr", has_text="Score")).to_be_hidden()
    ev = route_event(2, [0, 1, 2, 3], 870, 840, [[2.5, 870.0, 840.0, 840.0]])
    fake.release([{**ev, "score_m": 840 * 0.3048, "score_str": "840 ft"}])
    expect(progress.locator("tr", has_text="Score")).to_contain_text("840 ft")
    data = app.evaluate("() => document.querySelector('#route-find .finder-chart').chart.u.data[3]")
    assert data == [840.0]


def test_stop_before_the_first_route_kills(app):
    fake = FakeSearch(app)
    find = open_find(app)
    fill_basic(find)
    find.get_by_role("button", name="Search").click()
    fake.release(EVENTS)
    app.wait_for_function("window.mikesApp.map._data.network.features.length === 60")
    find.locator(".finder-stop").click()
    app.wait_for_timeout(300)
    assert fake.posted(f"/jobs/{JID}/kill") == [None] and not fake.posted(f"/jobs/{JID}/stop")
    fake.finish("killed")
    app.wait_for_function("document.querySelector('#route-find .finder-status').textContent === 'Search cancelled.'")
    assert map_state(app) == {"network": 0, "live": 0}


def test_finished_search_selects_the_new_route(app):
    with GPX.open("rb") as f:
        rid = httpx.post(f"{app.base}/api/p/me/routes", files={"file": ("e.gpx", f, "application/gpx+xml")}).json()[
            "id"
        ]
    fake = FakeSearch(app)
    find = open_find(app)
    fill_basic(find)
    find.get_by_role("button", name="Search").click()
    fake.release(EVENTS + ROUTES)
    app.wait_for_function("!!window.mikesApp.map._data.live.geometry")
    fake.finish("done", {"route_id": rid, "name": "Lollipop 5.97 mi, 942 ft", "stopped": False})
    app.wait_for_function(f"window.mikesApp.route && window.mikesApp.route.id === '{rid}'", timeout=10000)
    assert "Added “Lollipop 5.97 mi, 942 ft”" in find.locator(".finder-status").inner_text()
    assert app.locator("#route-list tr.highlighted").count() == 1
    assert map_state(app) == {"network": 0, "live": 0}
    assert find.get_by_role("button", name="Search").is_enabled()


def test_failure_shows_vertmaxxers_message(app):
    fake = FakeSearch(app)
    find = open_find(app)
    fill_basic(find)
    find.get_by_role("button", name="Search").click()
    msg = "No feasible route found: raise --max-road-fraction, or try more miles or another shape"
    app.locator("#status-job").wait_for()  # the status bar has the job, so it reports how it ends
    fake.finish("failed", error=msg)
    app.locator(".dialog .message-text").filter(has_text=msg).wait_for()
    assert msg in find.locator(".finder-status").inner_text()


def test_spurify_dialog_submits_for_the_selected_route(app, import_route):
    import_route(GPX)
    fake = FakeSearch(app, kind="spurify")
    find = open_find(app)
    find.get_by_role("button", name="Add summit side trips…").click()
    dlg = app.locator(".dialog")
    dlg.get_by_role("spinbutton", name="Distance").fill("3")
    dlg.get_by_role("button", name="Search").click()
    app.wait_for_function("document.querySelector('#route-find .finder-progress').hidden === false")
    ((url, body),) = fake.posts
    assert url.endswith("/spurify") and body == {"extra": 3, "time_limit_s": 60}


def open_page(browser, app_url, **context_args):
    """The app in a new browser context; fails on script errors but, unlike ``app``, allows failed requests."""
    ctx = browser.new_context(**context_args)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route(TILE_HOSTS, lambda route: route.fulfill(status=200, content_type="image/png", body=PNG))
    page.goto(app_url)
    page.wait_for_selector("#route-list")
    return ctx, page, errors


@pytest.fixture
def lenient(browser, app_url):
    ctx, page, errors = open_page(browser, app_url, viewport={"width": 1400, "height": 900})
    yield page
    ctx.close()
    assert not errors, errors


@pytest.fixture
def phone(browser, app_url):
    ctx, page, errors = open_page(browser, app_url, viewport={"width": 390, "height": 844}, has_touch=True,
                                  is_mobile=True)  # fmt: skip
    yield page
    ctx.close()
    assert not errors, errors


def test_invalid_options_show_the_servers_message(lenient):
    find = open_find(lenient)
    find.locator("input[name=start]").first.fill(f"{START[0]}, {START[1]}")
    find.get_by_label("Distance", exact=True).fill("")
    find.get_by_role("button", name="Search").click()
    lenient.locator(".dialog .message-text").filter(has_text="Give one budget").wait_for()
    assert lenient.locator("#route-find .finder-progress").is_hidden()


def test_phone_leads_with_location_budget_and_search(phone):
    phone.get_by_role("tab", name="Vertmaxxer", exact=True).click()
    find = phone.locator("#route-find")
    locate, search = find.locator(".finder-locate"), find.locator(".finder-search")
    assert locate.is_visible() and search.is_visible()
    assert find.get_by_label("Distance", exact=True).is_visible()
    assert not find.get_by_label("Shape").is_visible()
    assert locate.bounding_box()["y"] < search.bounding_box()["y"]
    assert search.bounding_box()["height"] >= 44
    find.get_by_role("button", name="More options ▾").click()
    assert find.get_by_label("Shape").is_visible()


def test_repeat_minimum_is_on_the_panel_for_the_repeat_shape(app):
    fake = FakeSearch(app)
    find = open_find(app)
    fill_basic(find)
    shortest = find.get_by_label("Shortest stretch to lap")
    assert not shortest.is_visible()
    find.get_by_label("Shape").select_option("repeat")
    assert shortest.is_visible() and shortest.get_attribute("placeholder") == "0.1"
    shortest.fill("0.25")
    find.get_by_role("button", name="Search").click()
    app.wait_for_function("document.querySelector('#route-find .finder-progress').hidden === false")
    body = fake.posted("/finder/search")[0]
    assert body["topology"] == "repeat" and body["repeat_min"] == 0.25


def test_time_at_tap_and_the_model(app, tmp_path):
    """Time at TAP is greyed, saying why, until there is a joint run fit; the model's curves are the default."""
    import importlib.util

    from playwright.sync_api import expect

    find = open_find(app)
    budget = find.get_by_label("Budget")
    tap_opt = budget.locator("option[value=time_tap]")
    expect(tap_opt).to_be_disabled()
    expect(tap_opt).to_have_attribute(
        "title", "Time at TAP needs a run fit with road and trail grade curves: there is no run fit yet."
    )
    expect(find.get_by_label("Model")).to_be_disabled()
    expect(find.get_by_label("Road grade adjustment").locator("option").first).to_have_text("Current (Strava)")

    spec = importlib.util.spec_from_file_location("tap_ui", Path(__file__).parent / "test_tap_ui.py")
    tap_ui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tap_ui)
    fid = tap_ui.joint_fit(tmp_path / "data")
    name = httpx.get(f"{app.base}/api/p/me/predict/fits?sport=run").json()["fits"][0]["name"]
    app.reload()
    fake = FakeSearch(app)
    find = open_find(app)
    expect(tap_opt).to_be_enabled()
    detail = httpx.get(f"{app.base}/api/p/me/predict/fits?sport=run").json()["fits"][0]["detail"]
    expect(find.get_by_label("Model").locator("option").first).to_have_text(f"Current: {name} ★ · {detail}")
    expect(find.locator(".finder-model-detail")).to_have_text(f"{name}: {detail}")
    for surface in ("road", "trail"):
        first = find.get_by_label(f"{surface.capitalize()} grade adjustment").locator("option").first
        expect(first).to_have_text("The model's")
        expect(first).to_have_attribute("title", f"{name}, {surface}")
    find.locator("input[name=start]").first.fill(f"{START[0]}, {START[1]}")
    budget.select_option("time_tap")
    find.get_by_label("Time", exact=True).fill("3:00")
    find.get_by_label("Pace", exact=True).fill("12:30")
    expect(find.locator(".finder-budget")).to_contain_text("/mi TAP")
    find.get_by_label("Model").select_option(fid)
    if shots := os.environ.get("MIKES_APP_SHOTS"):  # a folder to save a screenshot in, when set
        app.set_viewport_size({"width": 1100, "height": 900})
        find.get_by_label("Model").scroll_into_view_if_needed()
        app.screenshot(path=str(Path(shots) / "finder_tap.png"))
    find.get_by_role("button", name="Search").click()
    app.wait_for_function("document.querySelector('#route-find .finder-progress').hidden === false")
    body = fake.posted("/finder/search")[0]
    assert (body["time"], body["tap"], body["fit"]) == ("3:00", "12:30", fid)
    assert "gap" not in body and "pace" not in body and body["road_curve"] is None
