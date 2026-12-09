"""Refit… and Add ticked to fit…: making a fit again in its place, as it is or with more sessions."""

import importlib.util
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)


@pytest.fixture
def model(app, tmp_path):
    """The Model tab with six runs and a fit made from the first four, ticked."""
    app.data = tmp_path / "data"
    app.ids, app.fid = mu.seed(app.data)
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    return app


def tick(page, aid):
    page.locator(f'.m-left label[for^="m-cb-{aid}-"]').click()


def test_add_ticked_makes_the_fit_again_in_its_place(model):
    add = model.get_by_role("button", name="Add ticked to fit…")
    option = model.locator(".m-fitsel option")
    expect(option).to_have_count(1)
    expect(option).to_contain_text(re.compile(r"^★ .* — 4 sessions"))
    name = re.match(r"★ (.*?) — ", option.inner_text()).group(1)
    expect(add).to_be_disabled()
    expect(add).to_have_attribute("title", re.compile("Tick the activities to add first"))

    tick(model, model.ids[1])  # one it has already, and the two it lacks
    for aid in model.ids[4:]:
        tick(model, aid)
    expect(add).to_be_enabled()
    add.click()
    box = model.locator(".dialog")
    expect(box).to_contain_text(f"Add 2 sessions to “{name}”?")
    expect(box).to_contain_text("takes the place of the stored fit")
    box.get_by_role("button", name="Cancel").click()
    expect(model.locator(".m-checked")).to_have_text("Fit uses the 3 ticked")  # nothing started, the ticks stay

    add.click()
    model.locator(".dialog").get_by_role("button", name="Add").click()
    expect(model.locator(".m-checked")).to_have_text("Fit uses the selection rules")
    expect(option).to_contain_text(re.compile(r"^★ .* — 6 sessions"), timeout=120_000)
    expect(option).to_have_count(1)
    assert model.evaluate("() => document.querySelector('.m-fitsel').value") == model.fid  # the same fit
    model.get_by_role("tab", name="Sessions").click()
    expect(mu.rows(model, ".m-perf").filter(has_text="in-sample")).to_have_count(6)


def test_a_fit_by_the_selection_rules_takes_no_ticks(model):
    from mikes_app.jobs.kinds import fit as fit_kind

    rules = {"slow": False, "n_boot": 0, "cv": False, "window": {"kind": "single"}}
    fid = fit_kind.run(mu.Ctx(model.data, rules))["fit_id"]
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.locator(".m-fitsel").select_option(fid)
    tick(model, model.ids[0])
    add = model.get_by_role("button", name="Add ticked to fit…")
    expect(add).to_be_disabled()
    expect(add).to_have_attribute("title", re.compile("selection rules"))
    model.locator(".m-fitsel").select_option(model.fid)  # the one made from ticked sessions
    expect(add).to_be_enabled()


def test_refit_makes_the_selected_fit_again_in_its_place(model):
    option = model.locator(".m-fitsel option")
    name = re.match(r"★ (.*?) — ", option.inner_text()).group(1)
    made = model.evaluate("() => fetch('/api/p/me/fits').then((r) => r.json()).then((d) => d.fits[0].created)")
    refit = model.get_by_role("button", name="Refit…")
    expect(refit).to_be_enabled()
    refit.click()
    box = model.locator(".dialog")
    expect(box).to_contain_text(f"Refit “{name}”?")
    expect(box).to_contain_text("from its 4 ticked sessions")
    box.get_by_role("button", name="Cancel").click()
    assert model.evaluate("() => fetch('/api/p/me/fits').then((r) => r.json()).then((d) => d.fits[0].created)") == made

    model.wait_for_timeout(1100)  # a fit's time of making is kept to the second
    refit.click()
    model.locator(".dialog").get_by_role("button", name="Refit", exact=True).click()
    model.wait_for_function(
        "(made) => fetch('/api/p/me/fits').then((r) => r.json()).then((d) => d.fits.length === 1 && d.fits[0].created > made)",
        arg=made, timeout=120_000,
    )  # fmt: skip
    expect(option).to_have_count(1)
    expect(option).to_contain_text(re.compile(r"^★ .* — 4 sessions"))
    assert model.evaluate("() => document.querySelector('.m-fitsel').value") == model.fid
