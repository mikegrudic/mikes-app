"""Workout and prediction endpoints on a temporary data root, with a fit made from synthetic runs."""

import importlib.util
import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.fit import fit, jackknife
from hrmodel.models import RunGapModel, quad_f
from hrmodel.sessions import make_session

from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.store import routes as route_store
from mikes_app.store.profiles import create_profile

DATA = Path(__file__).parent.parent / "data"
RUN = RunGapModel()
TRUE = np.array([12.0, 45.0, 0.02, 2.3, 700.0, 4.0, 15.0, 14.0])
T0 = datetime(2026, 11, 1, 7, tzinfo=UTC)
TEXT = "10min easy\n3x\n  3min @ 6:30/mi\n  2min jog\n5min @ 8:00/mi +3%\n"
FID = "20261201-070000-000001"


def synthetic_fit(n=10, seed=0):
    rng = np.random.default_rng(seed)
    sessions = []
    for i in range(n):
        t = np.arange(1200.0)
        v = np.repeat(rng.uniform(2.0, 3.8, 6), 200)
        g = 5 * np.sin(2 * np.pi * t / 400 + rng.uniform(0, 6))
        s = make_session(t, np.r_[110.0, np.full(1199, np.nan)], {"v": v, "g": g}, id=f"a{i}",
                         start=T0 + timedelta(days=2 * i))  # fmt: skip
        s.hr = RUN.predict(TRUE, np.full(1200, rng.normal(60, 2)), s) + rng.normal(0, 1, 1200)
        sessions.append(s)
    f = fit(RUN, sessions, fix={"d": 0.02, "p_d": 2.3, "tau_w": 700.0})
    f.ensemble = jackknife(f, n_draws=200)
    return f


def seed_fit(root, pid, heldout_rms=3.5):
    """A run fit in the store's layout, made current."""
    fits = pytest.importorskip("mikes_app.store.fits")
    f = synthetic_fit()
    d = fits.fits_dir(root, pid) / FID
    f.save(d)
    meta = {"id": FID, "sport": "run", "created": "2026-12-01T07:00:00-05:00", "name": "Synthetic",
            "window": {"kind": "single"}, "surface": "road", "heldout_rms": heldout_rms, "n_sessions": 10}  # fmt: skip
    (d / "meta.json").write_text(json.dumps(meta))
    fits.set_current(root, pid, "run", FID)
    return f


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    create_profile(tmp_path, "Alex", pid="alex", units="metric")
    with TestClient(create_app(tmp_path)) as c:
        c.root = tmp_path
        yield c


# ---------------------------------------------------------------- workouts


def test_workout_library(client):
    assert client.get("/api/p/me/workouts").json() == {"workouts": []}
    r = client.post("/api/p/me/workouts", json={"name": " Tuesday ", "sport": "run", "text": "10 min easy\n"})
    assert r.status_code == 200
    w = r.json()
    assert w["name"] == "Tuesday" and w["text"] == "10min easy\n"  # stored normalized
    w2 = client.post("/api/p/me/workouts", json={"name": "Ride", "sport": "ride", "text": "8min @ 250W\n"}).json()
    rows = client.get("/api/p/me/workouts").json()["workouts"]
    assert [x["id"] for x in rows] == [w2["id"], w["id"]] and set(rows[0]) == {
        "id",
        "name",
        "sport",
        "created",
        "updated",
    }
    up = client.put(f"/api/p/me/workouts/{w['id']}", json={"name": "Tue", "sport": "run", "text": TEXT}).json()
    assert up["text"] == TEXT and client.get(f"/api/p/me/workouts/{w['id']}").json()["name"] == "Tue"
    bad = client.post("/api/p/me/workouts", json={"name": "x", "sport": "run", "text": "10min\nfoo\n"})
    assert bad.status_code == 400 and "line 2" in bad.json()["error"]
    assert client.delete(f"/api/p/me/workouts/{w['id']}").json() == {"ok": True}
    assert client.get(f"/api/p/me/workouts/{w['id']}").status_code == 404


