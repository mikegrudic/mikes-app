"""Road + trail's option in the Fit form, Separate grade curves, with no trail effort factor s_t beside it any more,
and the Parameters view of the joint fit it makes."""

import importlib.util
import json
from pathlib import Path

import pytest
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location(
    "joint_jobs", Path(__file__).parents[1] / "jobs" / "test_joint_surfaces.py"
)
jj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jj)


def open_model(page):
    page.get_by_role("tab", name="Data and Modeling", exact=True).click()
    page.locator(".m-left tbody tr:not(.empty)").first.wait_for()


@pytest.fixture
def model(app, tmp_path):
    """The Model tab, 1100 x 700, on synthetic road and trail runs."""
    jj.seed_joint(tmp_path / "data", n=3)
    app.set_viewport_size({"width": 1100, "height": 700})
    open_model(app)
    return app


def test_fit_form_options(model):
    form = model.locator(".m-form")
    separate = form.locator(".m-check", has_text="Separate grade curves")
    expect(separate).to_be_hidden()  # Road
    form.locator("select[name=surface]").select_option("both")
    expect(separate).to_be_visible()
    expect(separate.locator("input")).not_to_be_checked()
    separate.locator("label").click()  # the box itself is drawn by its label
    expect(form.locator(".m-check", has_text="Trail effort factor")).to_have_count(0)
    model.reload()  # remembered
    open_model(model)
    expect(separate.locator("input")).to_be_checked()
    form.locator("select[name=kind]").select_option("single")
    form.locator("input[type=number]").nth(1).fill("0")  # the jackknife instead of the bootstrap
    with model.expect_request(lambda r: r.method == "POST" and r.url.endswith("/api/p/me/jobs")) as req:
        model.get_by_role("button", name="Fit", exact=True).click()
    params = json.loads(req.value.post_data)["params"]
    assert params["separate_curves"] is True and "trail_scale" not in params
    model.wait_for_function("document.querySelectorAll('.m-fitsel option[value]:not([value=\"\"])').length === 1",
                            timeout=120_000)  # fmt: skip
    model.get_by_role("tab", name="Parameters").click()
    model.locator(".m-eqmath [data-param=a_t]").first.wait_for()
    assert model.locator(".m-eq .katex-error").count() == 0
    assert model.locator(".m-eqmath [data-param=s_t]").count() == 0
    separate.locator("label").click()
    form.locator("select[name=surface]").select_option("road")
    expect(separate).to_be_hidden()
