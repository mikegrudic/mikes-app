"""A joint road + trail fit on the Model tab: the Parameters view's two grade curves, per-surface derived
quantities and held-out errors, and the Grade adjustment view's two curves, each published on its own."""

import importlib.util
import os
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)
_spec = importlib.util.spec_from_file_location(
    "joint_jobs", Path(__file__).parents[1] / "jobs" / "test_joint_surfaces.py"
)
jj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jj)

SHOTS = os.environ.get("MIKES_APP_SHOTS")  # a folder to save screenshots in, when set


@pytest.fixture
def model(app, tmp_path):
    """The Model tab, 1100 x 700, with a joint fit of synthetic road and trail runs selected."""
    from mikes_app.jobs.kinds import fit as fit_kind

    root = tmp_path / "data"
    jj.seed_joint(root)
    params = {"surface": "both", "slow": False, "n_boot": 0, "window": {"kind": "single", "until": jj.UNTIL}}
    app.fid = fit_kind.run(mu.Ctx(root, params))["fit_id"]
    app.set_viewport_size({"width": 1100, "height": 700})
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    return app


def shot(page, name):
    if SHOTS:
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def test_parameters_view_of_a_joint_fit(model):
    model.get_by_role("tab", name="Parameters").click()
    model.locator(".m-eqmath [data-param=a_t]").first.wait_for()
    assert model.locator(".m-eq .katex-error").count() == 0
    # the baseline and 11 parameters, each with its symbol
    assert model.locator(".m-eqlist .m-eqsym .katex").count() == 12
    a, a_t = (mu_color(model, f".m-eqlist [data-param={n}] [style*=color]") for n in ("a", "a_t"))
    assert a == "rgb(168, 43, 64)" and a_t == "rgb(204, 58, 82)"  # a crimson and a lighter one
    text = model.locator(".m-views").inner_text()
    for want in ("Steady HR at 10:00 /mi GAP, road", "Steady HR at 10:00 /mi GAP, trail", "Trail offset",
                 "Trail grade, linear term", "road + trail, a grade curve each",
                 "Derived quantities (at each surface’s typical baseline)"):  # fmt: skip
        assert want in text, want
    heads = model.locator(".m-cols .m-tbl thead").inner_text()
    assert "Road" in heads and "Trail" in heads  # held-out RMS per surface
    model.locator(".m-resp canvas").first.wait_for()
    assert model.locator(".m-plothead.m-h4", has_text="Steady-state heart rate on road").count() == 1
    shot(model, "joint_parameters")
    model.locator("h4", has_text="Derived quantities").scroll_into_view_if_needed()
    shot(model, "joint_parameters_derived")


def test_grade_adjustment_view_shows_and_publishes_both_curves(model):
    model.get_by_role("tab", name="Grade adjustment").click()
    model.locator(".m-curve canvas").first.wait_for()
    model.locator(".m-minutes canvas").first.wait_for()
    keys = model.locator(".m-plothead.m-h4", has_text="Grade factor").locator(".m-keys").inner_text()
    assert "road" in keys and "trail" in keys
    cover = model.locator(".m-views .toolbar .muted").first.inner_text()  # each curve's grades
    assert "road" in cover and "; trail" in cover
    shot(model, "joint_grade_adjustment")
    model.get_by_role("button", name="Publish trail curve…").click()
    dialog = model.locator(".dialog")
    assert dialog.locator("select").input_value() == "trail"
    assert dialog.locator("input[type=text]").input_value().endswith(", trail curve")
    dialog.get_by_role("button", name="Publish").click()
    model.get_by_text("(trail curve)").wait_for()
    row = model.locator(".m-row", has_text="(trail curve)")
    assert "current trail" in row.inner_text() and row.get_by_role("button", name="Set current trail").is_disabled()


def mu_color(page, selector):
    return page.locator(selector).first.evaluate("el => getComputedStyle(el).color")
