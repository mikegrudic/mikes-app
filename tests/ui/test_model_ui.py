"""Model tab smoke tests on a data root seeded with synthetic activities and a small stored fit."""

import importlib.util
import json
from datetime import timedelta
from pathlib import Path

import pytest
from playwright.sync_api import expect

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)


class Ctx:
    def __init__(self, root, params):
        self.data_root, self.pid, self.params = root, "me", params
        self.job_dir = root / "scratch-job"

    def emit(self, event):
        json.dumps(event, default=lambda x: x.tolist())

    def should_stop(self):
        return False

    def log(self, msg):
        pass


def seed(root, n=6):
    """Synthetic runs and a jackknife fit of the first four, through the store and the fit kind."""
    from mikes_app.jobs.kinds import fit as fit_kind

    ids = fx.seed_runs(root, "me", n)
    params = {"ids": ids[:4], "slow": False, "n_boot": 0, "compare": True, "window": {"kind": "single"}}
    return ids, fit_kind.run(Ctx(root, params))["fit_id"]


@pytest.fixture
def model(app, tmp_path):
    """The Model tab on a seeded data root."""
    ids, fid = seed(tmp_path / "data")
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    app.ids, app.fid = ids, fid
    return app


def rows(page, where=".m-left"):
    return page.locator(f"{where} tbody tr:not(.empty)")


def test_table_lists_activities_and_exclusion_sticks(model):
    assert rows(model).count() == 6
    assert "Run (road)" in rows(model).first.inner_text()
    rows(model).nth(1).click()
    model.locator(".m-left button.m-exclude").click()
    model.locator(".dialog input[type=text]").fill("strap slipped")
    model.get_by_role("button", name="OK").click()
    model.locator(".m-left tr.m-excluded").wait_for()
    reason = model.locator(".m-left tr.m-excluded td").last  # the mark; the reason is its tooltip
    assert reason.inner_text() == "×" and "strap slipped" in reason.get_attribute("title")
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.locator(".m-left tr.m-excluded").wait_for()
    assert "strap slipped" in model.locator(".m-left tr.m-excluded td").last.get_attribute("title")


def test_each_result_view_draws(model):
    model.get_by_role("tab", name="Parameters").click()
    model.locator(".m-resp canvas").first.wait_for()
    assert "Strava" in model.locator(".m-views").inner_text()
    model.get_by_role("tab", name="Sessions").click()
    rows(model, ".m-perf").first.wait_for()
    assert rows(model, ".m-perf").count() == 6
    # the error table: largest RMS first, and the other way on a click of its header
    rms_head = model.locator(".m-perf thead th", has_text="RMS")

    def rms():
        return [float(t.split()[0]) for t in rows(model, ".m-perf").locator("td:nth-child(5)").all_inner_texts()]

    expect(rms_head).to_have_text("RMS ▼")
    assert rms() == sorted(rms(), reverse=True)
    rms_head.click()
    expect(rms_head).to_have_text("RMS ▲")
    assert rms() == sorted(rms())
    model.get_by_role("tab", name="Trends").click()
    model.locator(".m-base canvas").first.wait_for()
    model.get_by_role("tab", name="Grade adjustment").click()
    model.locator(".m-curve canvas").first.wait_for()
    model.locator(".m-minutes canvas").first.wait_for()
    model.get_by_role("tab", name="Calibration").click()
    model.get_by_text("z-score spread").wait_for()


def test_opening_a_session_draws_hr_and_its_errors(model):
    model.get_by_role("tab", name="Sessions").click()
    rows(model, ".m-perf").first.wait_for()
    # an activity that was not in the fit, chosen from the library table
    model.locator(".m-left tbody tr", has_text=fx.T0.strftime("%Y-%m-1")).first.click()
    model.locator(".m-hr canvas").first.wait_for()
    nums = model.locator(".m-sessnums").inner_text()
    assert "RMS error" in nums and "Mean error" in nums and "Baseline" in nums
    assert "out-of-sample" in model.locator(".m-sesshead").inner_text()
    # one that was, from the performance table: in-sample with a held-out line
    model.locator(".m-perf tbody tr", has_text="in-sample").first.click()
    model.locator(".m-sesshead .m-status.in-sample").wait_for()
    assert "Held-out RMS error" in model.locator(".m-sessnums").inner_text()
    assert model.locator(".m-res canvas").count() >= 1 and model.locator(".m-inputs canvas").count() >= 1


