"""Each session fitted alone, in the Sessions and Trends views."""

import importlib.util
from pathlib import Path

from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)


def test_a_session_shows_its_own_fit_and_trends_shows_them_all(app, tmp_path):
    mu.seed(tmp_path / "data")
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.get_by_role("tab", name="Sessions").click()
    perf = mu.rows(app, ".m-perf")
    perf.first.wait_for()
    expect(app.locator(".m-perf thead th", has_text="Alone")).to_be_visible()
    row = perf.filter(has_text="in-sample").first
    assert float(row.locator("td:nth-child(8)").inner_text()) > 0  # the Alone column
    assert perf.filter(has_text="out-of-sample").first.locator("td:nth-child(8)").inner_text() == ""
    row.click()
    app.locator(".m-hr canvas").first.wait_for()
    box = app.locator(".m-sessown fieldset")
    expect(box).to_contain_text("Fitted alone")
    expect(box).to_contain_text("HR per unit effort (k)")
    expect(box).to_contain_text("the fit's")
    expect(app.locator(".m-sessions, .m-views").first).to_contain_text("Alone − measured")
    perf.filter(has_text="out-of-sample").first.click()
    expect(app.locator(".m-sessown fieldset")).to_have_count(0)

    app.get_by_role("tab", name="Trends").click()
    app.locator(".m-runs canvas").first.wait_for()
    pick = app.get_by_label("Quantity by session")
    expect(pick.locator("option").first).to_have_text("Steady HR at 10:00 /mi GAP")
    expect(app.locator(".m-views")).to_contain_text("Each session fitted alone: its own k and baseline")
    app.locator(".m-views label", has_text="Raw parameters").first.click()
    expect(app.get_by_label("Quantity by session").locator("option").first).to_have_text("HR per unit effort (k)")
    app.locator(".m-runs canvas").first.wait_for()
