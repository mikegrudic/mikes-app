"""The running speed source in the Settings dialog, and a user model's own labels in the Parameters view."""

import importlib.util
import json
from pathlib import Path

import httpx
from playwright.sync_api import expect

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)
_spec = importlib.util.spec_from_file_location("speed_setting", TESTS / "server" / "test_speed_setting.py")
sp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sp)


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


def open_settings(app):
    app.locator("#menubar").get_by_text("Profile", exact=True).click()
    app.get_by_text("Settings…").click()
    return app.locator(".dialog")


def test_settings_dialog_sets_the_speed_source(app):
    base = httpx.get(f"{app.base}/api/p/me/settings").json()
    field = next(f for f in base["fields"] if f["key"] == "speed")
    labels = {o["value"]: o["label"] for o in field["options"]}
    dlg = open_settings(app)
    expect(dlg).to_contain_text("Running speed source")
    expect(dlg).to_contain_text(f"default {field['default_str']}")
    sel = dlg.get_by_label("Running speed source")
    expect(sel).to_have_value(base["settings"]["speed"])
    assert sel.locator("option").all_inner_texts() == [labels["watch"], labels["distance"]]
    other = "watch" if base["settings"]["speed"] == "distance" else "distance"
    sel.select_option(other)
    dlg.get_by_role("button", name="OK").click()
    expect(app.locator(".dialog")).to_have_count(0)
    after = httpx.get(f"{app.base}/api/p/me/settings").json()["settings"]
    assert after == {**base["settings"], "speed": other}
    # Defaults puts the choice back too
    dlg = open_settings(app)
    expect(dlg.get_by_label("Running speed source")).to_have_value(other)
    dlg.get_by_role("button", name="Defaults").click()
    dlg.get_by_role("button", name="OK").click()
    expect(app.locator(".dialog")).to_have_count(0)
    assert httpx.get(f"{app.base}/api/p/me/settings").json()["settings"]["speed"] == field["default"]


def test_parameters_view_shows_a_user_models_labels(app, tmp_path):
    from mikes_app.jobs.kinds import fit as fit_kind

    root = tmp_path / "data"
    (root / "models").mkdir()
    (root / "models/run_recovery.py").write_text(sp.USER_MODEL.format(labels=sp.LABELS))
    ids = fx.seed_runs(root, "me", 4)
    p = {"model": "run_recovery.py", "ids": ids, "slow": False, "n_boot": 0, "cv": False, "compare": False,
         "window": {"kind": "single"}}  # fmt: skip
    fit_kind.run(Ctx(root, p))
    app.get_by_role("tab", name="Data and Modeling", exact=True).click()
    app.get_by_role("tab", name="Parameters").click()
    views = app.locator(".m-views")
    expect(views).to_contain_text("Lag of HR behind effort (s)")
    expect(views).to_contain_text("Recovery rate")
    expect(views).to_contain_text("bpm/min")
