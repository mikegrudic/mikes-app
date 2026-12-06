"""Road + trail's options in the Fit form (Separate grade curves, and with it Trail effort factor s_t), and the
Parameters view of a fit with s_t."""

import importlib.util
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)
_spec = importlib.util.spec_from_file_location(
    "trail_scale_jobs", Path(__file__).parents[1] / "jobs" / "test_trail_scale.py"
)
ts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ts)

SHOTS = os.environ.get("MIKES_APP_SHOTS")  # a folder to save screenshots in, when set


def open_model(page):
    page.get_by_role("tab", name="Data and Modeling", exact=True).click()
    page.locator(".m-left tbody tr:not(.empty)").first.wait_for()


@pytest.fixture
def model(app, tmp_path):
    """The Model tab, 1100 x 700, on synthetic road and trail runs."""
    ts.seed_scaled(tmp_path / "data", n=3)
    app.set_viewport_size({"width": 1100, "height": 700})
    open_model(app)
    return app


def test_fit_form_options(model):
    form = model.locator(".m-form")
    separate = form.locator(".m-check", has_text="Separate grade curves")
    scale = form.locator(".m-check", has_text="Trail effort factor s_t")
    expect(separate).to_be_hidden()  # Road
    form.locator("select[name=surface]").select_option("both")
    expect(separate).to_be_visible()
    expect(separate.locator("input")).not_to_be_checked()
    expect(scale).to_be_hidden()
    separate.locator("label").click()  # the box itself is drawn by its label
    expect(scale).to_be_visible()
    scale.locator("label").click()
    model.reload()  # remembered
    open_model(model)
    expect(separate.locator("input")).to_be_checked()
    expect(scale.locator("input")).to_be_checked()
    form.locator("select[name=kind]").select_option("single")
    form.locator("input[type=number]").nth(1).fill("0")  # the jackknife instead of the bootstrap
    model.get_by_role("button", name="Fit", exact=True).click()
    model.wait_for_function("document.querySelectorAll('.m-fitsel option[value]:not([value=\"\"])').length === 1",
                            timeout=120_000)  # fmt: skip
    model.get_by_role("tab", name="Parameters").click()
    model.locator(".m-eqmath [data-param=s_t]").first.wait_for()
    assert "Trail effort at flat (× road)" in model.locator(".m-views").inner_text()
    # unticking Separate grade curves hides s_t, whose box keeps its tick for next time
    separate.locator("label").click()
    expect(scale).to_be_hidden()
    form.locator("select[name=surface]").select_option("road")
    expect(separate).to_be_hidden()


def test_parameters_view_with_s_t(model, tmp_path):
    from mikes_app.jobs.kinds import fit as fit_kind

    fit_kind.run(mu.Ctx(tmp_path / "data", {**ts.BOTH, "separate_curves": True, "trail_scale": True}))
    model.reload()
    open_model(model)
    model.get_by_role("tab", name="Parameters").click()
    model.locator(".m-eqmath [data-param=s_t]").first.wait_for()
    assert model.locator(".m-eq .katex-error").count() == 0
    assert model.locator(".m-eqlist .m-eqsym .katex").count() == 13  # the baseline and 12 parameters
    text = model.locator(".m-views").inner_text()
    for want in ("Trail effort at flat (× road)", "s_t = 1: trail costs as much as road",
                 "trail effort factor s_t", "Steady HR at 10:00 /mi GAP, trail"):  # fmt: skip
        assert want in text, want
    row = model.locator(".m-tbl tbody tr", has_text="Trail effort at flat")
    assert "–" in row.inner_text()  # its 68 % interval
    if SHOTS:
        model.screenshot(path=str(Path(SHOTS) / "trail_scale_equations.png"))
        model.get_by_text("s_t = 1: trail costs as much as road").scroll_into_view_if_needed()
        model.screenshot(path=str(Path(SHOTS) / "trail_scale_parameters.png"))