def test_starting_a_fit_shows_the_job(model):
    model.locator(".m-form select[name=kind]").select_option("single")  # the default window ends today
    model.locator(".m-form input[type=number]").nth(1).fill("4")  # bootstrap replicates
    model.get_by_role("button", name="Fit", exact=True).click()
    status = model.locator("#status-job")
    status.wait_for()
    assert "fit" in status.inner_text()
    status.wait_for(state="hidden", timeout=120_000)
    model.wait_for_function("document.querySelectorAll('.m-fitsel option').length === 2", timeout=20_000)


def test_from_and_through_clear(model):
    form = model.locator(".m-form")
    dates = form.locator("input[type=date]")
    for i in range(2):
        dates.nth(i).fill("2026-09-03")
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    assert [dates.nth(i).input_value() for i in range(2)] == ["2026-09-03"] * 2  # kept
    form.get_by_role("button", name="Clear From").click()
    form.get_by_role("button", name="Clear Through").click()
    assert [dates.nth(i).input_value() for i in range(2)] == ["", ""]
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    assert [dates.nth(i).input_value() for i in range(2)] == ["", ""]  # and cleared for good


def height(page, sel):
    return page.locator(sel).bounding_box()["height"]


def test_charts_fill_the_height(model):
    model.set_viewport_size({"width": 1400, "height": 900})
    model.get_by_role("tab", name="Trends").click()
    model.locator(".m-base canvas").first.wait_for()
    # two charts share the height: the sessions fitted alone, the taller, over the baselines
    model.wait_for_function(
        "['.m-runs', '.m-base'].reduce((h, c) => h + document.querySelector(c).getBoundingClientRect().height, 0) >= 560"
    )
    assert height(model, ".m-runs") > height(model, ".m-base") >= 200
    assert model.locator(".m-base").bounding_box()["y"] + height(model, ".m-base") <= 900
    model.get_by_role("tab", name="Sessions").click()
    rows(model, ".m-perf").first.click()
    model.locator(".m-hr canvas").first.wait_for()
    assert height(model, ".m-hr") >= 0.4 * 900
    assert height(model, ".m-perf .table-scroll") < height(model, ".m-hr") / 2  # a short, scrolling table
    last = model.locator(".m-sessplots .m-plot").last.bounding_box()
    assert last["y"] + last["height"] <= 900  # nothing cut off at the bottom
    assert model.locator(".m-left").bounding_box()["width"] < 0.3 * 1400


def test_tab_takes_a_tap_on_its_edge(browser, app_url, tmp_path):
    seed(tmp_path / "data")
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    page = ctx.new_page()
    page.goto(app_url)
    page.wait_for_selector("#route-list")

    def tap_edge(li):
        li.scroll_into_view_if_needed()
        box = li.bounding_box()
        page.touchscreen.tap(box["x"] + 3, box["y"] + box["height"] - 3)  # outside the label text
        page.wait_for_function("li => li.getAttribute('aria-selected') === 'true'", arg=li.element_handle())

    tap_edge(page.locator(".top-tabs > menu > li", has_text="Model"))
    page.locator(".m-left tbody tr:not(.empty)").first.wait_for()
    tap_edge(page.locator(".m-views > menu > li", has_text="Trends"))
    page.locator(".m-base canvas").first.wait_for()
    ctx.close()


def test_importing_several_fit_files(model, tmp_path):
    paths = []
    for k in (0, 1):
        paths.append(tmp_path / f"{5000 + k}_ACTIVITY.fit")
        paths[-1].write_bytes(fx.synth_run(k, fx.T0 + timedelta(days=40 + k)))
    model.get_by_role("button", name="Import FIT…").click()
    model.locator('.dialog input[type="file"]').set_input_files([str(p) for p in paths])
    model.locator(".dialog").get_by_role("button", name="Import", exact=True).click()
    model.locator(".dialog .message-text").filter(has_text="2 new activities.").wait_for()
    model.locator(".dialog-buttons button").last.click()  # OK, or "Not now" to a refit
    expect(rows(model)).to_have_count(8)
