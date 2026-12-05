"""Model > Sessions: a drag across a session's plots offers to zoom to the stretch or flag it as bad data; flagged
stretches are hatched on every plot, listed beside them, marked in the session tables, and can be removed."""

import importlib.util
import re
from pathlib import Path

import httpx
from playwright.sync_api import expect

TESTS = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


model_ui = _load("model_ui", TESTS / "ui" / "test_model_ui.py")
zoom_ui = _load("zoom_ui", TESTS / "ui" / "test_readout_zoom_ui.py")
model = model_ui.model  # the fixture
drag, x_range = zoom_ui.drag, zoom_ui.x_range
PLOTS = (".m-hr", ".m-res", ".m-s-in .m-in", ".m-s-grade .m-in")


def open_in_sample(page):
    page.set_viewport_size({"width": 1400, "height": 900})
    page.get_by_role("tab", name="Sessions").click()
    page.locator(".m-perf tbody tr", has_text="in-sample").first.click()
    page.locator(".m-sessplots .uplot").nth(3).wait_for()
    page.wait_for_timeout(200)  # the charts follow their boxes on the next frame


def spans(page, sel):
    return page.locator(sel).first.evaluate("e => e.chart.spans()")


# Gray pixels in a 6 px column of the plot at x: the hatch puts one in every row.
GRAY = """(e, xv) => {
  const u = e.chart.u, b = u.bbox, px = Math.round(u.valToPos(xv, 'x', true));
  const d = u.ctx.getImageData(px - 3, b.top, 6, b.height).data;
  let n = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i] === 128 && d[i + 1] === 128 && d[i + 2] === 128) n++;
  return [n, b.height];
}"""


def test_flag_a_stretch_see_it_hatched_and_remove_it(model):
    open_in_sample(model)
    expect(model.locator(".m-sessbad")).to_contain_text("Nothing flagged.")
    full = x_range(model, ".m-hr")
    drag(model, ".m-hr", 0.3, 0.45)
    menu = model.locator(".popup-menu")
    expect(menu.locator("li").first).to_have_text(re.compile(r"Zoom to \d+:\d\d–\d+:\d\d"))
    assert x_range(model, ".m-hr") == full  # the drag alone does not zoom
    menu.get_by_text("Flag as bad data…").click()
    dlg = model.locator(".dialog")
    dlg.locator("input[type=text]").fill("strap lost contact")
    dlg.get_by_role("button", name="Flag").click()

    listed = model.locator(".m-badlist tr")
    expect(listed).to_have_count(1)
    expect(listed).to_contain_text("strap lost contact")
    expect(listed).to_contain_text(re.compile(r"\d+:\d\d–\d+:\d\d \(\d+:\d\d\)"))
    expect(model.locator(".m-sesshead .m-badnote")).to_contain_text("Flags differ from the fit's")
    model.wait_for_timeout(200)
    ((x0, x1),) = spans(model, ".m-hr")
    lo, hi = full
    assert lo + 0.28 * (hi - lo) < x0 < x1 < lo + 0.47 * (hi - lo)
    for sel in PLOTS:
        assert spans(model, sel) == [[x0, x1]], sel
    inside, h = model.locator(".m-hr").first.evaluate(GRAY, (x0 + x1) / 2)
    outside, _ = model.locator(".m-hr").first.evaluate(GRAY, x0 - (x1 - x0) / 2)
    assert inside >= 0.8 * h and inside > 2 * outside  # hatched in, not out

    # the session tables mark it; the fit, made before the flag, differs from it
    aid = model.locator(".m-perf tbody tr.highlighted").first
    expect(aid).to_contain_text("flags differ")
    expect(aid.locator(".m-badmark")).to_have_count(1)
    expect(model.locator(".m-left tbody tr .m-badmark")).to_have_count(1)
    stored = [a for a in httpx.get(f"{model.base}/api/p/me/activities").json()["activities"] if a["bad"]]
    assert len(stored) == 1 and stored[0]["bad"][0]["reason"] == "strap lost contact"
    assert abs(stored[0]["bad"][0]["from"] / 60 - x0) < 0.01

    # it stays after a reload
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    open_in_sample(model)
    expect(model.locator(".m-badlist tr")).to_have_count(1)

    # and goes again
    model.locator(".m-badlist").get_by_role("button", name="Remove").click()
    expect(model.locator(".m-sessbad")).to_contain_text("Nothing flagged.")
    expect(model.locator(".m-perf tbody tr.highlighted")).not_to_contain_text("flags differ")
    expect(model.locator(".m-left tbody tr .m-badmark")).to_have_count(0)
    model.wait_for_timeout(200)
    assert spans(model, ".m-hr") == []


def test_a_drag_still_zooms_by_way_of_the_menu(model):
    open_in_sample(model)
    full = x_range(model, ".m-hr")
    drag(model, ".m-res", 0.2, 0.5)  # any of the session's plots
    model.locator(".popup-menu li", has_text="Zoom to").click()
    lo, hi = x_range(model, ".m-hr")
    assert full[0] < lo < hi < full[1]
    assert x_range(model, ".m-res") == [lo, hi] and x_range(model, ".m-s-grade .m-in") == [lo, hi]
    model.locator(".m-hr .u-over").dblclick()
    assert x_range(model, ".m-hr") == full

    # Escape leaves the menu, the range and the selection alone
    drag(model, ".m-hr", 0.4, 0.6)
    expect(model.locator(".popup-menu")).to_be_visible()
    model.keyboard.press("Escape")
    expect(model.locator(".popup-menu")).to_be_hidden()
    assert x_range(model, ".m-hr") == full
    assert model.locator(".m-hr").first.evaluate("e => e.chart.u.select.width") == 0
    assert httpx.get(f"{model.base}/api/p/me/activities").json()["activities"][0]["bad"] == []


def test_a_stretch_found_automatically_is_shown_as_such(model, tmp_path):
    """A heart rate no person reaches is left out like a flag, listed and hatched as automatic, and cannot be
    removed."""
    from datetime import timedelta

    fx = model_ui.fx
    from mikes_app.store import activities as A

    def glitch(t, hr, v):
        hr[(t >= 300) & (t < 330)] = 252.0
        return hr, v

    raw = fx.synth_run(77, fx.T0 + timedelta(days=30), corrupt=glitch)
    (row,) = A.add_files(tmp_path / "data", "me", [("9400_ACTIVITY.fit", raw)])["added"]
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.set_viewport_size({"width": 1400, "height": 900})
    model.get_by_role("tab", name="Sessions").click()
    perf = model.locator(".m-perf tbody tr", has_text=row["start"][:10])
    perf.first.wait_for()
    expect(perf.first).to_contain_text("1")  # the Bad column counts it
    expect(perf.first.locator(".m-badmark")).to_have_count(1)
    perf.first.click()
    model.locator(".m-sessplots .uplot").nth(3).wait_for()
    listed = model.locator(".m-badlist tr")
    expect(listed).to_have_count(1)
    expect(listed).to_contain_text("automatic: heart rate 252 bpm")
    expect(listed).to_contain_text("4:55–5:33")
    expect(listed.get_by_role("button", name="Remove")).to_have_count(0)
    expect(model.locator(".m-s-hr .m-keys")).to_contain_text("found automatically")
    model.wait_for_timeout(200)
    ((x0, x1, color),) = spans(model, ".m-hr")
    assert abs(x0 - 295 / 60) < 1e-6 and abs(x1 - 333 / 60) < 1e-6 and color == "#800000"
