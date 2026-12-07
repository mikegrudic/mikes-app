"""The route_search and spurify job kinds, run in-process with vertmaxxer's solver replaced by fakes."""

import json
from pathlib import Path

import numpy as np
import pytest

from mikes_app.jobs import JobError

vm = pytest.importorskip("vertmaxxer")
curve_store = pytest.importorskip("mikes_app.store.curves")

from vertmaxxer import core

from mikes_app.jobs import worker
from mikes_app.jobs.kinds import route_search, spurify
from mikes_app.server import fmt
from mikes_app.server.routes_finder import SearchOptions, SpurifyOptions
from mikes_app.store import routes as route_store
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import create_profile

START = (42.0, -74.0)


class FakeCtx:
    def __init__(self, root, params, jid="20260101-000000-000001"):
        self.data_root = root
        self.pid = "me"
        self.params = params
        self.job_dir = root / "profiles" / "me" / "jobs" / jid
        self.job_dir.mkdir(parents=True)
        self.events = []
        self.stop = False

    def emit(self, event):
        self.events.append(json.loads(json.dumps(event, default=lambda x: x.tolist())))

    def should_stop(self):
        return self.stop

    def log(self, msg):
        pass

    def of(self, kind):
        return [e for e in self.events if e["type"] == kind]


def loop_track(n=61):
    th = np.linspace(0, 2 * np.pi, n)
    lat = START[0] + 0.005 * np.sin(th)
    lon = START[1] + 0.007 * (np.cos(th) - 1)
    z = 400 + 120 * np.sin(th)
    return lat, lon, z


def synthetic_route(shape="loop", proven=False):
    """A real vertmaxxer Route: a 3 km loop climbing 240 m."""
    lat, lon, z = loop_track()
    dist = np.r_[0, np.cumsum(core._haversine(lat[:-1], lon[:-1], lat[1:], lon[1:]))]
    legs = [("Ridge Trail", 0.6 * dist[-1]), ("Ridge Trail", 10.0), ("Valley Road", 0.4 * dist[-1] - 10.0)]
    return vm.Route(lat=lat, lon=lon, z=z, z_raw=z + 1.0, dist=dist, legs=legs, shape=shape, details="one loop",
                    proven=proven, z_std=z, street=np.zeros(len(lat), bool))  # fmt: skip


def network(offset=0.0):
    """Three edges of the loop: two trails and a road."""
    lat, lon, _ = loop_track()
    cuts = [0, 20, 40, 60]
    return [
        {"u": i, "v": (i + 1) % 3, "lat": lat[a : b + 1] + offset, "lon": lon[a : b + 1], "road": i == 2}
        for i, (a, b) in enumerate(zip(cuts, cuts[1:]))
    ]


def search_params(root, units="imperial", **opts):
    """Job params as the search endpoint built them before searches had a model (no fit, hold or tap), which still
    run as they did."""
    from mikes_app.server.routes_finder import _curves, plan_target

    o = SearchOptions.model_validate({"start": [list(START)], "topology": "loop", **({"distance": 5} | opts)})
    curves = _curves(root, "me", o)
    return {
        "kwargs": o.to_kwargs(units),
        "curves": {k: c["id"] for k, c in curves.items()},
        "units": units,
        "settings": o.settings(units, curves),
        "plan_target": plan_target(o),
    }


@pytest.fixture
def root(tmp_path, monkeypatch):
    create_profile(tmp_path, "Me", pid="me")
    monkeypatch.setattr(core, "METRIC", core.METRIC)  # the kind sets it for its process; restore it here
    return tmp_path


