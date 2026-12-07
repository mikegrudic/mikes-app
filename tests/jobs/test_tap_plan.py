"""Average TAP in the Pacing Plan under a joint road + trail fit: where it is offered, an all-trail plan, and the
heart-rate strip of a searched route that is half road and half trail. Synthetic runs as test_joint_surfaces'."""

import importlib.util
import re
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core import offset as O
from mikes_app.core.gpx import Track, write_gpx
from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.server.routes_plan import tap_source
from mikes_app.store import fits as F
from mikes_app.store import routes as route_store
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("joint_jobs", TESTS / "jobs" / "test_joint_surfaces.py")
jj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jj)
ESC = TESTS / "data" / "Escarpment_Race.gpx"
MI = 1609.344
TAP = {"field": "tap", "text": "10:00"}
U = MI / 600  # m/s


@pytest.fixture(scope="module")
def joint(tmp_path_factory):
    """A joint fit of synthetic road and trail runs (32 bootstrap draws), current; and a one-curve fit."""
    root = tmp_path_factory.mktemp("tap")
    create_profile(root, "Me", pid="me")
    jj.seed_joint(root)
    win = {"kind": "single", "until": jj.UNTIL}
    one = fit_kind.run(jj.Ctx(root, {**jj.FAST, "n_boot": 0, "surface": "both", "window": win}))["fit_id"]
    fid = fit_kind.run(jj.Ctx(root, {**jj.FAST, "n_boot": 32, **jj.SEPARATE, "window": win}))["fit_id"]
    F.set_current(root, "me", "run", fid)
    return root, fid, one


@pytest.fixture(scope="module")
def client(joint):
    with TestClient(create_app(joint[0])) as c:
        yield c


def by_key(rows):
    return {m["key"]: m for m in rows}


def secs(mmss: str) -> int:
    m, s = mmss.split(":")
    return 60 * int(m) + int(s)


def plan_of(client, rid, status=200, **body):
    r = client.post(f"/api/p/me/routes/{rid}/plan", json=body)
    assert r.status_code == status, r.text
    return r.json()


def test_tap_needs_a_joint_fit(joint, client):
    root, fid, one = joint
    rid = route_store.add_route(root, "me", ESC.read_bytes())["id"]
    try:
        F.set_current(root, "me", "run", one)
        t = plan_of(client, rid)["targets"]["tap"]
        assert not t["available"] and t["text"] == "" and "one grade curve" in t["why"]
        r = client.post(f"/api/p/me/routes/{rid}/plan", json={"target": TAP})
        assert r.status_code == 400 and "Average TAP is not available" in r.text
    finally:
        F.set_current(root, "me", "run", fid)
    j = plan_of(client, rid)
    assert j["targets"]["tap"]["available"] and j["targets"]["tap"]["why"] is None
    assert {"tap", "trail_gap"} <= set(by_key(j["metrics"])) and "delta" not in by_key(j["metrics"])


def test_all_trail_plan(joint, client):
    """On a trail grade adjustment the whole route is trail: the plan is the GAP plan at TAP - delta, delta the
    trail offset over k (the slow stage is off in these fits)."""
    root, fid, _ = joint
    trail = client.post(f"/api/p/me/fits/{fid}/publish", json={"name": "trail", "surface": "trail", "curve": "trail"})
    cid = trail.json()["curve"]["id"]
    rid = route_store.add_route(root, "me", ESC.read_bytes())["id"]
    j = plan_of(client, rid, curve=cid, target=TAP)
    fit = F.load_fit(root, "me", fid)
    delta = O.of_fit(fit, F.read_meta(root, "me", fid)["surfaces"]).value / fit.theta[0]
    m = by_key(j["metrics"])
    tg = m["trail_gap"]  # trail GAP at the average TAP: slower than it by delta, in the plan's units
    assert m["tap"]["str"] == "10:00 /mi" and tg["delta"] == pytest.approx(delta, rel=1e-9)
    assert tg["label"] == "Trail GAP at TAP" and tg["value"] == pytest.approx(1 / (U - delta), rel=1e-9)
    mid, lo, hi = re.fullmatch(r"(\d+:\d\d) /mi \((\d+:\d\d)–(\d+:\d\d)\)", tg["str"]).groups()  # with its interval
    assert mid == fmt.pace(1 / (U - delta), "imperial").split()[0] and secs(lo) < secs(mid) < secs(hi)
    # the interval is delta's, as trail GAP at the same TAP
    tap, _ = tap_source(root, "me", fid)
    d_lo, d_hi = np.quantile([tap.delta(U, k) for k in range(tap.n_draws)], [0.16, 0.84])
    assert [lo, hi] == [fmt.pace(1 / (U - d), "imperial").split()[0] for d in (d_lo, d_hi)]
    slower = fmt.pace(1 / (U - delta) - 1 / U, "imperial")
    assert f"{slower} slower than the TAP (δ = {delta:.2f} m/s, {d_lo:.2f}–{d_hi:.2f})" in tg["tip"]
    km = by_key(plan_of(client, rid, curve=cid, target=TAP, units="metric")["metrics"])["trail_gap"]  # 10:00 /km
    assert km["value"] == pytest.approx(1 / (1000 / 600 - delta), rel=1e-9)
    assert km["str"].startswith(fmt.pace(km["value"], "metric") + " (") and "/km slower than the TAP" in km["tip"]
    assert m["time"]["value"] == pytest.approx(m["flat"]["value"] / (U - delta), rel=1e-9)  # GAP at TAP - delta
    assert j["targets"]["driver"] == "tap" and j["targets"]["time"]["interval"]  # delta's spread reaches the time
    assert j["interval_label"] == "grade-adjustment and trail-offset uncertainty"
    cols = [c["key"] for c in j["splits"]["columns"]]
    assert "tap" in cols and {r["tap"] for r in j["splits"]["rows"]} == {"10:00"}
    # a road grade adjustment: no trail, TAP is GAP
    road = plan_of(client, rid, target=TAP)
    assert by_key(road["metrics"])["gap"]["str"] == "10:00 /mi" and "tap" not in [
        c["key"] for c in road["splits"]["columns"]
    ]


