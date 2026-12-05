"""Renaming the fit selected in the Result list, and giving it its automatic name back."""

import importlib.util
import re
from pathlib import Path

from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)


def test_rename_and_restore(app, tmp_path):
    mu.seed(tmp_path / "data")
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.get_by_role("tab", name="Parameters").click()
    option = app.locator(".m-fitsel option").first
    expect(option).to_contain_text("Run road, all sessions to ")
    auto = re.match(r"★ (.*?) — ", option.inner_text()).group(1)
    name_row = app.locator(".m-views .m-kv tr", has_text="Name")
    expect(name_row).to_contain_text(auto)

    app.get_by_role("button", name="Rename…").click()
    box = app.locator(".dialog input[type=text]")
    expect(box).to_have_value(auto)
    box.fill("  Autumn base  ")
    app.locator(".dialog").get_by_role("button", name="OK").click()
    expect(option).to_contain_text("★ Autumn base — 4 sessions")
    expect(name_row).to_contain_text("Autumn base")
    expect(app.locator(".m-fitsel")).to_have_attribute("title", re.compile("Autumn base"))

    app.get_by_role("button", name="Rename…").click()
    app.locator(".dialog input[type=text]").fill("")
    app.locator(".dialog").get_by_role("button", name="OK").click()
    expect(option).to_contain_text(f"★ {auto} — ")
    expect(name_row).to_contain_text(auto)

    # Cancel changes nothing
    app.get_by_role("button", name="Rename…").click()
    app.locator(".dialog input[type=text]").fill("Not this")
    app.locator(".dialog").get_by_role("button", name="Cancel").click()
    expect(option).to_contain_text(f"★ {auto} — ")
