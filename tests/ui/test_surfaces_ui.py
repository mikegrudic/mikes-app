"""Road and trail labels in the interface: the one-time question whether to download map tiles, in a sync's
message, and the surface band under a trail run's grade in the Sessions view. The map is made up and sits in the
test's own map cache (tests/conftest.py), so the labelling job the server starts reads it and sends nothing."""

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest
from playwright.sync_api import expect

pytest.importorskip("vertmaxxer.core")
TESTS = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mu = _load("model_ui", Path(__file__).with_name("test_model_ui.py"))
sl = _load("surface_label_tests", TESTS / "jobs" / "test_surface_labels.py")
td = _load("trail_delta_tests", TESTS / "jobs" / "test_trail_delta.py")
QUESTION = "Find where your trail runs are on road and where on trail?"


def consent(page):
    return json.loads((page.data / "profiles/me/profile.json").read_text()).get("map_lookup")


def sync_message(page, ask=True):
    """garmin.js's message for a finished sync whose result is faked."""
    result = {"summary": "Downloaded 1 run, dated 2026-09-01; 0 already in the library.", "fit_note": None,
              "ask_places": False, "ask_surfaces": ask, "refit": None, "forecasts": [], "n_new": 1}  # fmt: skip
    page.route("**/api/p/me/jobs/jsync/result", lambda r: r.fulfill(json=result))
    page.evaluate("() => { import('./js/garmin.js').then((m) => m.finished(window.mikesApp, "
                  "{id: 'jsync', kind: 'garmin_sync', status: 'done'})); }")  # fmt: skip
    return page.locator(".dialog", has_text=result["summary"])


@pytest.fixture
def seeded(app, tmp_path, private_map_cache):
    """A trail run along the made-up map, not yet labelled, and the map in the test's cache."""
    sl.seed_cache(private_map_cache)
    sl.add(tmp_path / "data", ("1_ACTIVITY.fit", sl.run_fit(0, sl.TRAIL_LEGS)))
    app.data = tmp_path / "data"
    app.reload()
    app.wait_for_selector("#route-list")
    return app


def test_not_now_is_kept(seeded):
    msg = sync_message(seeded)
    ask = msg.locator(".message-ask")
    expect(ask).to_contain_text(QUESTION)
    expect(ask).to_contain_text("in map tiles about 4 km square. Nothing about the runs is sent.")
    ask.get_by_role("button", name="Not now").click()
    expect(ask).to_contain_text("No map tiles will be downloaded")
    assert consent(seeded) is False
    msg.get_by_role("button", name="OK").click()
    seeded.reload()
    seeded.wait_for_selector("#route-list")
    expect(sync_message(seeded).locator(".message-ask")).to_have_count(0)  # never asked again


def test_look_up_agrees_and_labels(seeded):
    rec = seeded.data / "profiles/me/cache/surface/1.json"
    msg = sync_message(seeded)
    msg.locator(".message-ask").get_by_role("button", name="Look up").click()
    expect(msg.locator(".message-ask")).to_contain_text("Looking up trail maps")
    assert consent(seeded) is True
    msg.get_by_role("button", name="OK").click()
    for _ in range(300):  # labelled from the cache by the job the page started (and on load)
        if rec.is_file():
            break
        seeded.wait_for_timeout(100)
    assert json.loads(rec.read_text())["need"] == []
    seeded.locator("#menubar").get_by_text("Garmin", exact=True).click()
    expect(seeded.get_by_role("menuitem", name="Look up trail maps after imports")).to_be_visible()


def test_a_labelled_routes_profile_keys_its_band(app, tmp_path, private_map_cache):
    """The band's colours are named over the elevation profile while the route has one."""
    from mikes_app.core.gpx import Track, write_gpx
    from mikes_app.jobs.kinds import surface_labels as label_job
    from mikes_app.store import routes as R

    root = tmp_path / "data"
    sl.seed_cache(private_map_cache)
    for name, legs in (("Mapped", sl.TRAIL_LEGS), ("Off the map", ((20000, 0), (20800, 0)))):
        lat, lon, _ = sl.track(*legs, step=40.0, wobble=0.0)
        R.add_route(root, "me", write_gpx(Track(lat=lat, lon=lon, ele=np.full(len(lat), 300.0),
                                                time=np.full(len(lat), np.nan), name=name)))  # fmt: skip
    assert label_job.run(sl.Ctx(root))["routes"] == 2
    app.reload()
    key = app.locator(".route-surfkey")
    app.locator("#route-list tbody tr", has_text="Mapped").click()
    expect(key).to_be_visible()
    for k in ("road", "trail", "dirt", "not on the map"):
        expect(key).to_contain_text(k)
    app.locator("#route-list tbody tr", has_text="Off the map").click()
    expect(key).to_be_hidden()


def test_sessions_show_the_surface_band(app, tmp_path, private_map_cache):
    """Under a joint fit with the trail offset, a run that switches surface shows where; a road run nothing."""
    from mikes_app.jobs.kinds import fit as fit_kind
    from mikes_app.jobs.kinds import surface_labels as label_job

    root = tmp_path / "data"
    sl.seed_cache(private_map_cache)
    for i, kind in enumerate(["road", "mixed", "road", "mixed"]):
        fit_bytes, _ = td.synth(kind, 300 + i, i)
        sl.add(root, (f"{300 + i}_ACTIVITY.fit", fit_bytes(120 + 10 * np.sin(np.arange(1800) / 200))))
    assert label_job.run(sl.Ctx(root))["runs"] == 2
    fit_kind.run(mu.Ctx(root, {**td.NEW, "n_boot": 0}))
    app.reload()
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    app.get_by_role("tab", name="Sessions").click()
    mu.rows(app, ".m-perf").first.wait_for()
    app.locator(".m-perf tbody tr", has_text="Run (trail)").first.click()
    key = app.locator(".m-s-grade .m-surfkey")
    expect(key).to_be_visible()
    expect(key).to_contain_text("road")
    n = app.evaluate("() => document.querySelector('.m-s-grade .m-in').chart.ribbon().length")
    assert n >= 4  # road, trail, road, ... over its laps
    # a road run has no band
    app.locator(".m-perf tbody tr", has_text="Run (road)").first.click()
    app.locator(".m-sesshead", has_text="Run (road)").wait_for()
    expect(app.locator(".m-s-grade .m-surfkey")).to_have_count(0)