@pytest.fixture
def fake_find(monkeypatch):
    """Replace find_route: ``n`` improving routes on one network, then the final one."""
    calls = []
    plan = {"n": 3, "raise": None, "stop_after": None, "networks": 1, "ctx": None, "turn": None}

    def find_route(start, distance_mi=None, topology="lollipop", **kw):
        calls.append({"start": start, "distance_mi": distance_mi, "topology": topology, **kw})
        on_route, stop = kw["on_route"], kw["stop"]
        if plan["raise"]:
            raise vm.VertmaxxerError(plan["raise"])
        m = np.array([1, 1, 0])
        for net in range(plan["networks"]):
            edges = network(offset=1e-4 * net)
            for k in range(plan["n"]):
                score = {} if plan["turn"] is None else {"score_m": 100.0 + 10 * k - plan["turn"]}
                on_route(edges, m, 100.0 + 10 * k, 300.0 - 10 * k, 0.1 * k, 0, **score)
                if plan["stop_after"] == k:
                    plan["ctx"].stop = True
                if stop():
                    break
        score = {} if plan["turn"] is None else {"score_m": 240.0 - plan["turn"]}
        on_route(edges, np.array([1, 1, 1]), 240.0, 260.0, 1.0, 0, final=True, **score)
        return synthetic_route(proven=False)

    monkeypatch.setattr(vm, "find_route", find_route)
    return calls, plan


def test_search_streams_network_and_routes_and_stores_the_result(root, fake_find):
    calls, plan = fake_find
    ctx = FakeCtx(root, search_params(root))
    result = route_search.run(ctx)

    nets = ctx.of("network")
    assert [n["n"] for n in nets] == [1] and nets[0]["n_edges"] == 3
    net = read_json(ctx.job_dir / nets[0]["file"])
    assert [e["kind"] for e in net["edges"]] == ["trail", "trail", "road"]
    assert len(net["edges"][0]["lat"]) == 21 and net["bbox"]["lat"][0] < net["bbox"]["lat"][1]

    routes = ctx.of("route")
    assert routes[0]["network"] == 1 and routes[0]["edges"] == [0, 1] and routes[0]["runs"] == [1, 1]
    assert routes[0]["gain_str"] == "328 ft" and routes[0]["bound_str"] == "984 ft" and routes[0]["unit"] == "ft"
    assert routes[-1]["final"] and routes[-1]["edges"] == [0, 1, 2]
    assert sum(len(r["trace"]) for r in routes) == plan["n"] + 1  # every improvement reaches the chart
    assert routes[-1]["trace"][-1][1:] == [round(240 / 0.3048, 1), round(260 / 0.3048, 1), None]  # no score
    assert any(e["type"] == "progress" and "bound" in e["message"] for e in ctx.events)

    rid = result["route_id"]
    meta = route_store.get_route(root, "me", rid)
    assert meta["source"] == "finder" and meta["name"] == result["name"] and meta["name"].startswith("Loop ")
    info = {r["label"]: r["value"] for r in meta["metadata"]["info"]}
    assert info["Shape"] == "loop (one loop)"
    assert "not proven" in info["Gain"] and "bound 853 ft" in info["Gain"]  # bound 260 m
    assert info["Distance"].endswith(" mi") and info["Flat-equivalent distance"].endswith("reversed)")
    assert info["Leg 1"].startswith("Ridge Trail, ") and info["Leg 2"].startswith("Valley Road, ")
    assert info["Grade adjustments"] == "road Strava, trail Strava" and info["Budget"] == "5.00 mi"
    assert info["Search"].startswith("finished")
    assert meta["metadata"]["bound_m"] == 260.0 and meta["metadata"]["proven"] is False
    assert not result["stopped"]

    kw = calls[0]
    assert kw["start"] == [list(START)] and kw["distance_mi"] == 5 and kw["topology"] == "loop"
    assert kw["stop"] == ctx.should_stop


def test_a_search_with_turnarounds_reports_the_score_its_bound_is_on(root, fake_find):
    """With turnaround costs the bound is on the score, gain less those costs: the trace, the readout and the info
    say so."""
    _, plan = fake_find
    plan["turn"] = 9.144  # 30 ft
    ctx = FakeCtx(root, search_params(root))
    result = route_search.run(ctx)
    routes = ctx.of("route")
    assert routes[0]["score_str"] == "298 ft" and routes[0]["trace"][0][3] == round(90.856 / 0.3048, 1)
    assert routes[-1]["score_m"] == 240.0 - 9.144
    assert any(e["type"] == "progress" and "score 757 ft" in e["message"] for e in ctx.events)
    info = {r["label"]: r["value"] for r in route_store.get_route(root, "me", result["route_id"])["metadata"]["info"]}
    assert "bound 853 ft is on its score 757 ft, the gain less the turnaround costs" in info["Gain"]


