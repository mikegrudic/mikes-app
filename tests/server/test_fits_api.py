"""Stored fits and their API: summary, result-view series, per-session inspection, publishing the curve."""

import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.fit import Ensemble, Fit
from hrmodel.models import PACE_10, RunGapModel

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server.app import create_app
from mikes_app.store import curves as curve_store
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json, write_json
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
    assert t["rolling"] is None and len(t["baselines"]["h"]) == 4 and t["surfaces"] is None
    assert len(t["trend"]["mid"]) == 4 and "maximum likelihood" in t["trend"]["tau_str"]
    t = client.get(f"/api/p/me/fits/{fid}/trends?tau=10").json()
    assert t["trend"]["tau_days"] == pytest.approx(10, rel=0.01)
    c = client.get(f"/api/p/me/fits/{fid}/calibration").json()
    assert len(c["trend"]["z"]) == 3 and "68 % interval" in c["trend"]["coverage_str"]
    assert "surfaces" not in c["trend"] and c["trend"]["z_sd_str"].endswith("(1 if calibrated)")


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
        sessions = {i["label"]: i["value"] for i in c.get(f"/api/p/me/fits/{fid}").json()["info"]}["Sessions"]
        assert sessions.endswith(", in the newest window"), sessions  # not every session of the series


# --- intervals on derived quantities -------------------------------------------------------------------------

Z = {68: 1.0, 95: 1.959964}


def curved_jackknife(model):
    """A jackknife ensemble as a window with the slow stage on below 10:00 pace can have: d and p_d correlated
    +0.995 with equal relative spreads (sd / d = sd / (P_10 - p_d) = 0.7), so HR_10's slow term
    d * tau_w * (P_10 - p_d) peaks at the estimate along their common direction. Gaussian about the estimate,
    clipped to the bounds, as hrmodel's jackknife draws are."""
    theta = np.array([13.0, 45.0, 0.03, 2.02, 600.0, 4.0, 15.0, 14.0])
    sd = np.array([0.1, 1.0, 0.021, 0.7 * (PACE_10 - 2.02), 20.0, 0.5, 10.0, 10.0])
    corr = np.eye(8)
    corr[2, 3] = corr[3, 2] = 0.995
    rng = np.random.default_rng(0)
    dev = rng.standard_normal((200, 8)) @ np.linalg.cholesky(corr * np.outer(sd, sd)).T
    lo, hi = np.array([p.lo for p in model.params]), np.array([p.hi for p in model.params])
    h = 100.0 + 0.5 * rng.standard_normal(200)
    return Ensemble(theta, np.clip(theta + dev, lo, hi), model.names, "jackknife", 30, 100.0, h)


def delta_se(ens, grad):
    """sd over the draws of the linearized change, with grad (P + 1,): d/dtheta, then d/dh_typ."""
    return np.std((ens.draws - ens.theta_hat) @ grad[:-1] + (ens.h_typ - ens.h_typ_hat) * grad[-1])


def hr10_grad(theta):
    d, p_d, tau_w = theta[2:5]
    x = PACE_10 - p_d
    return np.array([PACE_10, 0.0, tau_w * x, -d * tau_w, d * x, 0.0, 0.0, 0.0, 1.0])


