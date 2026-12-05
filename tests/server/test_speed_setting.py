"""The running model's speed source: one profile setting, threaded like the grade window (a stored fit keeps the
source it was made with); and labels a user model supplies for its own quantities."""

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.sessions import load_run

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import SETTINGS, create_profile, get_settings, update_settings

_spec = importlib.util.spec_from_file_location("activity_fixtures", Path(__file__).with_name("test_activities_api.py"))
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)


@pytest.fixture
def client(tmp_path, monkeypatch):
    create_profile(tmp_path, "Me", pid="me")
    app = create_app(tmp_path)
    monkeypatch.setattr(app.state.runner, "_spawn", lambda d: None)
    with TestClient(app) as c:
        c.root = tmp_path
        yield c


class Ctx:
    def __init__(self, root, params):
        self.data_root, self.pid, self.params = root, "me", params
        self.job_dir = root / "jobs-scratch"

    def emit(self, event):
        json.dumps(event, default=lambda x: x.tolist())

    def should_stop(self):
        return False

    def log(self, msg):
        pass


def test_settings_offer_the_choice(client):
    r = client.get("/api/p/me/settings").json()
    f = next(f for f in r["fields"] if f["key"] == "speed")
    assert f["kind"] == "choice" and f["label"] == "Running speed source" and f["help"]
    assert [o["value"] for o in f["options"]] == ["watch", "distance"] and all(o["label"] for o in f["options"])
    assert f["default"] == SETTINGS["speed"] == r["settings"]["speed"]
    assert all(x["kind"] == "number" for x in r["fields"] if x["key"] != "speed")
    other = "watch" if SETTINGS["speed"] == "distance" else "distance"
    r = client.put("/api/p/me/settings", json={"speed": other}).json()
    assert r["settings"]["speed"] == other and r["settings"]["grade_half_m"] == 20.0
    assert next(f for f in r["fields"] if f["key"] == "speed")["str"] in {o["label"] for o in f["options"]}
    assert read_json(client.root / "profiles/me/profile.json")["settings"]["speed"] == other
    bad = client.put("/api/p/me/settings", json={"speed": "gps"})
    assert bad.status_code == 400
    assert bad.json()["error"] == "speed must be one of watch, distance, not 'gps'"
    assert client.get("/api/p/me/settings").json()["settings"]["speed"] == other


def lagged_run(path):
    """A run whose recorded speed lags its true speed by 6 s, the distance integrating the true speed."""
    t = np.arange(0.0, 1200.0)
    v = np.repeat([2.4, 3.4, 2.8, 3.6, 2.2] * 4, 60)[: len(t)]
    rec = np.r_[np.full(6, v[0]), v[:-6]]
    dist = np.r_[0, np.cumsum(v[1:])]
    alt = 300 + 20 * np.sin(2 * np.pi * t / 600)
    hr = 120 + 20 * np.sin(2 * np.pi * t / 300)
    path.write_bytes(fx.activity_fit(t, hr, start=fx.T0, speed=rec, altitude=alt, distance=dist))
    return v, rec


def test_the_two_sources_load_differently_and_the_app_follows_the_setting(client, tmp_path):
    p = tmp_path / "lag" / "777_ACTIVITY.fit"
    p.parent.mkdir()
    v, rec = lagged_run(p)
    watch, dist = load_run(p, speed="watch"), load_run(p, speed="distance")
    assert np.allclose(watch.channels["v"], rec, atol=1e-3)
    assert np.median(np.abs(dist.channels["v"] - v)) < 0.01
    assert np.mean(np.abs(dist.channels["v"] - watch.channels["v"])) > 0.05

    (aid,) = [r["id"] for r in A.add_files(client.root, "me", [(p.name, p.read_bytes())])["added"]]
    for src, want in (("watch", watch), ("distance", dist)):
        update_settings(client.root, "me", speed=src)
        s = A.load_session(client.root, "me", aid)
        assert s.speed == src and np.array_equal(s.channels["v"], want.channels["v"])
    # an explicit source wins over the setting
    assert A.load_session(client.root, "me", aid, speed="watch").speed == "watch"


