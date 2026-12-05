"""The heart-rate source column of the Model tab's library and the Chest strap only box of the Fit form."""

import importlib.util
import os
import re
from datetime import timedelta
from pathlib import Path

import pytest
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)
fx = mu.fx

# (id, day, strap share): strap runs, a wrist run, a mixed one and one whose file does not say
RUNS = [("300", 0, 1.0), ("301", 2, 1.0), ("302", 4, 1.0), ("303", 6, 0.0), ("304", 8, 0.5), ("305", 10, None)]


def seed(root, runs):
    files = [(f"{a}_ACTIVITY.fit", fx.synth_run(k, fx.T0 + timedelta(days=d), strap_frac=f))
             for k, (a, d, f) in enumerate(runs)]  # fmt: skip
    files.append(("390_ACTIVITY.fit", fx.synth_ride(0, fx.T0 + timedelta(days=1))))
    assert not fx.A.add_files(root, "me", files)["skipped"]


@pytest.fixture
def model(app, tmp_path):
    seed(tmp_path / "data", RUNS)
    app.set_viewport_size({"width": 1100, "height": 700})
    open_model(app)
    return app


def open_model(page):
    page.get_by_role("tab", name="Data and Modeling", exact=True).click()
    page.locator(".m-left tbody tr:not(.empty)").first.wait_for()


def source_cell(page, date):
    """The Src cell of the library row of that day."""
    return page.locator(".m-left tbody tr", has_text=date.strftime("%Y-%m-%d")).locator("td").nth(5)


def test_column_box_label_and_restore(model):
    shot = os.environ.get("STRAP_SCREENSHOT")  # a path: save the tab as it first shows
    expect(model.locator(".m-left thead th").nth(5)).to_have_text("Src")
    want = {0: ("strap", "100 %"), 6: ("wrist", "0 %"), 8: ("mixed", "50 %"), 10: ("—", "not recorded")}
    for day, (text, tip) in want.items():
        cell = source_cell(model, fx.T0 + timedelta(days=day))
        expect(cell).to_have_text(text)
        assert tip in cell.get_attribute("title")
    # the table stays inside the narrow column
    table, column = model.locator(".m-left .m-table table").bounding_box(), model.locator(".m-left").bounding_box()
    assert table["x"] + table["width"] <= column["x"] + column["width"] + 1
    box = model.locator(".m-form .m-check", has_text="Chest strap only")
    expect(box).to_be_visible()
    expect(box.locator("input")).to_be_checked()  # by default: half the runs are strap runs
    assert "On by default: 3 of 6 runs have chest-strap heart rate" in box.get_attribute("title")
    if shot:
        model.screenshot(path=shot)
    model.locator(".m-form select[name=kind]").select_option("single")  # every session, whatever today is
    model.locator(".m-form input[type=number]").nth(1).fill("0")  # bootstrap replicates: the jackknife instead
    model.get_by_role("button", name="Fit", exact=True).click()
    model.wait_for_function("document.querySelectorAll('.m-fitsel option[value]:not([value=\"\"])').length === 1",
                            timeout=120_000)  # fmt: skip
    option = model.locator(".m-fitsel option").first
    expect(option).to_contain_text("3 sessions")
    expect(option).to_contain_text("chest strap only")
    assert "3 runs in the window left out" in option.get_attribute("title")
    # the default holds
    model.reload()
    open_model(model)
    assert model.locator(".m-form .m-check", has_text="Chest strap only").locator("input").is_checked()
    # rides: no box, and a dash in the column
    model.locator(".m-left select[name=sport]").select_option("ride")
    expect(box).to_be_hidden()
    model.reload()  # the sport is kept; a reload lists rides for certain
    open_model(model)
    expect(model.locator(".m-form .m-check", has_text="Chest strap only")).to_be_hidden()
    expect(source_cell(model, fx.T0 + timedelta(days=1))).to_have_text("—")


def strap_box(page):
    return page.locator(".m-form .m-check", has_text="Chest strap only")


def test_default_off_for_a_mostly_wrist_library(app, tmp_path):
    seed(tmp_path / "data", [("310", 0, 1.0), ("311", 2, 0.0), ("312", 4, 0.0)])
    open_model(app)
    expect(strap_box(app)).to_have_attribute("title", re.compile("Off by default: 1 of 3 runs have chest-strap"))
    assert not strap_box(app).locator("input").is_checked()


def test_an_explicit_untick_is_kept(app, tmp_path):
    seed(tmp_path / "data", [("320", 0, 1.0), ("321", 2, 1.0), ("322", 4, 0.0)])
    open_model(app)
    expect(strap_box(app)).to_have_attribute("title", re.compile("On by default: 2 of 3"))
    expect(strap_box(app).locator("input")).to_be_checked()
    strap_box(app).locator("label").click()  # 98.css draws the box on the label
    expect(strap_box(app).locator("input")).not_to_be_checked()
    app.reload()
    open_model(app)
    expect(strap_box(app)).to_have_attribute("title", re.compile("Your own choice here holds instead"))
    assert not strap_box(app).locator("input").is_checked()
