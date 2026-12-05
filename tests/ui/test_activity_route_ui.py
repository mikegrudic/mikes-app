"""Sending a recorded activity from Data and Modeling to the route list."""

import importlib.util
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)
fx = mu.fx


@pytest.fixture
def seeded(app, tmp_path):
    """Runs with GPS tracks and a fit of four of them."""
    from mikes_app.jobs.kinds import fit as fit_kind

    root = tmp_path / "data"
    ids = fx.seed_runs(root, "me", 6, start_ll=(42.1, -74.2))
    params = {"ids": ids[:4], "slow": False, "n_boot": 0, "compare": True, "window": {"kind": "single"}}
    fit_kind.run(mu.Ctx(root, params))
    return app


def routes_tab(page):
    return page.get_by_role("tab", name="Routes and Planning", exact=True)


def test_send_from_the_sessions_column(seeded):
    app = seeded
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    app.get_by_role("tab", name="Sessions").click()
    mu.rows(app, ".m-perf").first.click()
    send = app.locator(".m-sessstats button.m-sendroute")
    expect(send).to_have_text("Send to routes")
    send.click()

    expect(routes_tab(app)).to_have_attribute("aria-selected", "true")
    routes = httpx.get(app.base + "/api/p/me/routes").json()["routes"]
    assert len(routes) == 1 and routes[0]["source"] == "activity"
    selected = app.locator("#route-list tbody tr.highlighted")
    expect(selected).to_contain_text(routes[0]["name"])
    expect(selected).to_contain_text("Act")
    app.locator(".plan-metric[data-key=time]").wait_for()
    expect(app.locator("#status-msg")).to_contain_text("added to the route list")

    # again: the same route, selected, not a copy
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    send.click()
    expect(routes_tab(app)).to_have_attribute("aria-selected", "true")
    expect(app.locator("#status-msg")).to_contain_text("already in the route list")
    assert len(httpx.get(app.base + "/api/p/me/routes").json()["routes"]) == 1


def test_send_from_the_library(seeded):
    app = seeded
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").nth(2).click()
    app.locator(".m-left button.m-toroutes").click()
    expect(routes_tab(app)).to_have_attribute("aria-selected", "true")
    (route,) = httpx.get(app.base + "/api/p/me/routes").json()["routes"]
    expect(app.locator("#route-list tbody tr.highlighted")).to_contain_text(route["name"])