def test_a_fit_keeps_and_uses_its_own_source(client, monkeypatch):
    root = client.root
    ids = fx.seed_runs(root, "me", 5)
    update_settings(root, "me", speed="watch")
    p = {"slow": False, "n_boot": 0, "cv": False, "compare": False, "window": {"kind": "single"}, "ids": ids[:4]}
    fid = fit_kind.run(Ctx(root, p))["fit_id"]
    meta = F.read_meta(root, "me", fid)
    assert meta["params"]["speed"] == "watch"

    (row,) = client.get("/api/p/me/fits").json()["fits"]
    assert row["speed"] == "watch" and not row["speed_differs"] and row["settings_mark"] is None
    update_settings(root, "me", speed="distance")
    (row,) = client.get("/api/p/me/fits").json()["fits"]
    assert row["speed_differs"] and not row["grade_differs"] and row["settings_differ"]
    assert row["settings_mark"] == "the watch's speed, setting differs"
    assert row["settings_note"] == "made with the watch's speed; the setting is now speed from distance"
    info = {r["label"]: r["value"] for r in client.get(f"/api/p/me/fits/{fid}").json()["info"]}
    assert info["Running speed"].startswith("the watch's speed (made with")
    # both settings moved: one mark, one note
    update_settings(root, "me", grade_half_m=30.0)
    (row,) = client.get("/api/p/me/fits").json()["fits"]
    assert row["settings_mark"] == "grade window ±20 m and the watch's speed, settings differ"
    assert row["settings_note"] == (
        "made with a ±20 m grade window; the setting is now ±30 m; "
        "made with the watch's speed; the setting is now speed from distance"
    )
    update_settings(root, "me", grade_half_m=20.0, speed="watch")
    (row,) = client.get("/api/p/me/fits").json()["fits"]
    assert not row["settings_differ"] and row["settings_mark"] is None
    update_settings(root, "me", speed="distance")

    seen = []
    real = A.load_session
    monkeypatch.setattr(
        A, "load_session", lambda r, pid, aid, g=None, sp=None: seen.append(sp) or real(r, pid, aid, g, sp)
    )
    assert F.session_under_fit(root, "me", fid, ids[4])["session"].speed == "watch"
    client.get(f"/api/p/me/fits/{fid}/sessions")  # per-session errors
    assert F.on_arrival(root, "me", [ids[4]])["forecasts"]  # a forecast for an activity the fit has not seen
    assert seen and set(seen) == {"watch"}
    assert F.refit_request(meta)["speed"] is None  # a refit is a new fit: it takes the setting of the day
    assert F.normalize(F.refit_request(meta), get_settings(root, "me"))["speed"] == "distance"


def test_a_fit_without_a_recorded_source_used_the_watch(client):
    root = client.root
    ids = fx.seed_runs(root, "me", 3)
    p = {"slow": False, "n_boot": 0, "cv": False, "compare": False, "window": {"kind": "single"}, "ids": ids[:2]}
    fid = fit_kind.run(Ctx(root, p))["fit_id"]
    path = root / "profiles/me/fits" / fid / "meta.json"
    meta = read_json(path)
    assert meta["params"]["speed"] == SETTINGS["speed"]
    del meta["params"]["speed"]
    write_json(path, meta)
    assert F.run_speed(meta["params"]) == "watch"
    assert F.session_under_fit(root, "me", fid, ids[2])["session"].speed == "watch"
    for setting in ("watch", "distance"):
        update_settings(root, "me", speed=setting)
        (row,) = client.get("/api/p/me/fits").json()["fits"]
        assert row["speed"] == "watch" and row["speed_differs"] == (setting != "watch")
    # rides have no speed source
    assert F.normalize({"sport": "ride"}, get_settings(root, "me"))["speed"] is None
    assert F.run_speed({"sport": "ride"}) is None


