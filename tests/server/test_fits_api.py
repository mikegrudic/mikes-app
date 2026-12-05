"""Stored fits and their API: summary, result-view series, per-session inspection, publishing the curve."""

import importlib.util
import json
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server.app import create_app
from mikes_app.store import curves as curve_store
from mikes_app.store import fits as F
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("activity_fixtures", Path(__file__).with_name("test_activities_api.py"))
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)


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


def run_fit(root, **params):
    p = {"slow": False, "n_boot": 12, "workers": 1, "compare": False, "window": {"kind": "single"}, **params}
    return fit_kind.run(Ctx(root, p))["fit_id"]


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    root = tmp_path_factory.mktemp("fits")
    create_profile(root, "Me", pid="me")
    ids = fx.seed_runs(root, "me", 6)
    fid = run_fit(root, ids=ids[:4])
    return root, ids, fid


@pytest.fixture
def client(seeded):
    with TestClient(create_app(seeded[0])) as c:
        yield c


def test_store_api(seeded):
    root, ids, fid = seeded
    assert [m["id"] for m in F.list_fits(root, "me")] == [fid]
    assert F.fit_dir(root, "me", fid).is_dir() and F.load_fit(root, "me", fid).session_ids == ids[:4]
    assert F.get_current(root, "me", "run") == fid and F.get_current(root, "me", "ride") is None
    with pytest.raises(ValueError, match="not a ride fit"):
        F.set_current(root, "me", "ride", fid)


def test_model_for_refuses_a_changed_model(seeded):
    f = F.load_fit(seeded[0], "me", seeded[2])
    f.model_version = 99
    with pytest.raises(ValueError, match="v99"):
        F.model_for(f)


def test_list_and_summary(client, seeded):
    _, ids, fid = seeded
    r = client.get("/api/p/me/fits").json()
    assert r["current"] == {"run": fid, "ride": None}
    (row,) = r["fits"]
    assert row["current"] and row["n_sessions"] == 4 and row["heldout_str"].endswith(" bpm")
    s = client.get(f"/api/p/me/fits/{fid}").json()
    assert [p["name"] for p in s["params"]] == ["k", "tau", "d", "p_d", "tau_w", "a", "b", "c"]
    assert s["params"][2]["sd_str"] == "held" and s["params"][0]["interval_str"] == ""  # 12 draws: no 68 % band
    assert s["levels"] == [] and "too small" in s["band_note"]
    assert {d["key"] for d in s["derived"]} >= {"HR_10", "f_up5"} and s["derived"][0]["value_str"].endswith("bpm")
    assert s["has_curve"] and not s["has_rolling"] and s["response"]["x_label"].endswith("min/mi")
    assert len(s["response"]["mid"]) == len(s["response"]["x"]) and s["response"]["lo68"] is None
    assert client.get("/api/p/me/fits/nope").status_code == 404


