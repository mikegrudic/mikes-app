"""Best efforts in TAP under a joint road + trail fit: the efforts endpoint and the records Predict checks a workout
against, with GAP when the fit has no Tap."""

import dataclasses
import importlib.util
import math
import re
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core import efforts as E
from mikes_app.core.pacing import STOPPED_M_PER_S
from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.server.routes_plan import tap_source
from mikes_app.store import efforts as SE
from mikes_app.store import fits as F
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
MI = 1609.344


def _module(name, path):
    spec = importlib.util.spec_from_file_location(name, TESTS / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


jj = _module("joint_jobs", "jobs/test_joint_surfaces.py")
model_ui = _module("model_ui", "ui/test_model_ui.py")
efforts_api = _module("efforts_api", "server/test_efforts_api.py")

NO_TAP = ("TAP needs a run fit with road and trail grade curves: the run fit has one grade curve; Road + trail with "
          "Separate grade curves gives TAP.")  # fmt: skip


@pytest.fixture(scope="module")
def joint(tmp_path_factory):
    """Road and trail runs and the current run fit, joint with separate curves and 32 bootstrap draws."""
    root = tmp_path_factory.mktemp("tap")
    create_profile(root, "Me", pid="me")
    road, trail = jj.seed_joint(root)
    ctx = jj.Ctx(root, {**jj.FAST, "n_boot": 32, **jj.SEPARATE, "window": {"kind": "single", "until": jj.UNTIL}})
    fid = jj.fit_kind.run(ctx)["fit_id"]
    with TestClient(create_app(root)) as c:
        c.root, c.fid, c.road, c.trail = root, fid, road, trail
        yield c


@pytest.fixture(scope="module")
def road_only(tmp_path_factory):
    root = tmp_path_factory.mktemp("road")
    create_profile(root, "Me", pid="me")
    _, fid = model_ui.seed(root)
    with TestClient(create_app(root)) as c:
        c.root, c.fid = root, fid
        yield c


def efforts(client, **q):
    r = client.get(f"/api/p/me/fits/{client.fid}/efforts", params={"capability": "false", **q})
    assert r.status_code == 200, r.text
    return r.json()


def tap_of(client):
    tap, _ = tap_source(client.root, "me", client.fid)
    assert tap is not None
    return tap


def test_a_trail_run_in_tap_is_its_gap_raised_on_moving_samples(joint):
    tap = tap_of(joint)
    assert tap.slow == 0  # so delta is the offset over k at every pace
    delta = tap.offset / tap.k
    aid = joint.trail[2]
    src = SE.Source(joint.root, "me", joint.fid, tap)
    s = src.session(aid)
    gap = SE.Source(joint.root, "me", joint.fid).effort(s)
    trail = s.channels["trail"] > 0.5
    assert trail.all()
    u = src.effort(s)
    moving = gap >= STOPPED_M_PER_S
    assert np.allclose(u[moving], gap[moving] + delta, rtol=0, atol=1e-9) and (u[~moving] == 0).all()
    # and its curve, through the store, from those samples
    day = SE.local_date(next(r for r in SE.candidates(joint.root, "me", "run") if r["id"] == aid))
    _, (line,), _ = SE.best_efforts(joint.root, "me", joint.fid, [(day, day)], "trail", tap=tap)
    want, _, _ = SE.session_curve(s, u)
    assert np.array_equal(line.env.best, want, equal_nan=True)


def test_efforts_endpoint_in_tap(joint):
    gap, tap = efforts(joint), efforts(joint, mode="tap")
    assert gap["mode"] == "gap" and tap["mode"] == "tap" and gap["tap_why"] is None and tap["tap_why"] is None
    assert gap["title"] == "Best grade-adjusted pace by duration, all runs"
    assert tap["title"] == "Best terrain-adjusted pace by duration, all runs"
    assert (gap["y_label"], tap["y_label"]) == ("GAP, min/mi", "TAP, min/mi")
    assert (gap["y_format"]["unit"], tap["y_format"]["unit"]) == ("/mi", "/mi TAP")
    t = tap["table"]
    assert t["title"].startswith("Terrain-adjusted distance covered") and "terrain-adjusted pace" in t["note"]
    assert [c["title"] for c in t["columns"]][2] == "Record TAP (/mi)"
    assert "steady heart-rate equivalence" in tap["note"] and "counts zero" in tap["note"]
    assert "each with its own trail offset" in tap["note"]
    # TAP is never slower than GAP, and the trail runs make it faster
    y_gap, y_tap = (np.array(o["lines"][0]["y"], float) for o in (gap, tap))
    ok = np.isfinite(y_gap)
    assert np.all(y_tap[ok] <= y_gap[ok] + 1e-12) and np.any(y_tap[ok] < y_gap[ok] - 0.1)
    # road runs alone: the same in both
    road = {m: efforts(joint, surface="road", mode=m) for m in ("gap", "tap")}
    assert road["gap"]["lines"][0]["y"] == road["tap"]["lines"][0]["y"]
    assert road["gap"]["lines"][0]["lo68"] == road["tap"]["lines"][0]["lo68"]
    # the CSV says which
    r = joint.get(f"/api/p/me/fits/{joint.fid}/efforts.csv", params={"mode": "tap"})
    assert "best%20efforts%20all%20runs%20TAP.csv" in r.headers["content-disposition"]
    assert r.text.splitlines()[0].startswith("Distance,Distance (m),Record,Record TAP (/mi),")
    assert joint.get(f"/api/p/me/fits/{joint.fid}/efforts", params={"mode": "pace"}).status_code == 400


def test_intervals_pair_each_draw_with_the_taps(joint, monkeypatch):
    """The draws' trail offsets widen the bands; without their spread the bands are those of the grade curves."""
    tap = tap_of(joint)
    still = dataclasses.replace(tap, draws=np.c_[np.full(tap.n_draws, tap.offset), tap.draws[:, 1:]])

    def width(t):
        _, (line,), _ = SE.best_efforts(joint.root, "me", joint.fid, [(None, None)], "trail", tap=t)
        j = (E.DURATIONS >= 60) & np.isfinite(line.mono.best)
        lo, hi = np.percentile(line.mono_draws[:, j], [16, 84], axis=0)
        return hi - lo

    assert np.all(width(tap) > width(still) + 0.01)


def test_tap_curves_are_cached_apart_and_follow_the_offset(joint, monkeypatch):
    d = F.fit_dir(joint.root, "me", joint.fid)
    efforts(joint)
    gap_cache = (d / "efforts.npz").read_bytes()
    tap = tap_of(joint)
    SE.best_efforts(joint.root, "me", joint.fid, [(None, None)], tap=tap, draws=False)
    assert (d / "efforts_tap.npz").exists() and (d / "efforts.npz").read_bytes() == gap_cache
    loaded = []
    real = SE.Source.session
    monkeypatch.setattr(SE.Source, "session", lambda self, aid: loaded.append(aid) or real(self, aid))
    SE.best_efforts(joint.root, "me", joint.fid, [(None, None)], tap=tap, draws=False)
    assert loaded == []
    moved = dataclasses.replace(tap, offset=tap.offset + 1.0)  # another delta: every run is read again
    _, (line,), _ = SE.best_efforts(joint.root, "me", joint.fid, [(None, None)], tap=moved, draws=False)
    assert sorted(loaded) == sorted(joint.road + joint.trail)
    loaded.clear()
    _, (back,), _ = SE.best_efforts(joint.root, "me", joint.fid, [(None, None)], tap=tap, draws=False)
    assert len(loaded) == 12 and np.nanmax(line.env.best - back.env.best) > 0  # one entry per run: replaced


def test_unavailable_without_a_tap(road_only):
    gap, tap = efforts(road_only), efforts(road_only, mode="tap")
    assert tap["mode"] == "gap" and tap["tap_why"] == NO_TAP and gap["tap_why"] == NO_TAP
    assert tap == gap
    _, ride_fid = efforts_api.seed_rides(road_only.root)
    r = road_only.get(f"/api/p/me/fits/{ride_fid}/efforts", params={"mode": "tap"}).json()
    assert r["mode"] is None and r["tap_why"] is None


# --- the records Predict checks against -------------------------------------------------------------------


def parse(client, text, **body):
    r = client.post("/api/p/me/workouts/parse", json={"sport": "run", "text": text, **body})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"], out["errors"]
    return out


def personal(r):
    return [w for w in r["warnings"] if w["kind"] == "personal"]


def mmss(s):
    return f"{s // 60}:{s % 60:02d}"


def best(client, tap=None):
    return SE.all_time_best(client.root, "me", client.fid, tap)[0]


def test_records_in_tap_flag_against_the_tap_curve(joint):
    tap = tap_of(joint)
    gap_s, tap_s = MI / best(joint).at(1200)[0], MI / best(joint, tap).at(1200)[0]  # s per mile for 20 min
    assert tap_s < gap_s - 20
    # between the two: faster than the GAP record only
    text = f"20min @ {mmss(math.floor((gap_s + tap_s) / 2))}/mi\n"
    r = parse(joint, text)
    assert r["records_in"] == "gap" and r["records_tap_why"] is None and r["records_note"].endswith(", in GAP.")
    assert personal(r) and all(" GAP (" in w["text"] for w in personal(r))
    r = parse(joint, text, records_in="tap")
    assert r["records_in"] == "tap" and personal(r) == [] and r["records_note"].endswith(", in TAP.")
    # faster than the TAP record: flagged against it, naming it
    (w,) = personal(parse(joint, f"20min @ {mmss(math.floor(tap_s) - 15)}/mi\n", records_in="tap"))
    m = re.fullmatch(r"(\d+:\d\d) from \S+ to \S+ \(line 1\) at \d+:\d\d /mi GAP: faster than your best \1 TAP "
                     r"\((\d+:\d\d /mi), (\d{4}-\d\d-\d\d)\)", w["text"])  # fmt: skip
    assert m, w["text"]
    v, on = best(joint, tap).at(round((w["window"][1] - w["window"][0]) * 60))
    assert m[2] == fmt.pace(1 / v, "imperial") and m[3] == on.isoformat()
    assert re.search(r"faster than your best \d+:\d\d TAP, \d+:\d\d /mi$", w["name"])
    # and in the prediction
    body = {"source": {"kind": "workout", "sport": "run", "text": f"20min @ {mmss(math.floor(tap_s) - 15)}/mi\n"},
            "records_in": "tap"}  # fmt: skip
    rows = joint.post("/api/p/me/predict", json=body).json()["steps"]
    assert [x["text"] for x in rows[0]["records"] if x["kind"] == "personal"] == [w["text"]]


def test_records_in_tap_without_a_tap_are_in_gap(road_only):
    r = parse(road_only, "5min @ 4:00/mi\n10min easy\n", records_in="tap")
    assert r["records_in"] == "gap" and r["records_tap_why"] == NO_TAP
    assert personal(r) and all(" GAP (" in w["text"] for w in personal(r))
    ride = road_only.post("/api/p/me/workouts/parse", json={"sport": "ride", "text": "8min @ 200W\n",
                                                            "records_in": "tap"}).json()  # fmt: skip
    assert ride["records_in"] is None and ride["records_tap_why"] is None