def test_rolling_cache_is_keyed_by_the_source(client):
    root = client.root
    fx.seed_runs(root, "me", 6, every_days=2)
    p = {"slow": False, "window": {"kind": "boxcar", "days": 6, "until": "2026-09-12"},
         "grid": {"from": "2026-09-09", "step_days": 3}}  # fmt: skip
    update_settings(root, "me", speed="distance")
    first = rolling_fit.run(Ctx(root, p))
    assert first["n_computed"] == first["n_windows"]
    assert rolling_fit.run(Ctx(root, p))["n_computed"] == 0
    update_settings(root, "me", speed="watch")
    assert rolling_fit.run(Ctx(root, p))["n_computed"] == first["n_windows"]
    assert (
        read_json(root / "profiles/me/fits" / F.list_fits(root, "me")[0]["id"] / "meta.json")["params"]["speed"]
        == "watch"
    )
    update_settings(root, "me", speed="distance")
    assert rolling_fit.run(Ctx(root, p))["n_computed"] == 0


USER_MODEL = '''
from hrmodel.models import RunGapModel


class RunRecovery(RunGapModel):
    """The built-in running model reporting one more quantity."""

    def __init__(self):
        super().__init__()
        self.name = "run_recovery"
{labels}
    def derived(self, theta, h_typ):
        return {{**super().derived(theta, h_typ), "recovery": 60.0 * theta[0] / theta[1]}}


MODEL = RunRecovery()
'''
LABELS = '    labels = {"recovery": ("Recovery rate", "bpm/min"), "tau": ("Lag of HR behind effort", "s")}\n'


def user_model_fit(root, labels: bool) -> str:
    (root / "models").mkdir()
    (root / "models/run_recovery.py").write_text(USER_MODEL.format(labels=LABELS if labels else ""))
    fx.seed_runs(root, "me", 6, every_days=2)
    p = {"model": "run_recovery.py", "slow": False, "window": {"kind": "boxcar", "days": 6, "until": "2026-09-12"},
         "grid": {"from": "2026-09-09", "step_days": 3}}  # fmt: skip
    return rolling_fit.run(Ctx(root, p))["fit_id"]


@pytest.mark.parametrize("labels", [True, False])
def test_a_user_model_labels_its_quantities(client, labels):
    fid = user_model_fit(client.root, labels)
    s = client.get(f"/api/p/me/fits/{fid}").json()
    rec = next(d for d in s["derived"] if d["key"] == "recovery")
    tau = next(q for q in s["params"] if q["name"] == "tau")
    hr10 = next(d for d in s["derived"] if d["key"] == "HR_10")
    assert hr10["label"] == "Steady HR at 10:00 /mi GAP"  # the app's own labels still apply
    r = client.get(f"/api/p/me/fits/{fid}/trends").json()["rolling"]
    rrec = next(q for q in r["derived"] if q["key"] == "recovery")
    rtau = next(q for q in r["params"] if q["key"] == "tau")
    if labels:
        assert rec["label"] == "Recovery rate" and rec["value_str"].endswith(" bpm/min")
        assert tau["label"] == "Lag of HR behind effort (s)"
        assert (rrec["label"], rrec["unit"]) == ("Recovery rate", "bpm/min") and rrec["format"]["unit"] == "bpm/min"
        assert (rtau["label"], rtau["unit"]) == ("Lag of HR behind effort", "s")
    else:
        assert rec["label"] == "recovery" and not rec["value_str"].endswith("bpm/min")
        assert tau["label"] == "Fast time constant (s)"
        assert (rrec["label"], rrec["unit"]) == ("recovery", "")
        assert (rtau["label"], rtau["unit"]) == ("Fast time constant (s)", "")
