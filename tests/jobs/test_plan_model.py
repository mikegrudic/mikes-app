"""The Pacing Plan's model: a run fit, the current one unless the settings pin one, that gives the plan's TAP, its
heart-rate strip and, unless a curve is chosen, its grade adjustment; a joint fit's road and trail curves stretch
by stretch where the route has road flags. Synthetic runs as test_joint_surfaces'; the route's map labels come
from the made-up map of tests/core/test_surface.py, in a cache of this module's own."""

import importlib.util
import shutil
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core import pacing
from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import Track, read_gpx, write_gpx
from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import surface_labels as label_job
from mikes_app.server.app import create_app
from mikes_app.server.routes_plan import Ctx, PlanSettingsIn
from mikes_app.store import curves as curve_store
from mikes_app.store import fits as F
from mikes_app.store import routes as R
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import create_profile

vcore = pytest.importorskip("vertmaxxer.core")
TESTS = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


jj = _load("joint_jobs", TESTS / "jobs" / "test_joint_surfaces.py")
sl = _load("surface_label_tests", TESTS / "jobs" / "test_surface_labels.py")
GAP = {"field": "gap", "text": "10:00"}
TAP = {"field": "tap", "text": "10:00"}


def hilly_gpx(name="Hilly"):
    """800 m along the made-up map's road, then 1400 m up its trail, rolling."""
    lat, lon, d = sl.track((-800, 0), (0, 0), (0, 1400), step=20.0, wobble=0.0)
    ele = 300.0 + 25.0 * np.sin(d / 150.0)
    return write_gpx(Track(lat=lat, lon=lon, ele=ele, time=np.full(len(lat), np.nan), name=name))


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    """A joint fit (current) and a one-curve fit of synthetic road and trail runs, both with draws; an imported
    route labelled from the made-up map, the same route unlabelled, and found routes."""
    root = tmp_path_factory.mktemp("model")
    create_profile(root, "Me", pid="me")
    jj.seed_joint(root)
    win = {"kind": "single", "until": jj.UNTIL}
    one = fit_kind.run(jj.Ctx(root, {**jj.FAST, "surface": "both", "window": win}))["fit_id"]
    joint = fit_kind.run(jj.Ctx(root, {**jj.FAST, "n_boot": 32, **jj.SEPARATE, "window": win}))["fit_id"]
    F.set_current(root, "me", "run", joint)
    labelled = R.add_route(root, "me", hilly_gpx("Labelled"))["id"]
    cache = tmp_path_factory.mktemp("map")
    sl.seed_cache(cache)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(vcore, "CACHE_DIR", cache)
        mp.setenv("VERTMAXXER_CACHE", str(cache))
        assert label_job.run(sl.Ctx(root))["routes"] == 1
    plain = R.add_route(root, "me", hilly_gpx("Plain"))["id"]
    track, _ = read_gpx(hilly_gpx())
    road = np.arange(len(track.lat)) < 40
    found = {}
    for k, n in (("found", len(track.lat)), ("resampled", len(track.lat) - 1)):  # flags that fit the GPX, or not
        meta = {"search": {"curves": {"road": "strava", "trail": "minetti"}}}
        found[k] = R.add_route(root, "me", hilly_gpx(k), source="finder", metadata=meta)["id"]
        R.save_searched(root, "me", found[k], track.lat[:n], track.lon[:n], track.ele[:n], road[:n])
    ids = {"root": root, "joint": joint, "one": one, "labelled": labelled, "plain": plain, **found}
    return type("Env", (), ids)


@pytest.fixture(scope="module")
def client(env):
    with TestClient(create_app(env.root)) as c:
        yield c


@pytest.fixture
def current(env):
    """Sets the current run fit for a test, and puts the joint one back after it."""
    yield lambda fid: F.set_current(env.root, "me", "run", fid)
    F.set_current(env.root, "me", "run", env.joint)


def plan_of(client, rid, status=200, **body):
    r = client.post(f"/api/p/me/routes/{rid}/plan", json=body)
    assert r.status_code == status, r.text
    return r.json()


def metric(p, key):
    return next(m for m in p["metrics"] if m["key"] == key)


def name_of(env, fid):
    return F.read_meta(env.root, "me", fid)["name"]


def hr_of(client, rid, **body):
    s = client.post(f"/api/p/me/routes/{rid}/plan/hr", json=body).json()
    assert s["ok"], s
    return s