def test_gap_model_is_always_two_explicit_tables(root, fake_find):
    calls, _ = fake_find
    ctx = FakeCtx(root, search_params(root, road_curve="minetti", trail_curve="garmin"))
    route_search.run(ctx)
    road, trail = calls[0]["gap_model"]
    assert road.startswith(str(ctx.job_dir)) and trail.startswith(str(ctx.job_dir))
    for path, cid in ((road, "minetti"), (trail, "garmin")):
        want = ctx.job_dir / f"want-{cid}.dat"
        curve_store.write_table(root, "me", cid, want)
        got = np.loadtxt(path, ndmin=2)[:, :2]
        assert np.array_equal(got, np.loadtxt(want, ndmin=2)[:, :2])
        g, f = core.gap_table(path)  # vertmaxxer reads it
        assert len(g) > 2 and np.all(f > 0)

    # without a choice, the profile's current curves
    curve_store.set_current(root, "me", road="garmin")
    ctx2 = FakeCtx(root, search_params(root), jid="20260101-000000-000002")
    route_search.run(ctx2)
    road2, trail2 = calls[1]["gap_model"]
    assert np.array_equal(np.loadtxt(road2, ndmin=2)[:, :2], np.loadtxt(trail, ndmin=2)[:, :2])  # garmin
    curve_store.write_table(root, "me", "strava", ctx2.job_dir / "want-strava.dat")
    assert np.array_equal(
        np.loadtxt(trail2, ndmin=2)[:, :2], np.loadtxt(ctx2.job_dir / "want-strava.dat", ndmin=2)[:, :2]
    )
    assert {r["label"]: r["value"] for r in ctx2.params["settings"]}["Grade adjustments"] == "road Garmin, trail Strava"


def test_many_quick_improvements_are_batched_but_none_lost(root, fake_find):
    _, plan = fake_find
    plan["n"] = 40
    ctx = FakeCtx(root, search_params(root))
    route_search.run(ctx)
    routes = ctx.of("route")
    assert len(routes) < 41
    assert sum(len(r["trace"]) for r in routes) == 41
    assert [r["final"] for r in routes].count(True) == 1 and routes[-1]["final"]


def test_a_new_network_gets_a_new_file(root, fake_find):
    _, plan = fake_find
    plan["networks"] = 2
    ctx = FakeCtx(root, search_params(root))
    route_search.run(ctx)
    assert [n["n"] for n in ctx.of("network")] == [1, 2]
    assert (ctx.job_dir / "network-2.json").is_file()
    assert ctx.of("route")[-1]["network"] == 2


def test_metric_profile_gets_metric_strings(root, fake_find):
    ctx = FakeCtx(root, search_params(root, units="metric"))
    result = route_search.run(ctx)
    assert ctx.of("route")[0]["gain_str"] == "100 m" and ctx.of("route")[0]["unit"] == "m"
    info = {r["label"]: r["value"] for r in route_store.get_route(root, "me", result["route_id"])["metadata"]["info"]}
    assert info["Distance"].endswith(" km") and info["Budget"] == "5.00 km"
    assert core.METRIC  # vertmaxxer's messages follow the profile


def test_stop_after_a_route_keeps_it(root, fake_find):
    _, plan = fake_find
    ctx = FakeCtx(root, search_params(root))
    plan["stop_after"], plan["ctx"] = 0, ctx
    result = route_search.run(ctx)
    assert result["stopped"] and result["route_id"]
    info = {r["label"]: r["value"] for r in route_store.get_route(root, "me", result["route_id"])["metadata"]["info"]}
    assert info["Search"].startswith("stopped early")


def test_stop_before_any_route_ends_cleanly(root, fake_find):
    _, plan = fake_find
    plan["raise"] = core.STOPPED
    ctx = FakeCtx(root, search_params(root))
    ctx.stop = True
    result = route_search.run(ctx)
    assert result == {"route_id": None, "message": core.STOPPED}
    assert ctx.events[-1] == {"type": "progress", "message": core.STOPPED}
    assert route_store.list_routes(root, "me") == []


def test_vertmaxxer_errors_propagate_verbatim(root, fake_find):
    _, plan = fake_find
    msg = "No feasible route found: no loop fits 5.00 mi; raise --max-road-fraction"
    plan["raise"] = msg
    with pytest.raises(JobError) as err:
        route_search.run(FakeCtx(root, search_params(root)))
    assert str(err.value) == msg


