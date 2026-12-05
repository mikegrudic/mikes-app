"""The Model tab's bound controls: one request per change, made with the new value, and a late reply to a
superseded request is not drawn."""

import importlib.util
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)
fx = mu.fx

RIDES = re.compile(r".*/activities\?sport=ride$")


@pytest.fixture
def model(app, tmp_path):
    """The Model tab on synthetic runs with a run fit, and one ride."""
    ids, fid = mu.seed(tmp_path / "data")
    fx.A.add_files(tmp_path / "data", "me", [("90_ACTIVITY.fit", fx.synth_ride(0, fx.T0 + timedelta(days=1)))])
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    app.ids, app.fid = ids, fid
    return app


def sports_requested(page):
    """The sport of every activities request the page makes from now on."""
    seen = []

    def note(req):
        if "/activities?" in req.url:
            seen.append(parse_qs(urlparse(req.url).query)["sport"][0])

    page.on("request", note)
    return seen


def test_sport_change_fetches_once_with_the_new_sport(model):
    sport = model.locator(".m-left select[name=sport]")
    count = model.locator(".m-left .m-count")
    expect(count).to_have_text(re.compile(r"^6 runs"))
    seen = sports_requested(model)
    sport.select_option("ride")
    expect(count).to_have_text(re.compile(r"^1 rides"))
    assert seen == ["ride"]
    sport.select_option("run")
    expect(count).to_have_text(re.compile(r"^6 runs"))
    assert seen == ["ride", "run"]


def test_a_late_reply_for_the_previous_sport_is_not_drawn(model):
    sport = model.locator(".m-left select[name=sport]")
    count = model.locator(".m-left .m-count")
    held = []
    model.route(RIDES, lambda route: held.append(route))  # rides answer only when released below
    sport.select_option("ride")
    with model.expect_response(lambda r: "/activities?sport=run" in r.url):
        sport.select_option("run")
    expect(count).to_have_text(re.compile(r"^6 runs"))
    assert held
    for route in held:
        with model.expect_event("requestfinished", lambda r: RIDES.match(r.url)):
            route.continue_()
    model.wait_for_timeout(200)  # time for a stale reply to be drawn, were it going to be
    expect(sport).to_have_value("run")
    expect(count).to_have_text(re.compile(r"^6 runs"))
    expect(model.locator(".m-left tbody tr", has_text="Ride")).to_have_count(0)


def test_a_checkbox_change_redraws_once(model):
    model.set_viewport_size({"width": 1400, "height": 900})
    model.get_by_role("tab", name="Best efforts").click()
    model.locator(".m-eff canvas").first.wait_for()
    seen = []
    model.on("request", lambda r: "/efforts?" in r.url and seen.append(r.url))
    with model.expect_response(lambda r: "/efforts?" in r.url):
        model.locator("[data-tab=efforts] label", has_text="Monotone").click()
    model.locator(".m-eff canvas").first.wait_for()
    assert len(seen) == 1