def test_parse_preview_and_errors(client):
    r = client.post(
        "/api/p/me/workouts/parse", json={"sport": "run", "text": "10 min easy\n3x\n  3min @ 6:30/mi\n"}
    ).json()
    assert r["ok"] and r["errors"] == [] and r["text"] == "10min easy\n3x\n  3min @ 6:30/mi\n"
    assert len(r["steps"]) == 4 and r["steps"][1]["rep"] == "1/3" and r["steps"][1]["target_str"] == "6:30 /mi"
    assert r["steps"][0]["target_str"] == "easy: 10:00 /mi"
    assert r["totals"]["duration_str"] == "19:00" and r["totals"]["distance_str"].endswith(" mi")
    strip = r["intensity"]
    assert strip["invert"] and len(strip["t"]) == len(strip["y"]) and strip["ticks"]
    assert strip["y"][-1] == pytest.approx(6.5)
    bad = client.post("/api/p/me/workouts/parse", json={"sport": "run", "text": "10min easy\n3x\n2mi @ 200W\n"}).json()
    assert not bad["ok"] and bad["steps"] == [] and bad["text"] is None
    assert [e["line"] for e in bad["errors"]] == [2, 3] and "watts" in bad["errors"][1]["message"]
    ride = client.post("/api/p/me/workouts/parse", json={"sport": "ride", "text": "10min @ 50% -> 70%\n"}).json()
    assert ride["steps"][0]["target_str"] == "50% → 70%: 125 W → 175 W" and ride["intensity"]["label"] == "Power (W)"
    km = client.post("/api/p/alex/workouts/parse", json={"sport": "run", "text": "1km easy\n"}).json()
    assert km["steps"][0]["target_str"] == "easy: 6:13 /km" and km["totals"]["distance_str"] == "1.00 km"


def test_import(client):
    zwo = (DATA / "workout_sample.zwo").read_bytes()
    r = client.post("/api/p/me/workouts/import", files={"file": ("sample.zwo", zwo)}).json()
    assert (
        r["sport"] == "ride"
        and r["name"] == "Sample over-unders"
        and r["text"].startswith("10min @ 40% -> 75% 85rpm\n")
    )
    assert len(r["notes"]) == 3
    parsed = client.post("/api/p/me/workouts/parse", json={"sport": r["sport"], "text": r["text"]}).json()
    assert parsed["ok"]
    fit_file = (DATA / "workout_repeats.fit").read_bytes()
    f = client.post("/api/p/me/workouts/import", files={"file": ("repeats.fit", fit_file)}).json()
    assert f["sport"] == "run" and f["text"].splitlines()[1] == "5x" and len(f["notes"]) == 3
    bad = client.post("/api/p/me/workouts/import", files={"file": ("x.txt", b"hello")})
    assert bad.status_code == 400 and "zwo" in bad.json()["error"]


def test_settings(client):
    s = client.get("/api/p/me/predict/settings").json()
    assert (s["easy_pace"], s["threshold_pace"], s["pace_unit"], s["ftp_w"], s["cadence_rpm"]) == (
        "10:00",
        "7:30",
        "mi",
        250,
        90,
    )
    s = client.put("/api/p/me/predict/settings", json={"easy_pace": "9:30", "ftp_w": 300}).json()
    assert s["easy_pace"] == "9:30" and s["threshold_pace"] == "7:30" and s["ftp_w"] == 300
    r = client.post("/api/p/me/workouts/parse", json={"sport": "run", "text": "10min easy\n"}).json()
    assert r["steps"][0]["target_str"] == "easy: 9:30 /mi"
    bad = client.put("/api/p/me/predict/settings", json={"easy_pace": "fast"})
    assert bad.status_code == 400 and "m:ss" in bad.json()["error"]
    assert client.get("/api/p/alex/predict/settings").json()["easy_pace"] == "6:13"