def worker_job(root, kind, params, jid="20260101-000000-000009"):
    d = root / "profiles" / "me" / "jobs" / jid
    d.mkdir(parents=True)
    write_json(d / "request.json", {"kind": kind, "params": params, "profile": "me", "created": "x"})
    write_json(d / "job.json", {"id": jid, "kind": kind, "status": "running", "n_events": 0})
    return d


def test_through_the_worker_error_and_stop_statuses(root, fake_find):
    _, plan = fake_find
    plan["raise"] = "All Overpass servers failed"
    d = worker_job(root, "route_search", search_params(root))
    assert worker.main(str(d)) == 1
    job = read_json(d / "job.json")
    assert job["status"] == "failed" and job["error"] == "All Overpass servers failed"

    plan["raise"] = core.STOPPED
    d = worker_job(root, "route_search", search_params(root), jid="20260101-000000-000010")
    (d / "STOP").touch()
    assert worker.main(str(d)) == 0
    job = read_json(d / "job.json")
    assert job["status"] == "stopped" and job["progress"]["message"] == core.STOPPED and job.get("error") is None


# ---- the found route's pacing plan ----


def rough_route(gap_model):
    """A real Route whose elevation is rough and whose surfaces are mixed, scored with the search's tables."""
    rng = np.random.default_rng(5)
    n = 800
    th = np.linspace(0, 2 * np.pi, n)
    lat = START[0] + 0.01 * np.sin(th)
    lon = START[1] + 0.013 * (np.cos(th) - 1)
    z = 450 + 120 * np.sin(2 * th) + np.cumsum(rng.normal(0, 1.2, n))
    street = (th > 1.0) & (th < 2.6)
    dist = np.r_[0, np.cumsum(core._haversine(lat[:-1], lon[:-1], lat[1:], lon[1:]))]
    tables = tuple(core.gap_table(p) for p in gap_model)
    return vm.Route(lat=lat, lon=lon, z=z, z_raw=z + rng.normal(0, 3, n), dist=dist, legs=[("Ridge Trail", dist[-1])],
                    shape="loop", details="one loop", proven=True, z_std=z, street=street, gap_tables=tables)  # fmt: skip


@pytest.fixture
def rough_find(monkeypatch):
    found = []

    def find_route(start, **kw):
        found.append(rough_route(kw["gap_model"]))
        kw["on_route"](network(), np.array([1, 1, 1]), 240.0, None, 1.0, 0, final=True)
        return found[-1]

    monkeypatch.setattr(vm, "find_route", find_route)
    return found


def saved_plan(root, rid):
    from mikes_app.server.routes_plan import SAVED, Ctx, PlanSettingsIn

    s = PlanSettingsIn(**route_store.load_plan(root, "me", rid, SAVED))
    return s, Ctx(root, "me", rid, s)


def wobbly(k):
    from mikes_app.core.curves import GradeCurve

    g = np.arange(-20.0, 21.0)
    f = 1.0 + 0.035 * g + 0.0015 * g**2
    draws = f * (1.0 + np.outer(np.random.default_rng(3).normal(0, 0.03, k), g / 20.0))
    return GradeCurve(grade=g, f=f, draws=draws)


def test_time_and_gap_search_plans_at_that_gap_with_its_curves(root, rough_find):
    trail = curve_store.add_curve(root, "me", wobbly(50), "Mine", "fitted", "trail")["id"]
    ctx = FakeCtx(root, search_params(root, distance=None, time="3:00", gap="12:30", road_curve="minetti",
                                      trail_curve=trail))  # fmt: skip
    rid = route_search.run(ctx)["route_id"]
    r = rough_find[-1]
    s, c = saved_plan(root, rid)
    assert s.as_searched and s.target.field == "gap" and s.target.text == "12:30"
    assert c.curve_ids == {"road": "minetti", "trail": trail}
    p = c.plan
    flat_mi, want_s = r.flat_mi(), r.flat_mi() * 12.5 * 60
    assert abs(p.flat_m / core.MI_TO_M / flat_mi - 1) < 1e-3 and abs(p.time_s / want_s - 1) < 1e-3
    assert abs(p.time_s / want_s - 1) < 1e-9  # in fact to rounding
    assert p.n_draws == 50  # the trail curve's draws; minetti has none
    # the Info row the search reports is the plan's time
    info = {x["label"]: x["value"] for x in route_store.get_route(root, "me", rid)["metadata"]["info"]}
    assert info["Grade-adjusted time"] == route_search.fmt.duration(p.time_s, seconds=False)

    # reversed, it agrees with flat_mi(reverse=True)
    c2 = type(c)(root, "me", rid, s.model_copy(update={"reverse": True}))
    assert abs(c2.plan.flat_m / core.MI_TO_M / r.flat_mi(True) - 1) < 1e-9