def test_jackknife_bands_of_derived_quantities_are_centred_on_the_estimate(tmp_path):
    """The percentile band of the draws misses the estimate here; the delta-method band is the estimate
    +- z * SE, in the rolling windows, the Parameters view and the response curve alike."""
    model = RunGapModel()
    ens = curved_jackknife(model)
    est = model.derived(ens.theta_hat, ens.h_typ_hat)["HR_10"]
    q16, q84 = np.percentile(ens.derived(model)["HR_10"], [16, 84])
    assert not q16 <= est <= q84  # the fault this guards against
    se = delta_se(ens, hr10_grad(ens.theta_hat))
    roll = rolling_fit.bands(model, ens, 30.0)
    for level in (68, 95):
        lo, hi = roll[str(level)]["derived"]["HR_10"]
        assert lo <= est <= hi
        assert (lo + hi) / 2 == pytest.approx(est, abs=1e-9) and (hi - lo) / 2 == pytest.approx(Z[level] * se, rel=1e-6)

    # a stored fit whose ensemble is this jackknife: the Parameters view
    create_profile(tmp_path, "Me", pid="me")
    fid = run_fit(tmp_path, ids=fx.seed_runs(tmp_path, "me", 4), n_boot=0, cv=False, slow=True)
    d = F.fit_dir(tmp_path, "me", fid)
    f = Fit.load(d)
    f.theta, f.h_typ, f.ensemble = ens.theta_hat.copy(), ens.h_typ_hat, ens
    f.derived = model.derived(f.theta, f.h_typ)
    f.save(d)
    with TestClient(create_app(tmp_path)) as c:
        s = c.get(f"/api/p/me/fits/{fid}").json()
    row = next(r for r in s["derived"] if r["key"] == "HR_10")
    lo, hi = (float(x) for x in row["interval_str"].split(" – "))
    assert lo <= round(est, 1) <= hi
    assert row["interval"] == roll["68"]["derived"]["HR_10"]  # one function for Trends and Parameters
    assert row["sd_str"] == f"{se:.2g}"
    info = {x["label"]: x["value"] for x in s["info"]}
    assert "delta method" in info["Ensemble"] and "centred on the estimate" in info["Ensemble"]

    # the steady-state response: centred on the curve at every pace, half-width z * SE
    r = s["response"]
    P = np.linspace(5.0, 1.5, 71)
    dd, p_d, tau_w = ens.theta_hat[2:5]
    on = P > p_d
    for i, p in enumerate(P):
        grad = np.zeros(9)
        grad[[0, 2, 3, 4, 8]] = [p, tau_w * (p - p_d) * on[i], -dd * tau_w * on[i], dd * (p - p_d) * on[i], 1.0]
        se_p = delta_se(ens, grad)
        for level in (68, 95):
            lo, hi = r[f"lo{level}"][i], r[f"hi{level}"][i]
            assert lo <= r["mid"][i] <= hi, (p, level)
            assert (lo + hi) / 2 == pytest.approx(r["mid"][i], abs=1e-9)
            assert (hi - lo) / 2 == pytest.approx(Z[level] * se_p, rel=1e-6)


def test_trends_and_parameters_agree_on_the_newest_window(tmp_path):
    """A rolling fit with no bootstrap: its newest window's derived intervals in Trends are the Parameters view's."""
    create_profile(tmp_path, "Me", pid="me")
    fx.seed_runs(tmp_path, "me", 11, every_days=1)
    p = {"window": {"kind": "boxcar", "days": 12, "until": "2026-09-11"}, "grid": {"from": "2026-09-10", "step_days": 1},
         "n_boot": 0, "cv": False, "compare": False}  # fmt: skip
    fid = rolling_fit.run(Ctx(tmp_path, p))["fit_id"]
    meta = F.read_meta(tmp_path, "me", fid)
    assert meta["estimator"] == "jackknife" and meta["ess"] >= rolling_fit.MIN_ESS
    rj = F.fit_dir(tmp_path, "me", fid) / "rolling.json"
    with TestClient(create_app(tmp_path)) as c:
        s = c.get(f"/api/p/me/fits/{fid}").json()
        r = c.get(f"/api/p/me/fits/{fid}/trends").json()["rolling"]
        assert "rerun" not in r["note"]
        trends = {q["key"]: [q["lo68"][-1], q["hi68"][-1]] for q in r["derived"]}  # oldest first
        assert trends.keys() == {row["key"] for row in s["derived"]}
        for row in s["derived"]:
            assert row["interval"] == trends[row["key"]], row["key"]
        # a rolling fit stored before the bands were centred says how to refresh them
        old = read_json(rj)
        del old["bands_version"]
        write_json(rj, old)
        note = c.get(f"/api/p/me/fits/{fid}/trends").json()["rolling"]["note"]
        assert "rerun" in note and "Through 2026-09-11" in note and "From 2026-09-10" in note


def test_bootstrap_intervals_are_the_draws_percentiles(tmp_path):
    """A bootstrap ensemble's draws are refits: its intervals stay the percentiles of the quantity over them."""
    create_profile(tmp_path, "Me", pid="me")
    fid = run_fit(tmp_path, ids=fx.seed_runs(tmp_path, "me", 4), n_boot=40, cv=False)
    f = F.load_fit(tmp_path, "me", fid)
    ens, model = f.ensemble, F.model_for(f)
    assert ens.method == "bootstrap"
    der = ens.derived(model)
    with TestClient(create_app(tmp_path)) as c:
        s = c.get(f"/api/p/me/fits/{fid}").json()
    assert s["levels"] == [68]
    for row in s["derived"]:
        assert row["interval"] == [float(x) for x in ens.band(der[row["key"]], 0.68)], row["key"]
        assert row["sd_str"] == f"{np.std(der[row['key']]):.2g}"
    P = np.linspace(5.0, 1.5, 71)
    ss = np.array([h + th[0] * P + th[2] * th[4] * np.maximum(0.0, P - th[3]) for th, h in zip(ens.draws, ens.h_typ)])
    lo, hi = ens.band(ss, 0.68)
    assert s["response"]["lo68"] == lo.tolist() and s["response"]["hi68"] == hi.tolist()
    assert {x["label"]: x["value"] for x in s["info"]}["Ensemble"] == "bootstrap, 40 draws"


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
    assert stored.meta["fit_id"] == fid and np.allclose(stored(np.array(cv["grade"])), cv["f"])
    assert stored.support == (cv["grade"][0], cv["grade"][-1]) and c["support"] == list(stored.support)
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