def test_recovery_pace_setting(client):
    """Unset, recovery is easy pace; set, it is its own; cleared, easy again."""
    url = "/api/p/me/predict/settings"

    def recovery():
        r = client.post("/api/p/me/workouts/parse", json={"sport": "run", "text": "10min recovery\n"}).json()
        return r["steps"][0]["target_str"]

    s = client.get(url).json()
    assert (s["recovery_pace"], s["recovery_pace_derived"]) == ("", "10:00")
    s = client.put(url, json={"easy_pace": "9:00", "recovery_pace": "11:30"}).json()
    assert (s["easy_pace"], s["recovery_pace"]) == ("9:00", "11:30")
    assert recovery() == "recovery: 11:30 /mi"
    s = client.put(url, json={"recovery_pace": ""}).json()
    assert (s["recovery_pace"], s["recovery_pace_derived"]) == ("", "9:00")
    assert recovery() == "recovery: 9:00 /mi"


RACES = ("pace_3k", "pace_5k", "pace_10k")


def race(s, suffix=""):
    return tuple(s[k + suffix] for k in RACES)


def test_race_pace_settings(client):
    url = "/api/p/me/predict/settings"
    s = client.get(url).json()
    assert race(s) == ("", "", "") and race(s, "_derived") == ("6:52", "7:05", "7:23")
    assert race(client.get("/api/p/alex/predict/settings").json(), "_derived") == ("4:16", "4:24", "4:35")

    s = client.put(url, json={"pace_5k": "6:45", "ftp_w": 300}).json()
    assert race(s) == ("", "6:45", "") and race(s, "_derived") == ("6:52", "7:05", "7:23")
    assert race(client.get(url).json()) == ("", "6:45", "")
    s = client.put(url, json={"threshold_pace": "7:00", "ftp_w": 310}).json()  # leaves the set pace alone
    assert race(s) == ("", "6:45", "") and race(s, "_derived") == ("6:23", "6:35", "6:52")

    def target(text):
        return client.post("/api/p/me/workouts/parse", json={"sport": "run", "text": text}).json()["steps"][0]

    assert target("3min @ 5k\n")["target_str"] == "5k: 6:45 /mi"
    assert target("3min 10k pace\n")["target_str"] == "10k: 6:52 /mi"

    s = client.put(url, json={"pace_5k": "  "}).json()
    assert race(s) == ("", "", "") and s["pace_5k_derived"] == "6:35"
    assert race(client.get(url).json()) == ("", "", "")
    assert target("3min @ 5k\n")["target_str"] == "5k: 6:35 /mi"

    bad = client.put(url, json={"pace_3k": "fast"})
    assert bad.status_code == 400 and "3k pace must be m:ss per mi" in bad.json()["error"]
    assert race(client.get(url).json()) == ("", "", "")
    assert client.get(url).json()["pace_5k_source"] == "5k pace from threshold pace (Riegel 1.06); no current run fit"


def model_ui():
    spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).parents[1] / "ui" / "test_model_ui.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fast_stretch(t, hr, v):
    v[200:400] = 5.5  # 400 s at 5.5 m/s: faster than any of the fitted runs
    return hr, v


