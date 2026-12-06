"""The Fit form's τ depends on HR: ticked by default, sent with every fit request, remembered once changed, and for
rides marked as replacing τ↓; and the Parameters view of run and ride fits made with it."""

import importlib.util
import json
import os
from datetime import timedelta
from pathlib import Path

import pytest
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)

SHOTS = os.environ.get("MIKES_APP_SHOTS")  # a folder to save screenshots in, when set


@pytest.fixture
def model(app, tmp_path):
    """The Model tab, 1100 x 700, over four runs and four rides, each fitted with τ depends on HR."""
    from mikes_app.jobs.kinds import fit as fit_kind

    root = tmp_path / "data"
    ids = mu.fx.seed_runs(root, "me", 4)
    rides = [(f"{60 + i}_ACTIVITY.fit", mu.fx.synth_ride(i, mu.fx.T0 + timedelta(days=i), h=88.0 + 2 * i))
             for i in range(4)]
    mu.fx.A.add_files(root, "me", rides)
    p = {"slow": False, "n_boot": 0, "cv": False, "compare": False, "window": {"kind": "single"}, "tau_hr": True}
    fit_kind.run(mu.Ctx(root, {**p, "ids": ids}))
    fit_kind.run(mu.Ctx(root, {**p, "sport": "ride", "ids": ["60", "61", "62", "63"]}))
    app.set_viewport_size({"width": 1100, "height": 700})
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    return app


def fit_request(page):
    """Click Fit and return the params of the fit job it starts."""
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/api/p/me/jobs")) as req:
        page.get_by_role("button", name="Fit", exact=True).click()
    body = json.loads(req.value.post_data)
    assert body["kind"] == "fit"
    return body["params"]


def test_the_box_is_ticked_by_default_sent_and_remembered(model):
    box = model.get_by_label("τ depends on HR")
    note = model.locator(".m-form .muted", has_text="in place of τ↓")
    expect(box).to_be_checked()
    expect(note).to_be_hidden()
    tip = model.locator(".m-form .m-check", has=box).get_attribute("title")
    assert "τ(HR) = τ · exp(β_τ (HR − 145) / 10)" in tip and "τ↓" not in tip
    model.locator(".m-form select[name=kind]").select_option("single")  # every session: the runs are old
    assert fit_request(model)["tau_hr"] is True
    # rides: it replaces τ↓, as the note and the tooltip say
    model.locator("select[name=sport]").select_option("ride")
    expect(note).to_be_visible()
    assert "replaces τ↓" in model.locator(".m-form .m-check", has=box).get_attribute("title")
    model.locator(".m-form label", has_text="τ depends on HR").click()  # the box itself is drawn by its label
    expect(box).not_to_be_checked()
    assert fit_request(model)["tau_hr"] is False
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    expect(model.get_by_label("τ depends on HR")).not_to_be_checked()  # remembered


def shot(page, name):
    if SHOTS:
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


@pytest.mark.parametrize("sport", ["run", "ride"])
def test_parameters_view_shows_tau_of_hr(model, sport):
    if sport == "ride":
        model.locator("select[name=sport]").select_option("ride")
    model.get_by_role("tab", name="Parameters").click()
    model.locator(".m-eqmath [data-param=beta_tau]").first.wait_for()
    assert model.locator(".m-eq .katex-error").count() == 0
    assert model.locator(".m-eqmath [data-param=tau_dn]").count() == 0
    text = model.locator(".m-views").inner_text()
    for want in ("HR dependence of τ (per 10 bpm)", "Fast time constant at 145 bpm (s)",
                 "τ is the fast time constant at 145 bpm", "τ depends on HR"):  # fmt: skip
        assert want in text, want
    assert ("It replaces τ↓" in text) == (sport == "ride")
    beta = model.locator(".m-eqlist [data-param=beta_tau] [style*=color]").first
    assert beta.evaluate("e => getComputedStyle(e).color") == "rgb(168, 74, 18)"
    shot(model, f"tau_hr_parameters_{sport}")
