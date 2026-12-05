"""Model tab smoke tests on a data root seeded with synthetic activities and a small stored fit."""

import importlib.util
import json
from pathlib import Path

import pytest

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
    app.get_by_role("tab", name="Model", exact=True).click()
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
    assert "strap slipped" in model.locator(".m-left tr.m-excluded").inner_text()
    model.reload()
    model.get_by_role("tab", name="Model", exact=True).click()
    model.locator(".m-left tr.m-excluded").wait_for()
    assert "strap slipped" in model.locator(".m-left tr.m-excluded").inner_text()


def test_each_result_view_draws(model):
    model.get_by_role("tab", name="Parameters").click()
    model.locator(".m-resp canvas").first.wait_for()
    assert "Strava" in model.locator(".m-views").inner_text()
    model.get_by_role("tab", name="Sessions").click()
    rows(model, ".m-perf").first.wait_for()
    assert rows(model, ".m-perf").count() == 6
    model.get_by_role("tab", name="Trends").click()
    model.locator(".m-base canvas").first.wait_for()
    model.get_by_role("tab", name="Grade curve").click()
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
    model.locator(".m-form input[type=number]").nth(1).fill("4")  # bootstrap replicates
    model.get_by_role("button", name="Fit", exact=True).click()
    status = model.locator("#status-job")
    status.wait_for()
    assert "fit" in status.inner_text()
    status.wait_for(state="hidden", timeout=120_000)
    model.wait_for_function("document.querySelectorAll('.m-fitsel option').length === 2", timeout=20_000)
