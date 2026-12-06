"""The Parameters view's Equations panel: rendered by KaTeX, each parameter in one colour across the tab's views,
and folding away."""

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)

K_RGB = "rgb(15, 100, 191)"  # k's colour, #0f64bf


@pytest.fixture
def model(app, tmp_path):
    """The Model tab, 1100 x 700, on synthetic runs with a fit and a rolling fit of them (selected)."""
    from mikes_app.jobs.kinds import rolling_fit

    root = tmp_path / "data"
    _, fid = mu.seed(root)
    p = {"slow": False, "window": {"kind": "boxcar", "days": 6, "until": "2026-09-12"},
         "grid": {"from": "2026-09-06", "step_days": 3}}  # fmt: skip
    app.rolling = rolling_fit.run(mu.Ctx(root, p))["fit_id"]
    app.set_viewport_size({"width": 1100, "height": 700})
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    app.fid = fid
    return app


def color_of(page, selector):
    """Computed text colour of the first element matching selector."""
    return page.locator(selector).first.evaluate("el => getComputedStyle(el).color")


def test_equations_render_in_the_parameters_colours(model):
    model.get_by_role("tab", name="Parameters").click()
    sym = model.locator(".m-eqmath [data-param=k]")
    sym.wait_for()
    assert model.locator(".m-eqmath .katex-display").count() == 1
    assert model.locator(".m-eq .katex-error").count() == 0
    # the list renders a symbol for the baseline and each of the 8 parameters
    assert model.locator(".m-eqlist .m-eqsym .katex").count() == 9
    shown = model.locator(".m-eq").evaluate(
        "el => [...el.querySelectorAll('.katex-html')].map((k) => k.innerText).join(' ')")  # fmt: skip
    assert shown and "\\" not in shown and "@" not in shown  # no LaTeX source left visible
    assert sym.evaluate("el => getComputedStyle(el.querySelector('[style*=color]')).color") == K_RGB
    assert color_of(model, ".m-eqlist [data-param=k] [style*=color]") == K_RGB
    assert color_of(model, ".m-tbl .m-pname") == K_RGB  # k is the table's first row
    assert model.locator(".m-tbl .m-pname").first.inner_text().strip() == "k"
    # the table and the response plot keep their room at 1100 x 700 with the panel open
    table = model.locator(".m-tbl", has=model.locator(".m-pname")).bounding_box()
    assert table["y"] + table["height"] <= 700
    model.locator(".m-resp canvas").first.wait_for()
    assert model.locator(".m-resp").bounding_box()["height"] >= 150


def test_a_raw_parameter_trend_is_drawn_in_its_colour(model):
    model.select_option(".m-fitsel", model.rolling)
    model.get_by_role("tab", name="Trends").click()
    model.locator(".m-roll canvas").first.wait_for()
    model.locator(".m-views label", has_text="Raw parameters").click()  # 98.css hides the box itself
    model.locator(".m-views .toolbar select").first.select_option("k")
    model.wait_for_function(
        "() => getComputedStyle(document.querySelector('.m-views .toolbar .m-swatch.line')).borderTopColor"
        f" === '{K_RGB}'"
    )  # fmt: skip
    # the line's whisker squares are drawn in that colour
    n = model.locator(".m-roll canvas").first.evaluate("""c => {
        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        let n = 0;
        for (let i = 0; i < d.length; i += 4) if (d[i] === 15 && d[i + 1] === 100 && d[i + 2] === 191) n++;
        return n;
    }""")
    assert n >= 25  # three windows, a 5 x 5 square each at least


def test_the_panel_folds_and_stays_folded(model):
    model.get_by_role("tab", name="Parameters").click()
    model.locator(".m-eqmath .katex").first.wait_for()
    model.locator(".m-eqhead .m-fold").click()
    model.locator(".m-eqbox").wait_for(state="detached")
    assert model.locator(".m-eqhead").is_visible()
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.get_by_role("tab", name="Parameters").click()
    model.locator(".m-eqhead").wait_for()
    model.locator(".m-resp canvas").first.wait_for()
    assert model.locator(".m-eqbox").count() == 0
    model.locator(".m-eqhead .m-fold").click()
    model.locator(".m-eqmath .katex").first.wait_for()


def test_the_desktop_windows_smoothing_leaves_the_equations_their_own(model):
    # the window smooths the pixel font (desktop.SMOOTHING_CSS); KaTeX keeps the panel's own antialiasing
    from mikes_app.desktop import SMOOTHING_CSS

    model.get_by_role("tab", name="Parameters").click()
    model.locator(".m-eqmath .katex").first.wait_for()
    smoothing = "sel => getComputedStyle(document.querySelector(sel)).webkitFontSmoothing"
    assert model.evaluate(smoothing, ".m-tbl") == "none"  # 98.css, before
    model.add_style_tag(content=SMOOTHING_CSS)
    for sel in (".m-tbl", ".menubar .menu-title", "body"):
        assert model.evaluate(smoothing, sel) == "auto", sel
    for sel in (".m-eq .katex", ".m-eq .katex .mord"):
        assert model.evaluate(smoothing, sel) == "antialiased", sel
