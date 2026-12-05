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
    """Job params exactly as the search endpoint builds them."""
    from mikes_app.server.routes_finder import _curves

    o = SearchOptions.model_validate({"start": [list(START)], "distance": 5, "topology": "loop", **opts})
    curves = _curves(root, "me", o)
    return {
        "kwargs": o.to_kwargs(units),
        "curves": {k: c["id"] for k, c in curves.items()},
        "units": units,
        "settings": o.settings(units, curves),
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
    plan = {"n": 3, "raise": None, "stop_after": None, "networks": 1, "ctx": None}

    def find_route(start, distance_mi=None, topology="lollipop", **kw):
        calls.append({"start": start, "distance_mi": distance_mi, "topology": topology, **kw})
        on_route, stop = kw["on_route"], kw["stop"]
        if plan["raise"]:
            raise vm.VertmaxxerError(plan["raise"])
        m = np.array([1, 1, 0])
        for net in range(plan["networks"]):
            edges = network(offset=1e-4 * net)
            for k in range(plan["n"]):
                on_route(edges, m, 100.0 + 10 * k, 300.0 - 10 * k, 0.1 * k, 0)
                if plan["stop_after"] == k:
                    plan["ctx"].stop = True
                if stop():
                    break
        on_route(edges, np.array([1, 1, 1]), 240.0, 260.0, 1.0, 0, final=True)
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
    assert routes[-1]["trace"][-1][1:] == [round(240 / 0.3048, 1), round(260 / 0.3048, 1)]
    assert any(e["type"] == "progress" and "bound" in e["message"] for e in ctx.events)

    rid = result["route_id"]
    meta = route_store.get_route(root, "me", rid)
    assert meta["source"] == "finder" and meta["name"] == result["name"] and meta["name"].startswith("Loop ")
    info = {r["label"]: r["value"] for r in meta["metadata"]["info"]}
    assert info["Shape"] == "loop (one loop)"
    assert "not proven" in info["Gain"] and "bound 853 ft" in info["Gain"]  # bound 260 m
    assert info["Distance"].endswith(" mi") and info["Flat-equivalent distance"].endswith("reversed)")
    assert info["Leg 1"].startswith("Ridge Trail, ") and info["Leg 2"].startswith("Valley Road, ")
    assert info["Curves"] == "road Strava, trail Strava" and info["Budget"] == "5.00 mi"
    assert info["Search"].startswith("finished")
    assert meta["metadata"]["bound_m"] == 260.0 and meta["metadata"]["proven"] is False
    assert not result["stopped"]

    kw = calls[0]
    assert kw["start"] == [list(START)] and kw["distance_mi"] == 5 and kw["topology"] == "loop"
    assert kw["stop"] == ctx.should_stop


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
    assert {r["label"]: r["value"] for r in ctx2.params["settings"]}["Curves"] == "road Garmin, trail Strava"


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
