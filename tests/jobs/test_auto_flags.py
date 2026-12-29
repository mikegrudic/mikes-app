"""Samples no person produces, and heart rates far from the chest strap's, found automatically: each rule and its
margin, never on clean recordings, left out of fits like flagged stretches, shown in the Sessions view, recorded
with a fit, and in the cache keys."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.sessions import make_session

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import efforts as SE
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("bad_data_fit", TESTS / "jobs" / "test_bad_data_fit.py")
bd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bd)
fx = bd.fx

GLITCH = (600, 640)  # s: the strap reports 252 bpm for 40 s


def hr_glitch(t, hr, v):
    hr[(t >= GLITCH[0]) & (t < GLITCH[1])] = 252.0
    return hr, v


def test_each_rule_fires_on_its_sample_and_margin():
    t = np.arange(0.0, 900.0)
    hr, v, g = np.full(900, 140.0), np.full(900, 3.0), np.zeros(900)
    hr[100], hr[200], v[300], g[400] = 12.0, 252.0, 20.0, -150.0
    hr[500], hr[507] = 260.0, 255.0  # two close together: one stretch
    g[600], g[700] = 40.0, -80.0  # at 3 m/s: climbing at 1.2 m/s, descending at 2.4 m/s
    out = A.detect(make_session(t, hr, {"v": v, "g": g}))
    assert [(r["from"], r["to"], r["reason"]) for r in out] == [
        (95.0, 105.0, "heart rate 12 bpm"),
        (195.0, 205.0, "heart rate 252 bpm"),
        (295.0, 305.0, "speed 20.0 m/s"),
        (395.0, 405.0, "grade −150 %; vertical speed −4.5 m/s"),
        (495.0, 512.0, "heart rate 260 bpm"),
        (595.0, 605.0, "vertical speed +1.2 m/s"),
        (695.0, 705.0, "vertical speed −2.4 m/s"),
    ]
    assert all(r["auto"] for r in out)
    assert [r["hr_only"] for r in out] == [True, True, False, False, True, False, False]
    # at the bounds nothing fires: a sprint, a wall of a hill, a low or high but human heart rate
    hr[:], v[:], g[:] = 140.0, 3.0, 0.0
    hr[10], hr[20], v[30], g[40], g[50] = A.HR_MIN_BPM, A.HR_MAX_BPM, A.MAX_RUN_SPEED, A.MAX_GRADE_PCT, -99.0
    v[40], v[50] = 0.9, A.MAX_DESCENT  # vertically 0.9 m/s up and 0.99 MAX_DESCENT down
    g[60], v[60] = 25.0, 4.0  # climbing at MAX_CLIMB
    assert A.detect(make_session(t, hr, {"v": v, "g": g})) == []
    # a 20 s hill sprint: fast, steep, the heart rate lagging low
    v[600:620], g[600:620], hr[600:620] = 7.0, 13.0, 95.0
    # a steep hike and a fast steep descent: 0.24 m/s up, 0.9 m/s down
    v[700:800], g[700:800] = 0.6, 40.0
    v[800:880], g[800:880] = 3.0, -30.0
    assert A.detect(make_session(t, hr, {"v": v, "g": g})) == []
    # rides have no speed or grade; the stretch stops at the ends of the session
    w = np.full(900, 200.0)
    hr[:] = 140.0
    hr[2] = 0.5
    (r,) = A.detect(make_session(t, hr, {"w": w, "cad": np.full(900, 85.0)}))
    assert (r["from"], r["to"]) == (0.0, 7.0)


def test_never_fires_on_the_clean_synthetic_sessions(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    ids = fx.seed_runs(tmp_path, "me", 6)
    files = [(f"{5000 + i}_ACTIVITY.fit", fx.synth_ride(i, fx.T0 + timedelta(days=i, hours=5))) for i in range(3)]
    ids += [r["id"] for r in A.add_files(tmp_path, "me", files)["added"]]
    for aid in ids:
        assert A.detect(A.load_session(tmp_path, "me", aid)) == []
    # nor on the corruptions of the manual-flag tests, which are plausible values in the wrong place
    for k, corrupt in bd.CORRUPT.items():
        raw = fx.synth_run(k, fx.T0 + timedelta(days=30 + k), corrupt=corrupt)
        (row,) = A.add_files(tmp_path, "me", [(f"{7000 + k}_ACTIVITY.fit", raw)])["added"]
        assert A.detect(A.load_session(tmp_path, "me", row["id"])) == []


def library(root):
    """Five synthetic runs, the third with a 252 bpm strap glitch."""
    create_profile(root, "Me", pid="me")
    files = [
        (f"{1000 + i}_ACTIVITY.fit", fx.synth_run(i, fx.T0 + timedelta(days=2 * i), h=100 + i % 3,
                                                  corrupt=hr_glitch if i == 2 else None))
        for i in range(5)
    ]  # fmt: skip
    return [r["id"] for r in A.add_files(root, "me", files)["added"]]


def test_a_heart_rate_glitch_spoils_a_fit_only_without_the_detector(tmp_path, monkeypatch):
    shown = bd.SHOWN
    ids = library(tmp_path / "glitch")
    on = bd.fitted(tmp_path / "glitch", ids)
    with monkeypatch.context() as m:
        m.setattr(A, "detect", lambda s: [])
        off = bd.fitted(tmp_path / "glitch", ids)
    clean_root = tmp_path / "clean"
    create_profile(clean_root, "Me", pid="me")
    files = [(f"{1000 + i}_ACTIVITY.fit", fx.synth_run(i, fx.T0 + timedelta(days=2 * i), h=100 + i % 3))
             for i in range(5)]  # fmt: skip
    clean_ids = [r["id"] for r in A.add_files(clean_root, "me", files)["added"]]
    clean = bd.fitted(clean_root, clean_ids)
    for name, (f, meta, b, *_) in (("clean", clean), ("glitch, detector off", off), ("glitch, detector on", on)):
        print(f"{name:22s} k, tau, a, b, c = {np.round(f.theta[shown], 3)}; held-out RMS {meta['heldout_rms']:.3f} bpm")
    k_tau_a = [0, 1, 5]
    assert np.allclose(on[0].theta[k_tau_a], clean[0].theta[k_tau_a], rtol=0.02)
    assert abs(on[1]["heldout_rms"] - clean[1]["heldout_rms"]) < 0.05
    assert off[1]["heldout_rms"] > 3 * clean[1]["heldout_rms"]
    # the fit records the stretch it left out, with the margin
    assert on[1]["bad"] == {ids[2]: [[GLITCH[0] - A.AUTO_MARGIN_S, GLITCH[1] - 2 + A.AUTO_MARGIN_S]]}
    assert off[1]["bad"] == {}


def test_sessions_view_lists_the_stretch_and_a_fit_without_it_differs(tmp_path, monkeypatch):
    ids = library(tmp_path)
    with monkeypatch.context() as m:
        m.setattr(A, "detect", lambda s: [])
        fid = fit_kind.run(bd.Ctx(tmp_path, {**bd.PARAMS, "ids": ids}))["fit_id"]
    with TestClient(create_app(tmp_path)) as client:
        rows = {r["id"]: r for r in client.get(f"/api/p/me/fits/{fid}/sessions").json()["sessions"]}
        assert rows[ids[2]]["n_bad"] == 1 and rows[ids[2]]["bad_differs"] and rows[ids[2]]["bad_mark"] == "flags differ"
        assert "automatic: heart rate 252 bpm" in rows[ids[2]]["bad_str"]
        assert not any(rows[a]["bad_differs"] or rows[a]["n_bad"] for a in ids if a != ids[2])
        s = client.get(f"/api/p/me/fits/{fid}/sessions/{ids[2]}").json()
        (b,) = s["bad"]
        assert b["auto"] and b["reason"] == "heart rate 252 bpm" and b["range_str"] == "9:55–10:43"
        assert "Flags differ" in s["bad_note"]
        # a manual flag over the same stretch makes the detected one add nothing; removing every manual flag
        # leaves it in place
        client.patch(f"/api/p/me/activities/{ids[2]}", json={"bad": [{"from": 590, "to": 660, "reason": "strap"}]})
        s = client.get(f"/api/p/me/fits/{fid}/sessions/{ids[2]}").json()
        assert [x["auto"] for x in s["bad"]] == [False, True]
        client.patch(f"/api/p/me/activities/{ids[2]}", json={"bad": []})
        assert [x["auto"] for x in client.get(f"/api/p/me/fits/{fid}/sessions/{ids[2]}").json()["bad"]] == [True]
    # a fit made now has it and agrees
    fid2 = fit_kind.run(bd.Ctx(tmp_path, {**bd.PARAMS, "ids": ids}))["fit_id"]
    assert not any(p["bad_differs"] for p in F.performance(tmp_path, "me", fid2))


def test_cache_keys_include_the_detected_stretches(tmp_path, monkeypatch):
    ids = library(tmp_path)
    fid = fit_kind.run(bd.Ctx(tmp_path, {**bd.PARAMS, "ids": ids}))["fit_id"]
    params = F.read_meta(tmp_path, "me", fid)["params"]
    # the per-session perf cache
    F.performance(tmp_path, "me", fid)
    perf = read_json(F.fit_dir(tmp_path, "me", fid) / "perf.json")
    assert perf[ids[2]]["fp"][-1] == [[595.0, 643.0]] and len(perf[ids[0]]["fp"]) == 3
    # the efforts cache, through the fingerprint
    src = SE.Source(tmp_path, "me", fid)
    with_auto = src.fingerprint(ids[2])
    with monkeypatch.context() as m:
        m.setattr(A, "auto_stretches", lambda *a, **k: [])
        assert src.fingerprint(ids[2]) != with_auto
    # the cache of detected stretches is rebuilt for a new detector version
    loads = []
    real = A.load_session
    monkeypatch.setattr(A, "load_session", lambda *a, **k: loads.append(a[2]) or real(*a, **k))
    assert A.auto_stretches(tmp_path, "me", ids[2], F.grade_window(params), F.run_speed(params))
    assert loads == []
    monkeypatch.setattr(A, "DETECTOR_VERSION", A.DETECTOR_VERSION + 1)
    A.auto_stretches(tmp_path, "me", ids[2], F.grade_window(params), F.run_speed(params))
    assert loads == [ids[2]]


def test_best_efforts_cut_at_the_detected_stretch(tmp_path):
    """A planted impossible speed and a planted grade spike set no record, and no window spans them."""
    create_profile(tmp_path, "Me", pid="me")
    ids = fx.seed_runs(tmp_path, "me", 4)
    fid = fit_kind.run(bd.Ctx(tmp_path, {**bd.PARAMS, "ids": ids}))["fit_id"]
    t = np.arange(0.0, 1200.0)
    v = np.full(len(t), 3.0)
    v[300:303] = 40.0  # a distance jump
    alt = np.full(len(t), 300.0)
    alt[800:] -= 60.0  # the barometer drops 60 m within a second: a grade far past 100 %
    raw = fx.activity_fit(t, np.full(len(t), 140.0), start=fx.T0 + timedelta(days=20), speed=v, altitude=alt)
    (row,) = A.add_files(tmp_path, "me", [("9200_ACTIVITY.fit", raw)])["added"]
    auto = A.auto_stretches(tmp_path, "me", row["id"], 20.0, "distance")
    reasons = " ".join(r["reason"] for r in auto)
    assert "speed" in reasons and "grade" in reasons
    _, (line,), _ = SE.best_efforts(tmp_path, "me", fid, [(None, None)], "all")
    for j in range(len(line.env.best)):
        if line.env.which[j] >= 0 and line.rows[line.env.which[j]]["id"] == row["id"]:
            a, b = line.env.start[j], line.env.start[j] + SE.E.DURATIONS[j]
            assert all(b <= r["from"] or a >= r["to"] for r in auto)
    assert np.nanmax(line.env.best) < 10.0  # nothing near the planted 40 m/s


def test_a_steep_hike_and_a_fast_steep_descent_as_recorded_are_not_flagged(tmp_path):
    """+40 % at 0.6 m/s (0.24 m/s vertically) and -30 % at 3 m/s (0.9 m/s), with their grade and speed computed
    from the recording as for any run."""
    create_profile(tmp_path, "Me", pid="me")
    t = np.arange(0.0, 2400.0)
    v = np.where((t >= 600) & (t < 1500), 0.6, 3.0)
    slope = np.where((t >= 600) & (t < 1500), 0.40, np.where((t >= 1700) & (t < 2000), -0.30, 0.0))
    alt = 300.0 + np.cumsum(slope * v)
    raw = fx.activity_fit(t, np.full(len(t), 140.0), start=fx.T0, speed=v, altitude=alt)
    (row,) = A.add_files(tmp_path, "me", [("9500_ACTIVITY.fit", raw)])["added"]
    s = A.load_session(tmp_path, "me", row["id"])
    vz = s.channels["v"] * s.channels["g"] / 100
    hike, down = (s.t > 700) & (s.t < 1400), (s.t > 1750) & (s.t < 1950)
    assert np.median(vz[hike]) == pytest.approx(0.24, abs=0.01) and np.median(vz[down]) == pytest.approx(-0.9, abs=0.01)
    assert A.detect(s) == []


WRIST = (600, 660, 25.0)  # s, s, bpm: the watch drops the strap for the wrist sensor, which reads 25 bpm high


def test_a_heart_rate_far_from_the_straps_reading_is_left_out(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    day = fx.T0 + timedelta(days=40)
    near = (*WRIST[:2], A.SENSOR_GAP_BPM - 1)
    files = [
        ("8000_ACTIVITY.fit", fx.synth_run(1, day, off_strap=WRIST)),
        ("8001_ACTIVITY.fit", fx.synth_run(2, day + timedelta(days=1), off_strap=near)),  # the sensors nearly agree
        ("8002_ACTIVITY.fit", fx.synth_run(3, day + timedelta(days=2), strap_frac=1.0)),  # the strap throughout
        ("8003_ACTIVITY.fit", fx.synth_run(4, day + timedelta(days=3), strap_frac=0.5)),  # no strap reading later on
        ("8004_ACTIVITY.fit", fx.synth_run(5, day + timedelta(days=4), strap_frac=0.0)),  # the wrist alone
    ]
    ids = [r["id"] for r in A.add_files(tmp_path, "me", files)["added"]]
    (r,) = A.detect(A.load_session(tmp_path, "me", ids[0]))
    # records every 2 s from 600 to 658, and the margin either side
    assert (r["from"], r["to"], r["reason"], r["auto"]) == (
        595.0,
        663.0,
        "heart rate +25 bpm from the chest strap's",
        True,
    )
    for aid in ids[1:]:
        assert A.detect(A.load_session(tmp_path, "me", aid)) == []
    assert A.auto_stretches(tmp_path, "me", ids[0]) == [r]

    fid = fit_kind.run(bd.Ctx(tmp_path, {**bd.PARAMS, "ids": ids[:3]}))["fit_id"]
    assert F.read_meta(tmp_path, "me", fid)["bad"] == {ids[0]: [[595.0, 663.0]]}
    s = F.load_for(tmp_path, "me", ids[0], F.read_meta(tmp_path, "me", fid)["params"])
    assert not np.any((s.t >= 595) & (s.t <= 663)) and np.nanmax(s.hr) < np.nanmax(
        A.load_session(tmp_path, "me", ids[0]).hr
    )
    with TestClient(create_app(tmp_path)) as client:
        (b,) = client.get(f"/api/p/me/fits/{fid}/sessions/{ids[0]}").json()["bad"]
        assert b["auto"] and b["reason"] == "heart rate +25 bpm from the chest strap's"