def straight(L=16_000.0, n=801):
    d = np.linspace(0, L, n)
    return Track(lat=42.0 + d / 111_195.0, lon=np.full(n, -74.0), ele=np.full(n, 300.0), time=np.full(n, np.nan),
                 name="Flat")  # fmt: skip


@pytest.mark.parametrize("target, flat", [(TAP, True), ({"field": "gap", "text": "10:00"}, False)])
def test_heart_rate_strip_of_a_mixed_route(joint, client, target, flat):
    """Flat, road for the first half and trail for the second, planned as searched: under a TAP target the strip
    settles at the same heart rate on both; at an even GAP trail sits about the offset higher."""
    root, fid, _ = joint
    t = straight()
    meta = route_store.add_route(root, "me", write_gpx(t), source="finder",
                                 metadata={"search": {"curves": {"road": "strava", "trail": "strava"}}})  # fmt: skip
    rid = meta["id"]
    road = np.arange(len(t.lat)) < len(t.lat) // 2
    route_store.save_searched(root, "me", rid, t.lat, t.lon, t.ele, road)
    body = {"as_searched": True, "target": target}
    p = plan_of(client, rid, **body)
    s = client.post(f"/api/p/me/routes/{rid}/plan/hr", json=body).json()
    assert s["ok"] and any("road elsewhere, as the search found it" in n for n in s["notes"])
    x, hr = np.array(s["x"]) * MI, np.array(s["median"])
    D = p["track"]["dist_disp"][-1] * MI
    on_road, on_trail = hr[(x > 0.3 * D) & (x < 0.48 * D)], hr[(x > 0.8 * D) & (x < 0.98 * D)]
    assert np.ptp(on_road) < 0.5 and np.ptp(on_trail) < 0.5  # settled
    fit = F.load_fit(root, "me", fid)
    off = O.of_fit(fit, F.read_meta(root, "me", fid)["surfaces"]).value
    step = on_trail.mean() - on_road.mean()
    if flat:
        assert abs(step) < 0.5
    else:
        assert step == pytest.approx(off, abs=0.5)
    assert tap_source(root, "me")[0].offset == pytest.approx(off)


@pytest.mark.parametrize(
    "target, hold, flat", [({"field": "time", "text": "1:40:00"}, "tap", True), (TAP, "gap", False)]
)
def test_the_hold_not_the_target_shapes_the_heart_rate(joint, client, target, hold, flat):
    """The mixed route of the last test: held even, the TAP levels the heart rate across road and trail whatever
    sets the time; a TAP target held at an even GAP does not."""
    root, fid, _ = joint
    t = straight()
    meta = route_store.add_route(root, "me", write_gpx(t), source="finder",
                                 metadata={"search": {"curves": {"road": "strava", "trail": "strava"}}})  # fmt: skip
    rid = meta["id"]
    route_store.save_searched(root, "me", rid, t.lat, t.lon, t.ele, np.arange(len(t.lat)) < len(t.lat) // 2)
    body = {"as_searched": True, "target": target, "hold": hold}
    p = plan_of(client, rid, **body)
    assert p["settings"]["hold"] == hold and p["targets"]["hold"]["value"] == hold
    assert p["interval_label"] == "grade-adjustment and trail-offset uncertainty"  # the Tap's draws join either way
    s = client.post(f"/api/p/me/routes/{rid}/plan/hr", json=body).json()
    x, hr = np.array(s["x"]) * MI, np.array(s["median"])
    D = p["track"]["dist_disp"][-1] * MI
    step = hr[(x > 0.8 * D) & (x < 0.98 * D)].mean() - hr[(x > 0.3 * D) & (x < 0.48 * D)].mean()
    off = O.of_fit(F.load_fit(root, "me", fid), F.read_meta(root, "me", fid)["surfaces"]).value
    assert abs(step) < 0.5 if flat else step == pytest.approx(off, abs=0.5)
    if hold == "tap":  # the Average TAP is the TAP that takes the time, whatever the hold
        even_gap = plan_of(client, rid, **{**body, "hold": "gap"})
        assert by_key(even_gap["metrics"])["tap"]["value"] == by_key(p["metrics"])["tap"]["value"]