def test_unmapped_stretches_take_the_surface_of_most_of_the_route(env, monkeypatch):
    from mikes_app.core import surface as S
    from mikes_app.server import routes_plan

    n = len(read_gpx(R.gpx_path(env.root, "me", env.labelled))[0].lat)
    for most, road in ((S.TRAIL, False), (S.ROAD, True)):
        lab = np.full(n, most)
        lab[: n // 4] = S.ROAD if most == S.TRAIL else S.TRAIL
        lab[-5:] = S.UNCOVERED
        lab[n // 2] = S.OFF
        monkeypatch.setattr(routes_plan.labels_store, "route_labels", lambda *a, lab=lab, **k: lab)
        for curve in (None, "strava", "minetti"):  # the model's pair, then a road and a trail-agnostic curve
            c = Ctx(env.root, "me", env.labelled, PlanSettingsIn(target=GAP, curve=curve))
            assert (c.road[-5:] == road).all() and c.road[n // 2] == road


def test_a_fit_without_road_runs_says_so_for_a_road_plan(env, client):
    """The heart-rate strip of a plan on road needs the fit's road runs' trend: a trail-only joint fit says so."""
    from mikes_app.store import activities as A

    trail = [r["id"] for r in A.list_activities(env.root, "me", sport="run") if r.get("surface") == "trail"]
    win = {"kind": "single", "until": jj.UNTIL}
    fid = fit_kind.run(jj.Ctx(env.root, {**jj.FAST, **jj.SEPARATE, "window": win, "ids": trail}))["fit_id"]
    s = client.post(f"/api/p/me/routes/{env.plain}/plan/hr", json={"target": GAP, "fit": fid}).json()
    assert not s["ok"]
    assert f"three road runs in the fit, which has none among its {len(trail)} sessions" in s["message"]
    F.delete_fit(env.root, "me", fid)


def test_the_default_follows_the_current_fit(env, client, current):
    p = plan_of(client, env.labelled, target=GAP)
    assert p["model"] == {"id": env.joint, "name": name_of(env, env.joint), "pinned": False, "joint": True}
    assert p["settings"]["fit"] is None and p["settings"]["curve"] is None
    assert (
        p["notes"]["model"]
        == f"GAP, TAP and heart rate: {name_of(env, env.joint)}, its road and trail curves by stretch."
    )
    assert p["targets"]["tap"]["available"]
    current(env.one)
    q = plan_of(client, env.labelled, target=GAP)
    assert q["model"]["id"] == env.one and not q["model"]["pinned"] and not q["model"]["joint"]
    assert q["notes"]["model"] == f"GAP, TAP and heart rate: {name_of(env, env.one)}."
    assert metric(q, "flat")["value"] != metric(p, "flat")["value"]
    assert not q["targets"]["tap"]["available"] and "one grade curve" in q["targets"]["tap"]["why"]
    assert any(n.startswith(f"Fit: {name_of(env, env.one)}") for n in hr_of(client, env.labelled)["notes"])


def test_a_pinned_fit_gives_the_gap_tap_and_heart_rate(env, client, current):
    current(env.one)
    one = plan_of(client, env.labelled, target=GAP)
    pinned = plan_of(client, env.labelled, target=GAP, fit=env.joint)
    assert pinned["model"]["id"] == env.joint and pinned["model"]["pinned"] and pinned["settings"]["fit"] == env.joint
    assert pinned["targets"]["tap"]["available"] and not one["targets"]["tap"]["available"]
    assert metric(pinned, "flat")["value"] != metric(one, "flat")["value"]
    current(env.joint)
    assert plan_of(client, env.labelled, target=GAP)["metrics"] == pinned["metrics"]  # as the joint fit's own
    current(env.one)
    hr = hr_of(client, env.labelled, fit=env.joint)
    assert f"Fit: {name_of(env, env.joint)}" in hr["notes"][1] and hr["notes"][1].endswith("chosen for this plan.")
    assert any("as OpenStreetMap shows it" in n for n in hr["notes"])
    assert hr["median"] != hr_of(client, env.labelled)["median"]


def test_a_chosen_curve_changes_the_gap_only(env, client):
    model = plan_of(client, env.labelled, target=TAP)
    strava = plan_of(client, env.labelled, target=TAP, curve="strava")
    assert strava["settings"]["curve"] == "strava" and strava["model"]["id"] == env.joint
    assert strava["notes"]["model"] == f"GAP: Strava; TAP and heart rate: {name_of(env, env.joint)}."
    assert metric(strava, "flat")["value"] != metric(model, "flat")["value"]
    assert metric(strava, "trail_gap")["delta"] == metric(model, "trail_gap")["delta"]  # the model's trail offset
    assert metric(strava, "trail_gap")["str"] == metric(model, "trail_gap")["str"]
    hr = hr_of(client, env.labelled, curve="strava", target=GAP)
    assert hr["notes"][1].startswith(f"Fit: {name_of(env, env.joint)}")


def published(client, env, fid, curve):
    r = client.post(f"/api/p/me/fits/{fid}/publish", json={"name": f"{curve} of {fid}", "curve": curve})
    assert r.status_code == 200, r.text
    return curve_store.load_curve(env.root, "me", r.json()["curve"]["id"]), r.json()["curve"]["id"]


def test_the_models_curves_are_its_published_ones(env, client, current):
    road, road_id = published(client, env, env.joint, "road")
    trail, _ = published(client, env, env.joint, "trail")
    # no road flags: the road curve throughout
    p = plan_of(client, env.plain, target=GAP)
    assert p["notes"]["model"].endswith(", its road curve.") and p["surface"] is None
    q = plan_of(client, env.plain, target=GAP, curve=road_id)
    assert p["metrics"] == q["metrics"] and p["strips"] == q["strips"] and p["levels"] == q["levels"]
    # map labels: the pair, by the labels
    c = Ctx(env.root, "me", env.labelled, PlanSettingsIn(target=GAP))
    assert c.paired and c.road is not None and 0 < c.road.mean() < 1
    track, wps = read_gpx(R.gpx_path(env.root, "me", env.labelled))
    want = pacing.plan(track, (road, trail), c.settings, wps, tap=c.tap, road=c.road)
    for k in ("factor", "elapsed_s", "elapsed_draws", "flat_m", "time_s", "flat_ci", "outside_support"):
        assert np.array_equal(getattr(c.plan, k), getattr(want, k)), k
    # a one-curve model
    current(env.one)
    one, one_id = published(client, env, env.one, "road")
    p = plan_of(client, env.labelled, target=GAP)
    assert p["metrics"] == plan_of(client, env.labelled, target=GAP, curve=one_id)["metrics"]


def test_a_joint_model_pairs_a_found_route_planned_ordinarily(env, client):
    c = Ctx(env.root, "me", env.found, PlanSettingsIn(target=TAP))
    assert c.paired and c.road_from == "search" and len(c.curves) == 2
    assert np.array_equal(c.road, R.load_searched(env.root, "me", env.found)["road"])
    p = plan_of(client, env.found, target=TAP)
    assert p["notes"]["model"].endswith("its road and trail curves by stretch.")
    assert "the trail the search found" in metric(p, "trail_gap")["tip"]
    assert any("as the search found it" in n for n in hr_of(client, env.found, target=TAP)["notes"])
    # flags that do not fit the GPX's points: none, so one curve
    r = Ctx(env.root, "me", env.resampled, PlanSettingsIn(target=TAP))
    assert not r.paired and r.road is None and len(r.curves) == 1
    # as searched: the search's curves for GAP; TAP and heart rate from the model
    s = plan_of(client, env.found, as_searched=True, target=TAP, fit=env.joint)
    assert s["as_searched"]["road"] == "Strava" and s["as_searched"]["trail"] == "Minetti 2002"
    assert s["notes"]["model"] == f"GAP: the search's grade adjustments; TAP and heart rate: {name_of(env, env.joint)}."
    assert not plan_of(client, env.found, as_searched=True, fit=env.one)["targets"]["tap"]["available"]


def test_a_one_curve_model_gives_one_curve(env, client, current):
    current(env.one)
    c = Ctx(env.root, "me", env.labelled, PlanSettingsIn(target=GAP))
    assert not c.paired and len(c.curves) == 1 and c.road is not None  # the labels still mark the route
    for rid in (env.labelled, env.found):
        assert not Ctx(env.root, "me", rid, PlanSettingsIn()).paired


def test_a_deleted_pinned_fit_falls_back_to_the_defaults(env, client):
    fid, d = F.new_fit_dir(env.root, "me")
    shutil.copytree(F.fit_dir(env.root, "me", env.one), d, dirs_exist_ok=True)
    write_json(d / "meta.json", {**read_json(d / "meta.json"), "id": fid, "name": "Doomed"})
    url = f"/api/p/me/routes/{env.plain}"
    body = {"fit": fid, "target": {"field": "time", "text": "0:40:00"}}
    assert plan_of(client, env.plain, **body)["model"]["name"] == "Doomed"
    assert client.put(url + "/plan/settings", json=body).status_code == 200
    assert client.delete(f"/api/p/me/fits/{fid}").status_code == 200
    assert client.post(url + "/plan", json=body).status_code == 404
    default = metric(plan_of(client, env.plain), "time")["value"]
    t, _ = read_gpx(client.get(url + "/plan.gpx").content)
    assert t.time[-1] - t.time[0] == pytest.approx(default, abs=1e-3)
    assert client.put(url + "/plan/settings", json={}).status_code == 200
    # an id that names no fit
    assert client.post(url + "/plan", json={"fit": "../x"}).status_code in (400, 404)


def test_without_a_run_fit_the_current_road_curve(tmp_path, private_map_cache):
    create_profile(tmp_path, "Me", pid="me")
    sl.seed_cache(private_map_cache)
    rid = R.add_route(tmp_path, "me", hilly_gpx())["id"]
    assert label_job.run(sl.Ctx(tmp_path))["routes"] == 1
    g = np.arange(-30.0, 31.0)
    trail = curve_store.add_curve(tmp_path, "me", GradeCurve(grade=g, f=1.3 + 0.03 * g), "Slow", "imported", "trail")
    curve_store.set_current(tmp_path, "me", road="garmin", trail=trail["id"])
    with TestClient(create_app(tmp_path)) as client:
        p = plan_of(client, rid, target=GAP)
        assert p["model"] is None and p["notes"]["model"] is None and p["settings"]["curve"] is None
        assert p["curve"]["id"] == "garmin" and p["surface"]  # labelled, yet one curve
        assert p["metrics"] == plan_of(client, rid, target=GAP, curve="garmin")["metrics"]
        assert (
            p["targets"]["tap"]["why"]
            == "Average TAP needs a run fit with road and trail grade curves: there is no run fit yet."
        )
        assert client.post(f"/api/p/me/routes/{rid}/plan/hr", json={}).json()["ok"] is False


def test_road_and_trail_can_be_set_for_the_whole_route(env, client):
    # labelled: the map's shares; unlabelled: said to be unknown, and counted by the grade adjustment
    p = plan_of(client, env.labelled, target=TAP)
    note = p["notes"]["surface"]
    assert not note["unknown"] and note["text"].startswith("Trail ") and note["text"].endswith("by OpenStreetMap.")
    q = plan_of(client, env.plain, target=TAP)
    assert q["notes"]["surface"]["unknown"] and q["notes"]["surface"]["text"].startswith("Not known: ")
    assert "counts all of it as road" in q["notes"]["surface"]["text"] and "TAP is GAP" in q["notes"]["surface"]["text"]
    gap = plan_of(client, env.plain, target={**TAP, "field": "gap"})
    assert metric(q, "time")["value"] == pytest.approx(metric(gap, "time")["value"])
    # all trail: the trail curve throughout, TAP runs it all slower than the same GAP
    c = Ctx(env.root, "me", env.plain, PlanSettingsIn(target=TAP, surface="trail"))
    assert c.paired and c.road_from == "setting" and not c.road.any()
    t = plan_of(client, env.plain, target=TAP, surface="trail")
    assert t["settings"]["surface"] == "trail" and not t["notes"]["surface"]["unknown"]
    assert t["notes"]["model"].endswith("its trail curve.") and t["surface"][0][2:] == ["trail", False]
    assert "as Road and trail is set" in metric(t, "trail_gap")["tip"]
    tg = plan_of(client, env.plain, target=GAP, surface="trail")
    assert metric(t, "time")["value"] > metric(tg, "time")["value"]
    # all road on a labelled route: the map is not used, and TAP is GAP
    r = plan_of(client, env.labelled, target=TAP, surface="road")
    rg = plan_of(client, env.labelled, target=GAP, surface="road")
    assert metric(r, "time")["value"] == pytest.approx(metric(rg, "time")["value"])
    assert metric(r, "time")["value"] != pytest.approx(metric(p, "time")["value"])
    # a found route, planned as searched too
    s = Ctx(env.root, "me", env.found, PlanSettingsIn(as_searched=True, surface="trail"))
    assert s.road_from == "setting" and not np.any(s.searched.road)
    assert plan_of(client, env.found, target=TAP)["notes"]["surface"]["text"].endswith("as the search found it.")
    hr = hr_of(client, env.labelled, target=TAP, surface="trail")
    assert any("as Road and trail is set" in n for n in hr["notes"])