def test_bands_when_the_ensemble_supports_them(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    ids = fx.seed_runs(tmp_path, "me", 4)
    fid = run_fit(tmp_path, ids=ids, n_boot=0, cv=False)  # jackknife, 200 draws
    with TestClient(create_app(tmp_path)) as c:
        s = c.get(f"/api/p/me/fits/{fid}").json()
        assert s["levels"] == [68, 95] and " – " in s["params"][0]["interval_str"]
        assert s["response"]["lo95"] is not None
        cv = c.get(f"/api/p/me/fits/{fid}/curve").json()
        assert all(lo <= f <= hi for lo, f, hi in zip(cv["lo68"], cv["f"], cv["hi68"]))


def test_trends_and_calibration(client, seeded):
    fid = seeded[2]
    t = client.get(f"/api/p/me/fits/{fid}/trends").json()
    assert t["rolling"] is None and len(t["baselines"]["h"]) == 4
    assert len(t["trend"]["mid"]) == 4 and "maximum likelihood" in t["trend"]["tau_str"]
    t = client.get(f"/api/p/me/fits/{fid}/trends?tau=10").json()
    assert t["trend"]["tau_days"] == pytest.approx(10, rel=0.01)
    c = client.get(f"/api/p/me/fits/{fid}/calibration").json()
    assert len(c["trend"]["z"]) == 3 and "68 % interval" in c["trend"]["coverage_str"]


def test_rolling_trends(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    fx.seed_runs(tmp_path, "me", 6, every_days=2)
    p = {"slow": False, "window": {"kind": "boxcar", "days": 6, "until": "2026-09-12"},
         "grid": {"from": "2026-09-06", "step_days": 3}}  # fmt: skip
    fid = rolling_fit.run(Ctx(tmp_path, p))["fit_id"]
    with TestClient(create_app(tmp_path)) as c:
        t = c.get(f"/api/p/me/fits/{fid}/trends").json()
        r = t["rolling"]
        assert len(r["x"]) == 3 and r["x"] == sorted(r["x"]) and r["derived"][0]["key"] == "HR_10"
        assert len(r["params"]) == 8 and r["params"][0]["lo68"] == [None] * 3  # too few sessions for a band
        assert len(t["baselines"]["h"]) == 6


def test_curve_publish_and_set_current(client, seeded):
    root, _, fid = seeded
    cv = client.get(f"/api/p/me/fits/{fid}/curve").json()
    assert len(cv["grade"]) == len(cv["f"]) == len(cv["minutes"]) >= 5 and cv["lo68"] is None  # 12 draws
    assert cv["current"] == {"road": "strava", "trail": "strava"} and cv["published"] == []
    gg = cv["comparators"]["grade"]
    assert gg[0] == cv["grade"][0] - 8 and gg[-1] == cv["grade"][-1] + 8 and len(cv["comparators"]["strava"]) == len(gg)
    r = client.post(f"/api/p/me/fits/{fid}/publish", json={"name": "Mine", "surface": "road", "make_current": True})
    c = r.json()["curve"]
    assert c["kind"] == "fitted" and c["surface"] == "road" and c["n_draws"] == 12
    assert r.json()["current"]["road"] == c["id"] == curve_store.get_current(root, "me")["road"]
    stored = curve_store.load_curve(root, "me", c["id"])
    assert stored.meta["fit_id"] == fid and np.allclose(stored.f, cv["f"])
    assert client.get(f"/api/p/me/fits/{fid}/curve").json()["published"][0]["id"] == c["id"]
    curve_store.set_current(root, "me", road="strava")


def test_session_in_sample_and_out_of_sample(client, seeded):
    _, ids, fid = seeded
    s = client.get(f"/api/p/me/fits/{fid}/sessions/{ids[0]}").json()
    assert s["status"] == "in-sample" and "held-out" in s["status_str"]
    n = len(s["t_min"])
    assert len(s["hr"]) == len(s["model"]) == len(s["heldout"]) == len(s["residual"]) == n
    assert [i["key"] for i in s["inputs"]] == ["pace", "gap", "grade"]
    nums = {x["label"]: x["value"] for x in s["numbers"]}
    assert nums["Status"] == "in-sample" and nums["Weight in the fit"] == "1" and "Held-out RMS error" in nums
    assert float(nums["RMS error"].split()[0]) < 1.5
    o = client.get(f"/api/p/me/fits/{fid}/sessions/{ids[5]}").json()
    assert o["status"] == "out-of-sample" and o["heldout"] is None and "out-of-sample" in o["status_str"]
    nums = {x["label"]: x["value"] for x in o["numbers"]}
    assert nums["Weight in the fit"] == "0" and float(nums["RMS error"].split()[0]) < 1.5
    assert abs(float(nums["Baseline"].split()[0]) - 102) < 1.0  # seed_runs: h = 100 + i % 3


def test_performance_table(client, seeded):
    _, ids, fid = seeded
    rows = client.get(f"/api/p/me/fits/{fid}/sessions").json()["sessions"]
    assert {r["id"] for r in rows} == set(ids)
    st = {r["id"]: r["status"] for r in rows}
    assert [st[i] for i in ids] == ["in-sample"] * 4 + ["out-of-sample"] * 2
    assert all(r["rms"] < 1.5 and r["duration_str"] == "19:58" for r in rows)


def test_ride_session_view(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    files = [(f"{60 + i}_ACTIVITY.fit", fx.synth_ride(i, fx.T0 + timedelta(days=i))) for i in range(4)]
    fx.A.add_files(tmp_path, "me", files)
    fid = run_fit(tmp_path, sport="ride", ids=["60", "61", "62"], cv=False, n_boot=0)
    with TestClient(create_app(tmp_path)) as c:
        s = c.get(f"/api/p/me/fits/{fid}/sessions/63").json()
        assert s["status"] == "out-of-sample" and [i["key"] for i in s["inputs"]] == ["power", "cadence"]
        assert c.get(f"/api/p/me/fits/{fid}").json()["response"]["x_label"].startswith("Power")
        assert c.get(f"/api/p/me/fits/{fid}/curve").status_code == 400


def test_upload_records_forecast_and_offers_refit(client, seeded):
    root, _, seeded_fid = seeded
    fid = run_fit(root, n_boot=0, cv=False)  # by the selection rules, so a refit of its newest window is offered
    F.set_current(root, "me", "run", fid)
    data = fx.synth_run(9, fx.T0 + timedelta(days=30))
    r = client.post("/api/p/me/activities", files=[("files", ("4000_ACTIVITY.fit", data))]).json()
    (fc,) = r["forecasts"]
    assert fc["id"] == "4000" and fc["fit_id"] == fid and fc["rms_forecast_str"].endswith(" bpm")
    assert r["refit"]["run"]["start_from"] == fid
    c = client.get(f"/api/p/me/fits/{fid}/calibration").json()
    assert [f["id"] for f in c["forecasts"]] == ["4000"]
    client.delete(f"/api/p/me/fits/{fid}")
    F.set_current(root, "me", "run", seeded_fid)


def test_set_current_and_delete(client, seeded):
    root, ids, fid = seeded
    other = run_fit(root, ids=ids[2:], n_boot=0, cv=False)
    assert client.put("/api/p/me/fits/current", json={"sport": "run", "fid": other}).json()["run"] == other
    assert client.delete(f"/api/p/me/fits/{other}").json() == {"ok": True}
    assert client.get("/api/p/me/fits").json()["current"]["run"] is None
    F.set_current(root, "me", "run", fid)


def test_models_endpoint(client, seeded):
    root = seeded[0]
    (root / "models").mkdir(exist_ok=True)
    (root / "models" / "broken.py").write_text("x = 1\n")
    ms = client.get("/api/models").json()["models"]
    assert ms[0]["id"] == "builtin" and ms[1]["id"] == "broken.py" and ms[1]["problems"]
