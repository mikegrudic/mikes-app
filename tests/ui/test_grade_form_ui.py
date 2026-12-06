"""The Fit form's Linear on steep grades: ticked by default for runs, hidden for rides, sent with every run fit
request, remembered once changed; and the Parameters and Grade adjustment views of a fit made with it, on steep
synthetic runs."""

import importlib.util
import json
import os
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from hrmodel.models import GRADE_FORMS, RunGapModel
from hrmodel.sessions import make_session
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)

SHOTS = os.environ.get("MIKES_APP_SHOTS")  # a folder to save screenshots in, when set
NEW = GRADE_FORMS[1]
LABEL = "Linear on steep grades"
THETA = np.array([12.0, 45.0, 0.0, 2.5, 600.0, 3.5, 20.0, 16.0])


def steep_run(seed, start, minutes=100, step=2.0):
    """FIT bytes of a hilly run up and down to ±45 %, slower on the steep, HR from the new form at THETA."""
    rng = np.random.default_rng(seed)
    t = np.arange(0, minutes * 60, step)
    period = 1500.0 + 100 * seed
    g = 45 * (2 / np.pi) * np.arcsin(np.sin(2 * np.pi * t / period + rng.uniform(0, 6)))  # triangle wave
    model = RunGapModel(grade_form=NEW)
    v = 3.0 / model.grade_factor(THETA, g) ** 0.6 * np.repeat(rng.uniform(0.9, 1.1, len(t) // 90 + 1), 90)[: len(t)]
    alt = 2500 + np.r_[0, np.cumsum(g[1:] / 100 * v[1:] * step)]  # slower up than down: it drifts lower
    hr = np.full(len(t), np.nan)
    hr[0] = 110.0
    s = make_session(t, hr, {"v": v, "g": g})
    hr = model.predict(THETA, np.full(len(t), 95.0 + seed), s) + rng.normal(0, 0.5, len(t))
    hr[0] = 110.0
    return mu.fx.activity_fit(t, hr, start=start, sport="running", sub_sport="trail", speed=v, altitude=alt)


@pytest.fixture
def model(app, tmp_path):
    """The Model tab, 1100 x 700, over six steep runs fitted with the new form and two rides."""
    from mikes_app.jobs.kinds import fit as fit_kind

    root = tmp_path / "data"
    runs = [(f"{80 + i}_ACTIVITY.fit", steep_run(i, mu.fx.T0 + timedelta(days=2 * i))) for i in range(6)]
    ids = [r["id"] for r in mu.fx.A.add_files(root, "me", runs)["added"]]
    rides = [(f"{60 + i}_ACTIVITY.fit", mu.fx.synth_ride(i, mu.fx.T0 + timedelta(days=i))) for i in range(2)]
    mu.fx.A.add_files(root, "me", rides)
    p = {"slow": False, "n_boot": 0, "cv": False, "compare": False, "window": {"kind": "single"}, "tau_hr": True,
         "grade_form": NEW, "name": "Steep trail"}  # fmt: skip
    fit_kind.run(mu.Ctx(root, {**p, "ids": ids}))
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


def shot(page, name):
    if SHOTS:
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def test_the_box_is_ticked_for_runs_sent_and_remembered(model):
    box = model.get_by_label(LABEL)
    shown = model.locator(".m-form .m-check", has=box)  # the input itself is drawn by its label
    expect(box).to_be_checked()
    expect(shown).to_be_visible()
    tip = model.locator(".m-form .m-check", has=box).get_attribute("title")
    assert "25 %" in tip and "quadratic" in tip
    model.locator(".m-form select[name=kind]").select_option("single")  # every session: the runs are old
    assert fit_request(model)["grade_form"] == NEW
    model.locator(".m-form label", has_text=LABEL).click()  # the box itself is drawn by its label
    expect(box).not_to_be_checked()
    assert fit_request(model)["grade_form"] == "quad"
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    expect(model.get_by_label(LABEL)).not_to_be_checked()  # remembered
    model.locator("select[name=sport]").select_option("ride")
    expect(model.locator(".m-form .m-check", has=model.get_by_label(LABEL))).to_be_hidden()  # rides: no grade factor
    assert fit_request(model)["grade_form"] is None


def test_parameters_view_shows_the_form(model):
    model.get_by_role("tab", name="Parameters").click()
    model.locator(".m-eqmath [data-param=b]").first.wait_for()
    assert model.locator(".m-eq .katex-error").count() == 0
    text = model.locator(".m-views").inner_text()
    assert "linear on steep grades" in text and "Linear on steep grades: the grade factor is" in text
    tex = model.locator(".m-eqmath annotation").first.text_content()  # the TeX KaTeX drew
    assert tex.count("q(g)") == 3 and "0.0625" in tex  # f(g) uses q(g) on each side; q(g) is defined
    shot(model, "grade_form_parameters")


def test_grade_adjustment_view_shows_the_form(model):
    model.get_by_role("tab", name="Grade adjustment").click()
    model.locator(".m-curve canvas").first.wait_for()
    model.locator(".m-minutes canvas").first.wait_for()
    note = model.locator(".m-views .toolbar .muted").first.inner_text()
    assert "Linear past ±25 %" in note
    lo, hi = (float(x.strip("%+")) for x in note.split("Data cover ")[1].split(".")[0].split(" to "))
    assert lo <= -30 and hi >= 30  # the straight parts show
    shot(model, "grade_form_grade_adjustment")