def test_time_and_pace_search_plans_at_that_pace(root, rough_find):
    ctx = FakeCtx(root, search_params(root, distance=None, time="2:00", pace="10:05"))
    rid = route_search.run(ctx)["route_id"]
    s, c = saved_plan(root, rid)
    assert s.as_searched and (s.target.field, s.target.text) == ("pace", "10:05")
    assert abs(c.plan.time_s / (rough_find[-1].distance_mi * (10 + 5 / 60) * 60) - 1) < 1e-9


def test_distance_search_seeds_no_target(root, rough_find):
    rid = route_search.run(FakeCtx(root, search_params(root)))["route_id"]
    s, c = saved_plan(root, rid)
    assert s.as_searched and s.target is None
    assert c.curve_ids == {"road": "strava", "trail": "strava"}
    stored = route_store.load_searched(root, "me", rid)
    assert np.array_equal(stored["ele_m"], rough_find[-1].z) and np.array_equal(stored["road"], rough_find[-1].street)


@pytest.fixture
def joint_fit(root):
    """A joint road + trail run fit of synthetic runs, current, and a one-curve fit; their ids."""
    import importlib.util

    from mikes_app.jobs.kinds import fit as fit_kind
    from mikes_app.store import fits

    spec = importlib.util.spec_from_file_location("joint_jobs", Path(__file__).parent / "test_joint_surfaces.py")
    jj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(jj)
    jj.seed_joint(root)
    win = {"kind": "single", "until": jj.UNTIL}
    one = fit_kind.run(jj.Ctx(root, {**jj.FAST, "n_boot": 0, "surface": "both", "window": win}))["fit_id"]
    fid = fit_kind.run(jj.Ctx(root, {**jj.FAST, **jj.SEPARATE, "window": win}))["fit_id"]
    fits.set_current(root, "me", "run", fid)
    return fid, one


def finder_params(root, **opts):
    """Job params from the search endpoint's own function."""
    from mikes_app.server.routes_finder import search_params as endpoint_params

    o = SearchOptions.model_validate({"start": [list(START)], "topology": "loop", **opts})
    return endpoint_params(root, "me", o)