def as_ride_version_1(d):
    """Rewrites a stored ride fit as ride_power v1 stored it: no tau_dn, no slow_fall option."""
    res = read_json(d / "result.json")
    res["model"]["version"] = 1
    del res["model"]["options"]["slow_fall"]
    for k in ("names", "values"):
        res["params"][k] = res["params"][k][:7]
    res["params"]["free"].remove("tau_dn")
    write_json(d / "result.json", res)
    with np.load(d / "samples.npz") as z:
        arrays = dict(z)
    arrays["draws"] = arrays["draws"][:, :7]
    np.savez(d / "samples.npz", **arrays)


def test_a_version_1_ride_fit_is_refused_but_warm_starts_a_new_one(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    files = [(f"{60 + i}_ACTIVITY.fit", fx.synth_ride(i, fx.T0 + timedelta(days=i))) for i in range(3)]
    fx.A.add_files(tmp_path, "me", files)
    ids = ["60", "61", "62"]
    fid = run_fit(tmp_path, sport="ride", ids=ids, cv=False, n_boot=0)
    cold = F.load_fit(tmp_path, "me", fid)
    as_ride_version_1(F.fit_dir(tmp_path, "me", fid))
    old = F.load_fit(tmp_path, "me", fid)
    assert old.model_version == 1 and old.names == cold.names[:7] and old.ensemble.draws.shape[1] == 7
    with pytest.raises(ValueError, match="ride_power v1"):
        F.model_for(old)
    new = F.load_fit(tmp_path, "me", run_fit(tmp_path, sport="ride", ids=ids, cv=False, n_boot=0, start_from=fid))
    assert new.model_version == 2 and new.names == cold.names and "tau_dn" in new.free
    assert new.cost <= cold.cost * (1 + 1e-6)
    j = [new.names.index(n) for n in ("k", "tau", "tau_dn")]  # c_cad is not identified at a constant cadence
    assert np.allclose(new.theta[j], cold.theta[j], rtol=1e-3)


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


def test_grow_gives_the_request_and_the_question_and_starts_nothing(client, seeded):
    root, ids, fid = seeded  # made from the four ticked ids[:4]
    assert next(f for f in client.get("/api/p/me/fits").json()["fits"] if f["id"] == fid)["no_grow"] is None
    r = client.post(f"/api/p/me/fits/{fid}/grow", json={"ids": [ids[3], ids[4], ids[5]]}).json()
    assert r["added"] == ids[4:] and r["params"]["ids"] == ids and r["params"]["replaces"] == fid
    name = F.read_meta(root, "me", fid)["name"]
    assert r["question"].startswith(f"Add 2 sessions to “{name}”?") and "window" not in r["question"]
    assert F.normalize_for(root, "me", r["params"])["replaces"] == fid  # as the fit job reads it
    assert F.load_fit(root, "me", fid).session_ids == ids[:4]

    e = client.post(f"/api/p/me/fits/{fid}/grow", json={"ids": ids[:2]})
    assert e.status_code == 400 and "already has those sessions" in e.json()["error"]
    rules = run_fit(root, n_boot=0, cv=False)
    row = next(f for f in client.get("/api/p/me/fits").json()["fits"] if f["id"] == rules)
    assert "selection rules" in row["no_grow"]
    e = client.post(f"/api/p/me/fits/{rules}/grow", json={"ids": ids[:1]})
    assert e.status_code == 400 and "selection rules" in e.json()["error"]
    client.delete(f"/api/p/me/fits/{rules}")


def test_grow_question_says_what_the_window_leaves_out(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    today = datetime.now().astimezone().replace(hour=7, minute=0, second=0, microsecond=0)
    old = fx.seed_runs(tmp_path, "me", 2, first_id=100, start=today - timedelta(days=60))
    new = fx.seed_runs(tmp_path, "me", 3, first_id=200, start=today - timedelta(days=9))
    fid = run_fit(tmp_path, ids=new[:2] + old[:1], n_boot=0, cv=False, window={"kind": "boxcar", "days": 30})
    assert F.load_fit(tmp_path, "me", fid).session_ids == new[:2]  # the window holds for ticked sessions
    with TestClient(create_app(tmp_path)) as c:
        r = c.post(f"/api/p/me/fits/{fid}/grow", json={"ids": [new[2], old[1]]}).json()
    assert r["question"].endswith(
        "Its window is 30-day boxcar through today: 2 of the 5 ticked sessions fall outside it and get no weight, "
        "1 of them new."
    )
    with TestClient(create_app(tmp_path)) as c:
        r = c.post(f"/api/p/me/fits/{fid}/refit").json()
    assert r["params"]["ids"] == new[:2] + old[:1] and r["params"]["replaces"] == fid
    assert r["question"].startswith(f"Refit “{F.read_meta(tmp_path, 'me', fid)['name']}”?")
    assert "from its 3 ticked sessions" in r["question"]
    assert r["question"].endswith("1 of the 3 ticked sessions fall outside it and get no weight.")


def test_refit_gives_the_request_and_the_question_and_starts_nothing(client, seeded):
    root, ids, fid = seeded
    before = F.read_meta(root, "me", fid)
    assert next(f for f in client.get("/api/p/me/fits").json()["fits"] if f["id"] == fid)["no_refit"] is None
    r = client.post(f"/api/p/me/fits/{fid}/refit").json()
    assert r["params"]["ids"] == ids[:4] and r["params"]["replaces"] == r["params"]["start_from"] == fid
    assert "takes the place of the stored fit" in r["question"] and "window" not in r["question"]
    assert F.read_meta(root, "me", fid) == before
    rules = run_fit(root, n_boot=0, cv=False)
    q = client.post(f"/api/p/me/fits/{rules}/refit").json()
    assert q["params"]["ids"] is None and "the sessions the selection rules choose now" in q["question"]
    client.delete(f"/api/p/me/fits/{rules}")


def test_sessions_fitted_alone_reach_the_session_and_trends_views(client, seeded):
    root, ids, fid = seeded  # four sessions in the fit, two not
    own = F.read_own(F.fit_dir(root, "me", fid))
    assert own["free"] == ["k"] and list(own["sessions"]) == ids[:4]

    s = client.get(f"/api/p/me/fits/{fid}/sessions/{ids[1]}").json()
    assert len(s["own"]) == len(s["hr"]) == len(s["residual_own"]) and s["own"][-1] is not None
    labels = [n["label"] for n in s["own_numbers"]]
    assert labels[0] == "RMS error" and "HR per unit effort (k)" in labels and "Baseline" in labels
    k = next(n for n in s["own_numbers"] if n["label"].endswith("(k)"))
    assert " ± " in k["value"] and "(the fit's " in k["value"]
    out = client.get(f"/api/p/me/fits/{fid}/sessions/{ids[5]}").json()  # not in the fit: no fit of its own
    assert out["own"] is None and out["own_numbers"] is None and out["residual_own"] is None

    rows = {r["id"]: r for r in client.get(f"/api/p/me/fits/{fid}/sessions").json()["sessions"]}
    assert rows[ids[0]]["rms_own_str"] and rows[ids[0]]["rms_own"] <= rows[ids[0]]["rms"] + 0.02
    assert rows[ids[5]]["rms_own"] is None and rows[ids[5]]["rms_own_str"] == ""

    t = client.get(f"/api/p/me/fits/{fid}/trends").json()
    runs = t["runs"]
    assert runs["ids"] == ids[:4] and [q["key"] for q in runs["params"]] == ["k", "h"]
    assert [q["key"] for q in runs["derived"]][:2] == ["HR_10", "HR_8"] and "5 minutes" in runs["note"]
    for q in runs["derived"] + runs["params"]:
        (one,) = q["series"]  # one grade curve: the sessions together
        assert one["surface"] is None and len(one["value"]) == 4 and None not in one["value"]
        assert all(lo < v < hi for lo, v, hi in zip(one["lo68"], one["value"], one["hi68"]))
        assert one["trend"] and len(one["trend"]["mid"]) == 4

    # a fit made before sessions were fitted alone has none of it
    d = F.fit_dir(root, "me", fid)
    kept = (d / "own.json").read_bytes()
    (d / "own.json").unlink()
    try:
        assert client.get(f"/api/p/me/fits/{fid}/trends").json()["runs"] is None
        assert client.get(f"/api/p/me/fits/{fid}/sessions/{ids[1]}").json()["own"] is None
        assert client.get(f"/api/p/me/fits/{fid}/sessions").json()["sessions"][0]["rms_own"] is None
    finally:
        (d / "own.json").write_bytes(kept)
