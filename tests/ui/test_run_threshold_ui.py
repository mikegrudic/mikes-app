"""The Fit form's Threshold p_d for runs: shown and unticked by default, sent with every run fit request as fit_p_d,
remembered once changed, and a box of its own, apart from the rides' one."""

import importlib.util
import json
from datetime import timedelta
from pathlib import Path

import pytest
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)

RUN_BOX = "input[id^=m-fit_p_d-]"
RIDE_BOX = "input[id^=m-threshold-]"


@pytest.fixture
def model(app, tmp_path):
    """The Model tab over four runs and two rides."""
    root = tmp_path / "data"
    mu.fx.seed_runs(root, "me", 4)
    mu.fx.A.add_files(root, "me", [(f"{60 + i}_ACTIVITY.fit", mu.fx.synth_ride(i, mu.fx.T0 + timedelta(days=i)))
                                   for i in range(2)])  # fmt: skip
    app.set_viewport_size({"width": 1100, "height": 700})
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    app.locator(".m-form select[name=kind]").select_option("single")  # every session: the runs are old
    return app


def fit_request(page):
    """Click Fit and return the params of the fit job it starts."""
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/api/p/me/jobs")) as req:
        page.get_by_role("button", name="Fit", exact=True).click()
    body = json.loads(req.value.post_data)
    assert body["kind"] == "fit"
    return body["params"]


def tick(page, box):
    page.locator(f".m-form {box} + label").click()  # the box itself is drawn by its label


def test_the_run_box_is_shown_unticked_sent_and_remembered(model):
    run, ride = model.locator(RUN_BOX), model.locator(RIDE_BOX)
    shown = model.locator(".m-form .m-check", has=run)
    expect(shown).to_be_visible()
    expect(shown).to_contain_text("Threshold p_d")
    expect(run).not_to_be_checked()
    expect(model.locator(".m-form .m-check", has=ride)).to_be_attached()
    expect(model.locator(".m-form .m-check", has=ride)).to_be_hidden()
    assert "p_d = 0" in shown.get_attribute("title")
    p = fit_request(model)
    assert p["fit_p_d"] is False and p["threshold"] is False
    tick(model, RUN_BOX)
    expect(run).to_be_checked()
    assert fit_request(model)["fit_p_d"] is True
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    expect(model.locator(RUN_BOX)).to_be_checked()  # remembered


def test_the_rides_box_does_not_carry_over(model):
    model.locator("select[name=sport]").select_option("ride")
    expect(model.locator(".m-form .m-check", has=model.locator(RUN_BOX))).to_be_attached()
    expect(model.locator(".m-form .m-check", has=model.locator(RUN_BOX))).to_be_hidden()
    tick(model, RIDE_BOX)
    p = fit_request(model)
    assert p["threshold"] is True and p["fit_p_d"] is None
    model.locator("select[name=sport]").select_option("run")
    expect(model.locator(RUN_BOX)).not_to_be_checked()
    assert fit_request(model)["fit_p_d"] is False