def test_race_pace_defaults_follow_the_capability_estimate(client):
    from mikes_app.jobs.kinds import fit as fit_kind
    from mikes_app.store import activities as A
    from mikes_app.store import efforts as SE
    from mikes_app.store import fits as F
    from mikes_app.store import workouts as store

    mu, root = model_ui(), client.root
    ids = mu.fx.seed_runs(root, "me", 4)
    until = SE.local_date(A.get_activity(root, "me", ids[-1])).isoformat()
    # faster runs the estimate must leave out: one after the fit's dates, one on trail
    later = mu.fx.synth_run(90, mu.fx.T0 + timedelta(days=30), corrupt=fast_stretch)
    trail = mu.fx.synth_run(91, mu.fx.T0 + timedelta(days=1), sub_sport="trail", corrupt=fast_stretch)
    A.add_files(root, "me", [("9000_ACTIVITY.fit", later), ("9001_ACTIVITY.fit", trail)])
    params = {"ids": ids, "slow": False, "n_boot": 0, "compare": True, "window": {"kind": "single", "until": until}}
    fid = fit_kind.run(mu.Ctx(root, params))["fit_id"]  # made current
    rows = client.get(f"/api/p/me/fits/{fid}/efforts", params={"sessions": "range"}).json()["table"]["rows"]
    est = {r["name"]: r["est_s"] for r in rows}
    meta = F.read_meta(client.root, "me", fid)
    _, hi = SE.fit_range(meta)
    s = client.get("/api/p/me/predict/settings").json()
    exact = store.race_defaults(client.root, "me", store.get_settings(client.root, "me").threshold_pace)
    for k, name, d in (("3k", "3 km", 3000), ("5k", "5 km", 5000), ("10k", "10 km", 10000)):
        assert exact[k][0] == pytest.approx(est[name] / d, rel=1e-12)
        per_mi = round(est[name] / d * 1609.344)
        assert s[f"pace_{k}_derived"] == f"{per_mi // 60}:{per_mi % 60:02d}"
        assert s[f"pace_{k}_source"] == (f"{k} pace from the capability estimate of fit '{meta['name']}', "
                                         f"through {hi.isoformat()}")  # fmt: skip
    assert s["pace_5k_derived"] != "7:05"  # not Riegel's from threshold pace

    def target(text):
        return client.post("/api/p/me/workouts/parse", json={"sport": "run", "text": text}).json()["steps"][0]

    assert target("3min @ 5k\n")["target_str"] == f"5k: {s['pace_5k_derived']} /mi"
    s = client.put("/api/p/me/predict/settings", json={"pace_5k": "6:00"}).json()
    assert target("3min @ 5k\n")["target_str"] == "5k: 6:00 /mi"
    assert target("3min @ 10k\n")["target_str"] == f"10k: {s['pace_10k_derived']} /mi"
    body = {
        "source": {"kind": "workout", "sport": "run", "text": "3min @ 10k\n"},
        "baseline": {"mode": "manual", "bpm": 60},
    }
    r = client.post("/api/p/me/predict", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["steps"][0]["target_str"] == f"10k: {s['pace_10k_derived']} /mi"

    # kept between loads of the settings: a fast run added in the fit's dates counts from the next load
    fast = mu.fx.synth_run(92, mu.fx.T0 + timedelta(days=3), corrupt=fast_stretch)
    A.add_files(root, "me", [("9002_ACTIVITY.fit", fast)])
    before = s["pace_3k_derived"]
    assert target("3min @ 3k\n")["target_str"] == f"3k: {before} /mi"
    after = client.get("/api/p/me/predict/settings").json()["pace_3k_derived"]
    assert len(after) == len(before) and after < before  # m:ss, faster
    assert target("3min @ 3k\n")["target_str"] == f"3k: {after} /mi"


# ---------------------------------------------------------------- prediction


def test_predict_without_a_fit(client):
    pytest.importorskip("mikes_app.store.fits")
    r = client.post("/api/p/me/predict", json={"source": {"kind": "workout", "sport": "run", "text": TEXT}})
    assert r.status_code == 400 and "no run fit yet" in r.json()["error"]
    fits = client.get("/api/p/me/predict/fits?sport=run").json()
    assert fits["fits"] == [] and "on Data and Modeling" in fits["message"]


def test_predict_workout(client):
    f = seed_fit(client.root, "me")
    fits = client.get("/api/p/me/predict/fits?sport=run").json()
    assert fits["current"] == FID and fits["fits"][0]["label"].startswith("Synthetic")
    when = (max(f.dates) + timedelta(days=7)).date().isoformat()
    b = client.get(f"/api/p/me/predict/baseline?sport=run&date={when}").json()
    assert "±" in b["str"] and "7 days after" in b["detail"]
    for days, text in ((-1, "1 day before"), (-3, "3 days before"), (1, "1 day after")):
        on = (max(f.dates) + timedelta(days=days)).date().isoformat()
        assert text in client.get(f"/api/p/me/predict/baseline?sport=run&date={on}").json()["detail"]
    body = {"source": {"kind": "workout", "sport": "run", "text": TEXT}, "date": when, "threshold_bpm": 130}
    r = client.post("/api/p/me/predict", json=body)
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["levels"] == [68, 95] and p["fit"]["n_draws"] == 200 and p["fit"]["heldout_str"] == "3.5 bpm"
    c = p["chart"]
    assert len(c["t"]) == len(c["median"]) == len(c["bands"]["68"][0]) == len(c["bands"]["95"][1])
    assert all(lo <= m <= hi for lo, m, hi in zip(c["bands"]["68"][0], c["median"], c["bands"]["68"][1]))
    assert c["outer"] is None and c["t"][-1] == pytest.approx(30.0)
    assert len(p["steps"]) == 8 and p["steps"][1]["rep"] == "1/3"
    assert p["steps"][1]["mean_str"].count("(") == 1 and "–" in p["steps"][1]["peak_str"]
    assert p["baseline"]["mode"] == "forecast" and p["baseline"]["str"] == b["str"]
    assert p["threshold"]["str"] and p["threshold"]["seconds"]["lo"] <= p["threshold"]["seconds"]["hi"]
    assert "heat, altitude" in p["excluded"] and p["notes"][-1] == p["excluded"]
    manual = client.post(
        "/api/p/me/predict", json={**body, "baseline": {"mode": "manual", "bpm": 58}, "outer": True}
    ).json()
    assert manual["baseline"]["str"] == "58 bpm"
    o = manual["chart"]["outer"]["95"]
    assert all(a < b for a, b in zip(o[0], manual["chart"]["bands"]["95"][0]))
    missing = client.post("/api/p/me/predict", json={**body, "baseline": {"mode": "manual"}})
    assert missing.status_code == 400 and "bpm" in missing.json()["error"]
    bad = client.post("/api/p/me/predict", json={**body, "source": {"kind": "workout", "sport": "run", "text": "x"}})
    assert bad.status_code == 400 and "line 1" in bad.json()["error"]
    ride = client.post("/api/p/me/predict", json={"source": {"kind": "workout", "sport": "ride", "text": "10min easy"}})
    assert ride.status_code == 400 and "no ride fit" in ride.json()["error"]


def test_predict_workout_at_race_pace(client):
    seed_fit(client.root, "me")
    client.put("/api/p/me/predict/settings", json={"pace_3k": "6:10"})
    text = "10min easy\n4x\n  1:30 @ 5k\n  1:30 jog\n1:00:00 3k\n"
    r = client.post("/api/p/me/predict", json={"source": {"kind": "workout", "sport": "run", "text": text}})
    assert r.status_code == 200, r.text
    p = r.json()
    assert len(p["steps"]) == 10 and p["chart"]["t"][-1] == pytest.approx(82.0)
    hard = p["steps"][1]
    assert (hard["label"], hard["duration_str"], hard["target_str"]) == ("90s 5k", "1:30", "5k: 7:05 /mi")
    assert p["steps"][-1]["target_str"] == "3k: 6:10 /mi" and p["steps"][-1]["duration_str"] == "1:00:00"
    assert p["steps"][1]["mean"]["mid"] > p["steps"][2]["mean"]["mid"]  # harder than the jog after it


def test_predict_route_uses_the_saved_plan(client):
    theta = seed_fit(client.root, "me").theta
    route = route_store.add_route(client.root, "me", (DATA / "Escarpment_Race.gpx").read_bytes())
    rid = route["id"]
    body = {"source": {"kind": "route", "rid": rid}, "baseline": {"mode": "manual", "bpm": 60}}
    p = client.post("/api/p/me/predict", json=body).json()
    assert "default plan settings" in " ".join(p["notes"])
    r = client.put(f"/api/p/me/routes/{rid}/plan/settings", json={"target": {"field": "time", "text": "6:00:00"}})
    assert r.status_code == 200
    p = client.post("/api/p/me/predict", json=body).json()
    assert "last saved" in " ".join(p["notes"]) and p["totals"]["duration_str"] == "6:00:00"
    assert p["chart"]["t"][-1] == pytest.approx(360.0) and len(p["chart"]["t"]) <= 1600
    assert (
        len(p["steps"]) == math.ceil(route["distance_m"] / 1609.344)
        and p["steps"][0]["label"] == "to 1.00 mi"
        and p["steps"][0]["target_str"].endswith("/mi")
    )
    assert p["intensity"]["label"] == "Pace (/mi)"
    # flat-equivalent distance: the fit's grade factor along the route's profile
    from mikes_app.server.routes_predict import saved_plan

    prof = saved_plan(client.root, "me", rid)[0].plan.profile
    x = np.linspace(0, prof.distance[-1], 400_001)  # grade linear between profile points, as the plan samples it
    along = np.mean(quad_f(*theta[5:8], np.interp(x, prof.distance, prof.grade))) * x[-1]
    tot = p["totals"]
    assert tot["graded_m"] == pytest.approx(along, rel=1e-4) and tot["graded_m"] > tot["distance_m"]


def test_grade_adjusted_distance(client):
    theta = seed_fit(client.root, "me").theta

    def totals(text):
        body = {"source": {"kind": "workout", "sport": "run", "text": text}, "baseline": {"mode": "manual", "bpm": 60}}
        r = client.post("/api/p/me/predict", json=body)
        assert r.status_code == 200, r.text
        return r.json()["totals"]

    flat = totals("10min easy\n3x\n  3min @ 6:30/mi\n  2min jog\n1:30 rest\n10min @ easy -> threshold\n")
    assert flat["graded_m"] == pytest.approx(flat["distance_m"], rel=1e-9)
    assert flat["graded_str"] == flat["distance_str"]
    # average GAP: the time over the grade-adjusted distance, here the plain average pace
    assert flat["gap_str"] == fmt.pace(flat["duration_s"] / flat["distance_m"], "imperial")
    f4 = float(quad_f(*theta[5:8], 4.0))
    assert f4 > 1.1
    hill = totals("2mi @ 7:00/mi +4%\n")
    assert hill["graded_m"] == pytest.approx(2 * 1609.344 * f4, rel=1e-9)
    assert hill["gap_str"] == fmt.pace(14 * 60 / (2 * 1609.344 * f4), "imperial")  # 2 mi in 14 min, graded
    both = totals("10min easy\n2mi @ 7:00/mi +4%\n")
    assert both["graded_m"] == pytest.approx(both["distance_m"] + 2 * 1609.344 * (f4 - 1), rel=1e-9)


def test_plan_hr_strip_is_the_route_forecast(client):
    seed_fit(client.root, "me")
    rid = route_store.add_route(client.root, "me", (DATA / "Escarpment_Race.gpx").read_bytes())["id"]
    settings = {"target": {"field": "time", "text": "5:30:00"}, "fatigue_pct": 4, "reverse": True}
    assert client.put(f"/api/p/me/routes/{rid}/plan/settings", json=settings).status_code == 200
    p = client.post("/api/p/me/predict", json={"source": {"kind": "route", "rid": rid}}).json()
    s = client.post(f"/api/p/me/routes/{rid}/plan/hr", json=settings).json()
    assert s["ok"] and s["levels"] == p["levels"] == [68, 95]
    c = p["chart"]
    assert s["t"] == c["t"] and s["median"] == c["median"] and s["bands"] == c["bands"]  # the same numbers exactly
    plan = client.post(f"/api/p/me/routes/{rid}/plan", json=settings).json()
    x = np.array(s["x"])
    assert x[0] == 0 and x[-1] == pytest.approx(plan["strips"][0]["x"][-1]) and np.all(np.diff(x) >= 0)
    assert s["x_format"] == plan["strips"][0]["x_format"] and s["y_format"]["unit"] == "bpm"
    assert (
        s["notes"][0] == f"Baseline {p['baseline']['str']}, the Predict tab's default: the {p['baseline']['detail']}."
    )
    assert s["notes"][-1] == p["excluded"]
    faster = client.post(f"/api/p/me/routes/{rid}/plan/hr", json={**settings, "target": None}).json()
    assert faster["t"][-1] < s["t"][-1] and faster["median"] != s["median"]


def test_plan_hr_follows_limits_and_stands_still_at_aid_stations(client):
    """The forecast runs along the limited plan, and through an aid-station stop it stays at the station's distance
    while heart rate falls."""
    seed_fit(client.root, "me")
    gpx = (DATA / "Escarpment_Race.gpx").read_bytes().replace(b"<name>Dutcher Notch</name>", b"<name>AS 3</name>")
    rid = route_store.add_route(client.root, "me", gpx)["id"]
    time = {"field": "time", "text": "5:30:00"}
    lim = [{"quantity": "vspeed", "bound": "max_descent", "text": "1500"}]
    free = client.post(f"/api/p/me/routes/{rid}/plan/hr", json={"target": time}).json()
    s = client.post(f"/api/p/me/routes/{rid}/plan/hr", json={"target": time, "limits": lim, "aid_stop_min": 20}).json()
    plan = client.post(f"/api/p/me/routes/{rid}/plan", json={"target": time, "limits": lim, "aid_stop_min": 20}).json()
    assert s["ok"] and s["t"][-1] == pytest.approx(330.0) == pytest.approx(free["t"][-1])
    assert any(m["key"] == "limited" for m in plan["metrics"]) and s["median"] != free["median"]
    (row,) = [r for r in plan["splits"]["rows"] if r["aid"]]
    arrive, leave = row["num"]["cumulative"] / 60, row["num"]["leave"] / 60
    t, x, hr = (np.array(s[k]) for k in ("t", "x", "median"))
    still = (t > arrive + 1) & (t < leave - 1)
    assert still.sum() > 3 and np.ptp(x[still]) == pytest.approx(0.0, abs=1e-9)
    assert x[still][0] == pytest.approx(row["num"]["label"], abs=1e-6)
    assert hr[still][-1] < hr[still][0] - 1  # recovering while stopped


def test_plan_hr_without_a_usable_fit(client, monkeypatch):
    rid = route_store.add_route(client.root, "me", (DATA / "Escarpment_Race.gpx").read_bytes())["id"]
    r = client.post(f"/api/p/me/routes/{rid}/plan/hr", json={})
    assert r.status_code == 200 and r.json() == {"ok": False, "message": no_fit_message()}
    seed_fit(client.root, "me")
    monkeypatch.setattr(RunGapModel, "version", RUN.version + 1)
    m = client.post(f"/api/p/me/routes/{rid}/plan/hr", json={}).json()
    assert not m["ok"] and "cannot forecast" in m["message"] and f"v{RUN.version}" in m["message"]
    assert m["message"].endswith("Fit the model again on Data and Modeling.")
    bad = client.post(f"/api/p/me/routes/{rid}/plan/hr", json={"target": {"field": "time", "text": "x"}})
    assert bad.status_code == 400  # a plan error is an error, as for the plan itself


def no_fit_message():
    return "There is no run fit yet. Fit the model on Data and Modeling first."
