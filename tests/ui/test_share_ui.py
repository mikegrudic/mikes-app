"""Share image… in the Sessions view's activity box: a 1080 x 1350 PNG of the run, drawn and saved as a download, on
a screen of either pixel ratio; no button for a ride."""

import importlib.util
import re
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)
fx = mu.fx

VGA = {"navy": (0, 0, 128), "maroon": (128, 0, 0), "teal": (0, 128, 128), "olive": (128, 128, 0), "white": (255,) * 3}


@pytest.fixture
def model(app, tmp_path):
    """The Model tab on synthetic runs with a run fit, and one ride."""
    mu.seed(tmp_path / "data")
    fx.A.add_files(tmp_path / "data", "me", [("90_ACTIVITY.fit", fx.synth_ride(0, fx.T0 + timedelta(days=1)))])
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    return app


def pixels(img, color, top=0):
    """How many pixels below row ``top`` are within a small distance of ``color``."""
    a = np.asarray(img.convert("RGB"), int)[top:]
    return int((np.abs(a - np.array(color)).sum(-1) <= 30).sum())


@pytest.mark.parametrize("dpr", [pytest.param(1, marks=pytest.mark.browser_context_args(device_scale_factor=1)),
                                 pytest.param(2, marks=pytest.mark.browser_context_args(device_scale_factor=2))])  # fmt: skip
def test_share_image_is_a_png_of_the_run(model, dpr):
    assert model.evaluate("devicePixelRatio") == dpr
    model.get_by_role("tab", name="Sessions").click()
    mu.rows(model, ".m-perf").first.click()
    model.locator(".m-hr canvas").first.wait_for()
    button = model.locator(".m-sessstats").get_by_role("button", name="Share image…")
    with model.expect_download() as dl:
        button.click()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} run\.png", dl.value.suggested_filename)
    img = Image.open(dl.value.path())
    assert img.format == "PNG" and img.size == (1080, 1350)
    # the title bar, and below it the charts: white plots, the model line, elevation, GAP
    assert pixels(img, VGA["navy"]) > 50_000
    assert pixels(img, VGA["white"], 100) > 200_000
    assert pixels(img, VGA["navy"], 100) + pixels(img, VGA["maroon"], 100) > 2_000
    assert pixels(img, VGA["olive"], 100) > 1_500
    assert pixels(img, VGA["teal"], 100) > 2_000
    assert button.is_enabled()  # again, once saved


def test_no_share_image_for_a_ride(model):
    model.get_by_role("tab", name="Sessions").click()
    mu.rows(model, ".m-perf").first.click()
    model.locator(".m-sessstats button", has_text="Share image…").wait_for()
    model.locator(".m-left select[name=sport]").select_option("ride")
    model.locator(".m-left tbody tr", has_text="Ride").first.click()
    model.locator(".m-sessstats th", has_text="Power avg / max").wait_for()
    assert model.locator(".m-sessstats button", has_text="Send to routes").count() == 1
    assert model.locator(".m-sessstats button", has_text="Share image…").count() == 0


def test_medals_on_the_session_and_its_share_image(model, tmp_path):
    model.get_by_role("tab", name="Sessions").click()
    rows = mu.rows(model, ".m-perf")
    rows.first.wait_for()
    dates = [rows.nth(i).locator("td").first.inner_text() for i in range(rows.count())]
    rows.nth(dates.index(min(dates))).click()  # the oldest run: each length's first effort is a record
    model.locator(".m-hr canvas").first.wait_for()
    medals = model.locator(".m-sessstats .m-medal")
    medals.first.wait_for()
    names = medals.all_inner_texts()
    assert names[0] == "1 min" and "5 min" in names  # from a minute: shorter GAP is not trusted
    assert "the first effort this long" in medals.first.get_attribute("title")
    model.locator(".m-sessstats").screenshot(path=str(tmp_path / "medals.png"))
    with model.expect_download() as dl:
        model.locator(".m-sessstats").get_by_role("button", name="Share image…").click()
    img = Image.open(dl.value.path())
    img.save(tmp_path / "share.png")
    assert pixels(img, (255, 215, 0)) > 300  # the medal's gold


_st_spec = importlib.util.spec_from_file_location(
    "stats_api", Path(__file__).parents[1] / "server/test_session_stats_api.py"
)
st = importlib.util.module_from_spec(_st_spec)
_st_spec.loader.exec_module(st)


def test_laps_table_and_its_image(model, tmp_path):
    """The known run with four laps, the newest session: a Laps box under the activity's, a click on a lap zooms
    the plots to it, and Laps image… saves the table as a PNG as tall as its rows need."""
    cols, _ = st.known_run()
    data = st.fit_bytes(cols, fx.T0 + timedelta(days=60), laps=st.LAPS)
    fx.A.add_files(tmp_path / "data", "me", [("95_ACTIVITY.fit", data)])
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.get_by_role("tab", name="Sessions").click()
    rows = mu.rows(model, ".m-perf")
    rows.first.wait_for()
    dates = [rows.nth(i).locator("td").first.inner_text() for i in range(rows.count())]
    rows.nth(dates.index(max(dates))).click()
    model.locator(".m-hr canvas").first.wait_for()
    laps = model.locator(".m-sessstats .m-laps")
    laps.locator("tbody tr").first.wait_for()
    assert laps.locator("tbody tr").count() == 4
    assert [x.split("\n")[0] for x in laps.locator("thead th").all_inner_texts()] == [
        "Lap",
        "Dist",
        "Pace",
        "GAP",
        "Grade",
        "HR",
        "Gain",
    ]  # Time in the row's tooltip
    assert laps.locator("thead th").nth(2).inner_text() == "Pace\n/mi"
    assert laps.locator("tbody tr").nth(1).locator("td").nth(4).inner_text().startswith("+6.")
    assert laps.locator("tbody tr").nth(1).get_attribute("title").startswith("Lap 2: 10:00 moving.")
    model.locator(".m-sessside").screenshot(path=str(tmp_path / "laps.png"))
    laps.locator("tbody tr").nth(1).click()
    assert model.locator(".m-res").first.evaluate("e => e.chart.xRange()") == [10, 22]  # minutes; the plots together
    with model.expect_download() as dl:
        laps.get_by_role("button", name="Laps image…").click()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} run laps\.png", dl.value.suggested_filename)
    img = Image.open(dl.value.path())
    img.save(tmp_path / "laps_share.png")
    assert img.size[0] == 1080 and 400 < img.size[1] < 1350  # four rows
    assert pixels(img, VGA["navy"]) > 50_000 and pixels(img, VGA["white"], 100) > 100_000
    # the rows' text by GAP: the slowest lap at the ramp's dark end, the fastest at its light end
    assert pixels(img, (0x0D, 0x08, 0x87), 150) > 300 and pixels(img, (0xDA, 0x5A, 0x6A), 150) > 300
