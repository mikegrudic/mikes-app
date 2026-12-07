"""Profile > Delete all fits…: nothing happens on a click; holding the button down deletes every fit."""

import importlib.util
from pathlib import Path

import httpx
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)


def fits(app):
    return httpx.get(app.base + "/api/p/me/fits").json()["fits"]


def test_delete_all_fits_needs_the_button_held(app, tmp_path):
    from mikes_app.jobs.kinds import fit as fit_kind

    ids, _ = mu.seed(tmp_path / "data")
    params = {"ids": ids[2:], "slow": False, "n_boot": 0, "compare": False, "window": {"kind": "single"}}
    fit_kind.run(mu.Ctx(tmp_path / "data", params))
    assert len(fits(app)) == 2
    app.reload()
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    expect(app.locator(".m-fitsel option")).to_have_count(2)

    app.locator("#menubar").get_by_text("Profile", exact=True).click()
    app.get_by_role("menuitem", name="Delete all fits…").click()
    dialog = app.locator(".dialog", has_text="Delete all 2 fits")
    expect(dialog).to_contain_text("2 run")
    hold = dialog.get_by_role("button", name="Hold to delete all fits")
    hold.click()  # a press, let go at once
    app.wait_for_timeout(2500)
    assert len(fits(app)) == 2 and dialog.is_visible()

    box = hold.bounding_box()
    app.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    app.mouse.down()
    app.wait_for_timeout(2300)
    app.mouse.up()
    expect(dialog).to_have_count(0)
    assert fits(app) == []
    expect(app.locator(".m-fitsel option")).to_have_text("No fits yet: press Fit")
