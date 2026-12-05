"""The activity box beside a session's plots: its rows for a run and for a ride, through folding the column, and
the column at a small window."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)
fx = mu.fx

RUN_ROWS = ["Distance", "Moving time", "Elapsed time", "Avg pace", "Avg GAP", "Gain / loss", "HR avg / max",
            "HR source", "Surface"]  # fmt: skip
RIDE_ROWS = ["Moving time", "Elapsed time", "Power avg / max", "Work", "HR avg / max", "Avg cadence"]


@pytest.fixture
def model(app, tmp_path):
    """The Model tab on synthetic runs with a run fit, and one ride with no ride fit."""
    ids, fid = mu.seed(tmp_path / "data")
    fx.A.add_files(tmp_path / "data", "me", [("90_ACTIVITY.fit", fx.synth_ride(0, fx.T0 + timedelta(days=1)))])
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    app.ids, app.fid = ids, fid
    return app


def labels(page):
    return page.locator(".m-sessstats th").all_inner_texts()


def test_run_and_ride_rows_survive_folding(model):
    model.get_by_role("tab", name="Sessions").click()
    mu.rows(model, ".m-perf").first.click()
    model.locator(".m-hr canvas").first.wait_for()
    model.locator(".m-sessstats legend", has_text="Activity").wait_for()
    assert labels(model) == RUN_ROWS
    assert "/mi" in model.locator(".m-sessstats tr", has_text="Avg GAP").inner_text()
    assert "Grade factor of the fit" in model.locator(".m-sessstats tr", has_text="Avg GAP").get_attribute("title")
    # above the fit's diagnostics
    assert model.locator(".m-sessstats").bounding_box()["y"] < model.locator(".m-sessnums").bounding_box()["y"]
    handle = model.locator(".m-sidehandle")
    handle.click()
    model.locator(".m-sessside").wait_for(state="hidden")
    handle.click()
    model.locator(".m-sessstats").wait_for()
    assert labels(model) == RUN_ROWS
    # a ride, with no ride fit to plot it under: its numbers all the same
    model.locator(".m-left select[name=sport]").select_option("ride")
    # the sport is kept; a reload lists rides for certain (the select's change can refetch runs after rides)
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.locator(".m-left tbody tr", has_text="Ride").first.click()
    model.locator(".m-sessstats th", has_text="Power avg / max").wait_for()
    assert labels(model) == RIDE_ROWS
    assert "Not plotted" in model.locator(".m-sesshead").inner_text()
    assert model.locator(".m-sessnums").inner_text() == ""


def test_the_side_column_at_1100_by_700(model):
    model.set_viewport_size({"width": 1100, "height": 700})
    model.get_by_role("tab", name="Sessions").click()
    mu.rows(model, ".m-perf").first.click()
    model.locator(".m-hr canvas").first.wait_for()
    model.locator(".m-sessstats legend").wait_for()
    model.locator(".m-sessnums legend").wait_for()
    side = model.locator(".m-sessside").bounding_box()
    assert side["width"] == pytest.approx(230, abs=1)
    assert side["y"] + side["height"] <= 700  # the column ends inside the window; it scrolls if it must
    nums = model.locator(".m-sessnums legend").bounding_box()
    assert nums["y"] + nums["height"] <= 700  # the fit's diagnostics start on screen