def test_time_and_tap_search_plans_at_that_tap_with_the_models_curves(root, rough_find, joint_fit):
    """The search scores trail at s = u / w(u) times its GAP: its time at the TAP. The route's first plan holds the
    TAP under the search's model, pinned, so its time is the search's for the route whatever fit is current."""
    from mikes_app.core.curves import for_search
    from mikes_app.server.routes_plan import model_curves, tap_source
    from mikes_app.store import fits

    fid, one = joint_fit
    params = finder_params(root, time="3:00", tap="12:30")
    tap = tap_source(root, "me", fid)[0]
    u = fmt.M_PER_MI / 750.0
    assert params["kwargs"]["gap"] == 12.5 and params["fit"] == fid and params["hold"] == "tap"
    assert params["tap"] == {"pace": 12.5, "s": u / tap.trail_speed(u), "delta": tap.delta(u)} and tap.delta(u) > 0
    assert params["curves"] == {"road": {"fit": fid, "curve": "road"}, "trail": {"fit": fid, "curve": "trail"}}
    ctx = FakeCtx(root, params)
    rid = route_search.run(ctx)["route_id"]
    r = rough_find[-1]

    # the tables: the model's own curves, the trail one's factors times s
    own = model_curves(root, "me", fid)
    for surface, scale in (("road", 1.0), ("trail", params["tap"]["s"])):
        got = np.loadtxt(ctx.job_dir / f"{surface}_gap_table.dat", ndmin=2)[:, :2]
        want = for_search(own[surface])
        assert np.array_equal(got[:, 0], want.grade) and np.allclose(got[:, 1], want.f * scale, rtol=1e-15)

    meta = route_store.get_route(root, "me", rid)["metadata"]
    assert meta["search"]["fit"] == fid and meta["search"]["hold"] == "tap" and meta["search"]["tap"] == params["tap"]
    assert meta["search"]["curves"] == params["curves"]
    info = {x["label"]: x["value"] for x in meta["info"]}
    assert info["Budget"] == "3:00 at 12:30 /mi TAP" and info["Model"] == fits.read_meta(root, "me", fid)["name"]
    assert info["Grade adjustments"] == "the model's road and trail curves" and info["Trail at TAP"].startswith("δ ")

    s, c = saved_plan(root, rid)
    assert s.as_searched and s.hold == "tap" and s.fit == fid and (s.target.field, s.target.text) == ("tap", "12:30")
    assert c.curve_ids == {"road": None, "trail": None} and c.infos["trail"]["name"].endswith(", trail")
    want_s = r.flat_mi() * 12.5 * 60  # the time the search scored the route at
    assert abs(c.plan.time_s / want_s - 1) < 1e-9
    assert info["Time at TAP"] == route_search.fmt.duration(c.plan.time_s, seconds=False)
    # the flat-equivalent distance is the curves', without the trail scaling (which r's tables have)
    assert info["Flat-equivalent distance"].startswith(fmt.distance(c.plan.flat_m, "imperial") + " (")
    assert c.plan.flat_m < r.flat_mi() * fmt.M_PER_MI

    fits.set_current(root, "me", "run", one)  # another model made current: the plan keeps the search's
    s2, c2 = saved_plan(root, rid)
    assert s2.fit == fid and c2.plan.time_s == c.plan.time_s


def test_time_and_gap_search_with_the_models_curves(root, rough_find, joint_fit):
    fid, one = joint_fit
    rid = route_search.run(FakeCtx(root, finder_params(root, time="2:00", gap="11:00")))["route_id"]
    s, c = saved_plan(root, rid)
    assert (s.hold, s.fit, s.target.field) == ("gap", fid, "gap") and c.curve_ids == {"road": None, "trail": None}
    assert abs(c.plan.time_s / (rough_find[-1].flat_mi() * 11 * 60) - 1) < 1e-9
    # a one-curve model's curve on roads and trails alike, and a chosen curve as before
    p = finder_params(root, time="2:00", gap="11:00", fit=one, trail_curve="minetti")
    assert p["curves"] == {"road": {"fit": one, "curve": "road"}, "trail": "minetti"} and p["fit"] == one
    assert finder_params(root, distance=5, fit=one)["curves"]["trail"] == {"fit": one, "curve": "road"}
    assert finder_params(root, time="2:00", pace="10:00")["hold"] == "pace"


def test_time_and_tap_needs_a_joint_model(root, joint_fit):
    _, one = joint_fit
    with pytest.raises(ValueError, match="^Time at TAP needs a run fit with road and trail grade curves: the run fit"):
        finder_params(root, time="3:00", tap="12:30", fit=one)


# ---- spurify ----


@pytest.fixture
def base_route(root, tmp_path):
    synthetic_route().write_gpx(tmp_path / "base.gpx", "Base loop")
    return route_store.add_route(root, "me", (tmp_path / "base.gpx").read_bytes(), name="Base loop")["id"]


@pytest.fixture
def fake_spurify(monkeypatch):
    calls = []
    plan = {"raise": None}

    def spurify_(track, extra_mi=None, budget_mi=None, **kw):
        calls.append({"track": track, "extra_mi": extra_mi, "budget_mi": budget_mi, **kw})
        if plan["raise"]:
            raise vm.VertmaxxerError(plan["raise"])
        r = synthetic_route(shape="spurred", proven=True)
        trip = vm.SideTrip(leaves_at_mi=0.5, length_mi=0.4, gain_ft=300.0, summits=["Slide Mountain"])
        return vm.Spurred(route=r, base_gain_ft=700.0, base_distance_mi=1.8, side_trips=[trip])

    monkeypatch.setattr(vm, "spurify", spurify_)
    return calls, plan


def spurify_params(rid, units="imperial", **opts):
    o = SpurifyOptions.model_validate({"extra": 2, **opts})
    return {"route_id": rid, "kwargs": o.to_kwargs(units), "units": units}


def test_spurify_stores_a_new_route(root, base_route, fake_spurify):
    calls, _ = fake_spurify
    ctx = FakeCtx(root, spurify_params(base_route))
    result = spurify.run(ctx)
    assert calls[0]["track"] == str(route_store.gpx_path(root, "me", base_route))
    assert calls[0]["extra_mi"] == 2 and calls[0]["stop"] == ctx.should_stop
    meta = route_store.get_route(root, "me", result["route_id"])
    assert meta["name"] == "Base loop + summits" and meta["source"] == "finder"
    info = {r["label"]: r["value"] for r in meta["metadata"]["info"]}
    assert info["Before"] == "700 ft over 1.80 mi"
    assert info["Side trip 1"] == "at 0.50 mi: 0.40 mi out and back, 300 ft; Slide Mountain"
    assert info["After"].endswith("proven the best possible")
    assert meta["metadata"]["spurified_from"] == base_route


def test_spurify_stop_and_error(root, base_route, fake_spurify):
    _, plan = fake_spurify
    plan["raise"] = core.STOPPED
    ctx = FakeCtx(root, spurify_params(base_route))
    ctx.stop = True
    assert spurify.run(ctx) == {"route_id": None, "message": core.STOPPED}

    plan["raise"] = "The budget is shorter than the route itself (1.80 mi of trail)"
    with pytest.raises(JobError, match=r"^The budget is shorter than the route itself \(1.80 mi"):
        spurify.run(FakeCtx(root, spurify_params(base_route), jid="20260101-000000-000003"))


# ---- one real search ----


@pytest.mark.network
@pytest.mark.slow
def test_real_search_from_the_escarpment_trailhead(root):
    """A short search from the start of the Escarpment Trail race through the real runner and worker. Downloads
    OSM and elevation data unless vertmaxxer's cache has them."""
    import time

    from mikes_app.jobs.runner import Runner
    from mikes_app.server.jsonutil import dumps  # noqa: F401  (the worker's JSON)

    track = route_store.add_route(
        root, "me", (Path(__file__).parent.parent / "data" / "Escarpment_Race.gpx").read_bytes()
    )
    lat, lon = (
        route_store.get_track(root, "me", track["id"])["lat"][0],
        route_store.get_track(root, "me", track["id"])["lon"][0],
    )
    o = SearchOptions.model_validate(
        {"start": [[float(lat), float(lon)]], "distance": 6, "topology": "lollipop", "time_limit_s": 20}
    )
    from mikes_app.server.routes_finder import _curves

    curves = _curves(root, "me", o)
    params = {"kwargs": o.to_kwargs("imperial"), "curves": {k: c["id"] for k, c in curves.items()},
              "units": "imperial", "settings": o.settings("imperial", curves)}  # fmt: skip
    runner = Runner(root)
    runner.start()
    try:
        jid = runner.submit("me", "route_search", params)
        deadline = time.monotonic() + 900
        while runner.get("me", jid)["status"] in ("queued", "running"):
            assert time.monotonic() < deadline, "search did not finish"
            time.sleep(1)
        job = runner.get("me", jid)
        events, _, _ = runner.events("me", jid)
    finally:
        runner.close()
    print(job)
    assert job["status"] == "done", (job, (root / "profiles/me/jobs" / jid / "log.txt").read_text()[-3000:])
    kinds = [e["type"] for e in events]
    assert "network" in kinds and "route" in kinds
    assert [e for e in events if e["type"] == "route"][-1]["final"]
    result = read_json(root / "profiles/me/jobs" / jid / "result.json")
    meta = route_store.get_route(root, "me", result["route_id"])
    info = {r["label"]: r["value"] for r in meta["metadata"]["info"]}
    print(meta["name"], info)
    assert meta["source"] == "finder" and meta["distance_m"] <= 6 * 1609.344 * 1.02
