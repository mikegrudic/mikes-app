"""Surface labels of trail runs and routes: map tiles and coverage, the stored labels, the labelling job and the
API. The map is made up, in a private cache (tests/conftest.py); Overpass is a stub, so no request leaves."""

import importlib.util
import json
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core import surface as S
from mikes_app.core.gpx import Track, write_gpx
from mikes_app.jobs import JobError
from mikes_app.jobs.kinds import surface_labels as job
from mikes_app.jobs.runner import LIGHT_KINDS
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import osm as O
from mikes_app.store import routes as R
from mikes_app.store import surface_labels as L
from mikes_app.store.fs import read_json
from mikes_app.store.profiles import create_profile

vcore = pytest.importorskip("vertmaxxer.core")

TESTS = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fx = _load("activity_fixtures", TESTS / "server" / "test_activities_api.py")
ms = _load("surface_core_tests", TESTS / "core" / "test_surface.py")
pt = _load("places_tests", TESTS / "server" / "test_places_api.py")
at, track, MAP = ms.at, ms.track, ms.MAP

# along the road from 500 m west of the junction, then north on the trail; and a run along the road only
TRAIL_LEGS = ((-500, 0), (0, 0), (0, 800))
ROAD_LEGS = ((-700, 0), (700, 0))


def run_fit(day, legs, sub_sport="trail", seed=0):
    """FIT bytes of a run along ``legs`` (m from the made-up map's origin) at 3 m/s, a record a second."""
    lat, lon, d = track(*legs, step=3.0, seed=seed)
    n = len(d)
    t = np.arange(n, dtype=float)
    hr = 130 + 10 * np.sin(t / 100)
    return fx.activity_fit(t, hr, start=fx.T0 + timedelta(days=day), sub_sport=sub_sport, speed=np.full(n, 3.0),
                           altitude=300 + 5 * np.sin(t / 50), position=(lat, lon), distance=d)  # fmt: skip


def seed_cache(cache, elements=MAP, name="osm_cafe0000cafe0000", radius=5000.0, roads=True):
    """A vertmaxxer answer covering a circle around the made-up map's origin."""
    (cache / f"{name}.json").write_text(json.dumps({"elements": elements}))
    meta = {"points": [list(at(0, 0))], "radius": radius, "roads": roads, "way_ids": []}
    (cache / f"{name}.meta.json").write_text(json.dumps(meta))


class Overpass:
    """Stands in for requests.post in vertmaxxer: answers a tile query with the made-up map's ways inside it."""

    def __init__(self, elements=MAP):
        self.calls, self.elements = [], elements

    def __call__(self, url, data=None, headers=None, timeout=None):
        self.calls.append((url, data["data"]))
        assert "around" not in data["data"], "a query this stub cannot answer"  # fails the test, never retried
        s, w, n, e = (float(v) for v in data["data"].split("](")[1].split(")")[0].split(","))
        nodes = {x["id"]: x for x in self.elements if x["type"] == "node"}
        ways = [x for x in self.elements if x["type"] == "way"
                and any(s <= nodes[i]["lat"] <= n and w <= nodes[i]["lon"] <= e for i in x["nodes"])]  # fmt: skip
        used = {i for x in ways for i in x["nodes"]}
        body = {"elements": [nodes[i] for i in used] + ways}

        class Response:
            status_code = 200

            def json(self):
                return body

            def raise_for_status(self):
                pass

        return Response()


@pytest.fixture
def overpass(monkeypatch):
    stub = Overpass()
    monkeypatch.setattr(vcore.requests, "post", stub)
    return stub


@pytest.fixture
def root(tmp_path, overpass):
    create_profile(tmp_path, "Me", pid="me")
    return tmp_path


class Ctx:
    def __init__(self, root, params=None, stop=False):
        self.data_root, self.pid, self.params = root, "me", params or {}
        self.events, self.lines, self.stop = [], [], stop

    def emit(self, e):
        self.events.append(e)

    def should_stop(self):
        return self.stop

    def log(self, m):
        self.lines.append(m)


def add(root, *files):
    out = A.add_files(root, "me", list(files))
    assert not out["skipped"], out["skipped"]
    return out["added"]


def record(root, aid):
    return read_json(L.run_path(root, "me", aid))


def labels_at(root, aid):
    """The label of each record of an activity, from its stored stretches."""
    t, *_ = L.activity_track(root, "me", aid)
    return S.expand(record(root, aid)["stretches"], t)


# --- tiles and coverage ---------------------------------------------------------------------------------------------


def test_a_tile_holds_its_points_and_is_a_few_km_across():
    rng = np.random.default_rng(0)
    lat, lon = rng.uniform(-60, 60, 200), rng.uniform(-180, 180, 200)
    x, y = O.tile_xy(lat, lon)
    for la, lo, xi, yi in zip(lat, lon, x, y):
        s, w, n, e = O.tile_bbox(xi, yi)
        assert s <= la <= n and w <= lo <= e
    s, w, n, e = O.tile_bbox(*(v[0] for v in O.tile_xy([41.4], [-73.95])))
    assert (n - s) * S.M_PER_DEG == pytest.approx(3700, rel=0.05)
    assert (e - w) * S.M_PER_DEG * np.cos(np.radians(41.4)) == pytest.approx(3700, rel=0.05)


def test_coverage_by_circles_and_by_tiles(root, private_map_cache):
    maps = O.MapData(private_map_cache, O.work_dir(root, "me"))
    la, lo = at(np.array([0.0, 4000.0, 5000.0 - 40]), np.zeros(3))
    assert not maps.covered(la, lo).any()
    seed_cache(private_map_cache)
    maps.rescan()
    assert maps.covered(la, lo).tolist() == [True, True, False]  # within the circle, but not by COVER_MARGIN_M
    # vertmaxxer's answers without roads do not count
    seed_cache(private_map_cache, name="osm_0000000000000001", radius=50_000.0, roads=False)
    maps.rescan()
    assert maps.covered(la, lo).tolist() == [True, True, False]
    # a tile covers its points once its neighbours within the margin are there too; this one is 10 tiles east
    x, y = (int(v[0]) + k for v, k in zip(O.tile_xy([la[0]], [lo[0]]), (10, 0)))
    s, w, n, e = O.tile_bbox(x, y)
    mid = ((s + n) / 2, (w + e) / 2)
    near_edge = (mid[0], w + 10 / (S.M_PER_DEG * np.cos(np.radians(mid[0]))))
    pts = np.array([mid, near_edge])
    maps.fetch(O.tile_key(x, y))
    assert maps.covered(pts[:, 0], pts[:, 1]).tolist() == [True, False]
    assert maps.needed(pts[:, 0], pts[:, 1]) == [O.tile_key(x - 1, y)]
    maps.fetch(O.tile_key(x - 1, y))
    assert maps.covered(pts[:, 0], pts[:, 1]).all() and maps.needed(pts[:, 0], pts[:, 1]) == []


def test_a_tile_goes_into_vertmaxxers_cache_in_its_format_and_is_reused(root, private_map_cache, overpass):
    maps = O.MapData(private_map_cache, O.work_dir(root, "me"))
    x, y = (int(v[0]) for v in O.tile_xy([at(0, 0)[0]], [at(0, 0)[1]]))
    assert maps.fetch(O.tile_key(x, y)) == 5
    ((url, query),) = overpass.calls
    assert url == "http://127.0.0.1:9/api/interpreter"  # tests/conftest.py's: no real server
    s, w, n, e = O.tile_bbox(x, y)
    assert f"({s:.7f},{w:.7f},{n:.7f},{e:.7f})" in query and "around" not in query  # a box, not the track
    (meta,) = private_map_cache.glob("osm_*.meta.json")
    m = json.loads(meta.read_text())
    assert m["roads"] is True and m["tile"] == [O.TILE_ZOOM, x, y] and m["way_ids"] == []
    assert (private_map_cache / meta.name.replace(".meta", "")).is_file()
    # fetched again, from the cache
    O.MapData(private_map_cache, O.work_dir(root, "me")).fetch(O.tile_key(x, y))
    assert len(overpass.calls) == 1
    # and vertmaxxer's own search reads it, without a request, for a circle inside the tile
    osm = vcore.fetch_osm([((s + n) / 2, (w + e) / 2)], 400.0, roads=True)
    assert len(overpass.calls) == 1 and isinstance(osm["elements"], list)
    # a tile with no ways is remembered by the profile, so it covers its points and is not needed again
    overpass.elements = []
    assert maps.fetch(O.tile_key(x + 5, y)) == 0 and len(overpass.calls) == 2
    s, w, n, e = O.tile_bbox(x + 5, y)
    again = O.MapData(private_map_cache, O.work_dir(root, "me"))
    assert again.covered([(s + n) / 2], [(w + e) / 2]).all() and again.needed([(s + n) / 2], [(w + e) / 2]) == []


# --- labels ---------------------------------------------------------------------------------------------------------


def test_a_trail_run_is_labelled_from_the_cache_by_the_job(root, private_map_cache, overpass):
    seed_cache(private_map_cache)
    add(
        root,
        ("1_ACTIVITY.fit", run_fit(0, TRAIL_LEGS)),
        ("2_ACTIVITY.fit", run_fit(1, ROAD_LEGS, "generic")),
        ("3_ACTIVITY.fit", fx.synth_run(3, fx.T0 + timedelta(days=2), sub_sport="trail")),
    )  # no GPS
    out = job.run(Ctx(root, {"fetch": True}))
    assert out["runs"] == 1 and out["tiles"] == 0 and overpass.calls == []  # no agreement: nothing fetched
    lab = labels_at(root, "1")
    *_, d = L.activity_track(root, "me", "1")
    assert np.all(lab[d < 480] == S.ROAD) and np.all(lab[d > 520] == S.TRAIL)
    rec = record(root, "1")
    assert rec["classifier"] == S.VERSION and rec["need"] == [] and rec["m"]["road"] == pytest.approx(500, abs=30)
    assert not L.run_path(root, "me", "2").exists() and not L.run_path(root, "me", "3").exists()  # a road run, no GPS
    assert job.run(Ctx(root))["summary"] == "Every trail run and route is labelled already."
    assert "surface_labels" in LIGHT_KINDS


def test_labels_are_redone_when_the_classifier_or_the_map_changes(root, private_map_cache, monkeypatch):
    seed_cache(private_map_cache)
    add(root, ("1_ACTIVITY.fit", run_fit(0, TRAIL_LEGS)))
    job.run(Ctx(root))
    first = record(root, "1")
    maps = O.MapData.for_profile(root, "me")
    assert L.pending_runs(root, "me", maps) == []
    monkeypatch.setattr(S, "VERSION", S.VERSION + 1)
    assert L.pending_runs(root, "me", maps) == ["1"]
    assert job.run(Ctx(root))["runs"] == 1 and record(root, "1")["classifier"] == S.VERSION
    # a new answer covering the run: labelled again, here with its road mapped as a path
    retagged = [dict(e, tags={"highway": "path"}) if e.get("id") == 1000 else e for e in MAP]
    seed_cache(private_map_cache, retagged, name="osm_beef0000beef0000")
    assert L.pending_runs(root, "me", O.MapData.for_profile(root, "me")) == ["1"]
    job.run(Ctx(root))
    assert record(root, "1")["map"] != first["map"] and record(root, "1")["m"]["road"] < first["m"]["road"]
    # a run's file replaced: labelled again
    (A.raw_dir(root, "me") / "1_ACTIVITY.fit").write_bytes(run_fit(0, TRAIL_LEGS, seed=4))
    assert L.pending_runs(root, "me", O.MapData.for_profile(root, "me")) == ["1"]


def test_tiles_are_fetched_only_with_agreement(root, private_map_cache, overpass):
    add(root, ("1_ACTIVITY.fit", run_fit(0, TRAIL_LEGS)))
    job.run(Ctx(root, {"fetch": True}))
    assert overpass.calls == []
    lab = labels_at(root, "1")
    assert np.all(lab == S.UNCOVERED) and record(root, "1")["need"]  # the run's own label wherever it is uncovered
    L.set_consent(root, "me", False)
    job.run(Ctx(root, {"fetch": True}))
    assert overpass.calls == []
    L.set_consent(root, "me", True)
    job.run(Ctx(root))  # agreed, but asked not to fetch
    assert overpass.calls == []
    out = job.run(Ctx(root, {"fetch": True}))
    assert out["tiles"] == len(overpass.calls) >= 1 and out["runs"] == 1  # labelled again once the tiles are in
    assert record(root, "1")["need"] == []
    *_, d = L.activity_track(root, "me", "1")
    lab = labels_at(root, "1")
    assert np.all(lab[d < 480] == S.ROAD) and np.all(lab[d > 520] == S.TRAIL)
    # only the tiles under the run: a request shows a tile, never the track
    assert all("around" not in q for _, q in overpass.calls)
    assert job.run(Ctx(root, {"fetch": True}))["tiles"] == 0


def test_routes_tiles_come_first_and_routes_are_labelled_before_the_runs_tiles(root, private_map_cache, overpass):
    add(root, ("1_ACTIVITY.fit", run_fit(0, TRAIL_LEGS)))
    r = R.add_route(root, "me", route_gpx(((20000, 0), (20800, 0))))["id"]  # tiles of its own, 20 km east
    job.run(Ctx(root))
    route_need, run_need = read_json(L.route_path(root, "me", r))["need"], record(root, "1")["need"]
    assert route_need and run_need and not set(route_need) & set(run_need)
    L.set_consent(root, "me", True)
    ctx = Ctx(root, {"fetch": True})
    job.run(ctx)
    msgs = [e.get("message", "") for e in ctx.events]
    down = [i for i, m in enumerate(msgs) if m.startswith("Downloading")]
    first = down[: len(route_need)]
    assert all("for routes" in msgs[i] for i in first) and not any("for routes" in msgs[i] for i in down[len(first):])
    between = msgs[first[-1] + 1 : down[len(first)]]
    assert any(m.startswith("Labelling surfaces") for m in between)  # the route, before the run's tiles
    assert read_json(L.route_path(root, "me", r))["need"] == [] and record(root, "1")["need"] == []


def test_the_fit_reads_the_counted_labels():
    """A gap the map leaves between two road stretches counts as road in a trail run's channel; others as trail."""
    rec = {"stretches": [[0, S.ROAD], [10, S.OFF], [20, S.ROAD], [30, S.OFF]],
           "counted": [[0, S.ROAD], [30, S.OFF]]}  # fmt: skip
    ch = L.trail_channel(rec, np.arange(40.0))
    assert np.all(ch[:30] == 0) and np.all(ch[30:] == 1)


def test_a_failed_download_ends_the_job_and_keeps_the_labels(root, private_map_cache, monkeypatch):
    add(root, ("1_ACTIVITY.fit", run_fit(0, TRAIL_LEGS)))
    L.set_consent(root, "me", True)
    monkeypatch.setattr(vcore.requests, "post", _refused)
    with pytest.raises(JobError, match="Labels so far are kept"):
        job.run(Ctx(root, {"fetch": True}))
    assert record(root, "1")["stretches"]


def _refused(url, **kw):
    raise vcore.requests.ConnectionError("refused")


def test_without_vertmaxxer_nothing_is_labelled(root, monkeypatch):
    monkeypatch.setattr(O, "cache_dir", lambda: None)
    add(root, ("1_ACTIVITY.fit", run_fit(0, TRAIL_LEGS)))
    assert O.MapData.for_profile(root, "me") is None
    assert L.run_labels(root, "me", "1") is None


def test_an_override_decides_which_runs_are_labelled(root, private_map_cache):
    seed_cache(private_map_cache)
    add(root, ("1_ACTIVITY.fit", run_fit(0, TRAIL_LEGS, "generic")))
    assert job.run(Ctx(root))["runs"] == 0
    A.annotate(root, "me", "1", surface="trail")
    assert job.run(Ctx(root))["runs"] == 1 and L.run_labels(root, "me", "1")
    A.annotate(root, "me", "1", surface="road")
    assert L.pending_runs(root, "me", O.MapData.for_profile(root, "me")) == []  # kept, unused while it is road


# --- routes ---------------------------------------------------------------------------------------------------------


def route_gpx(legs, step=40.0):
    """A sparse GPX route: a point every ``step`` m along the legs, no noise."""
    lat, lon, _ = track(*legs, step=step, wobble=0.0)
    return write_gpx(Track(lat=lat, lon=lon, ele=np.full(len(lat), 300.0), time=np.full(len(lat), np.nan), name="R"))


def test_an_imported_route_is_labelled_per_point(root, private_map_cache):
    seed_cache(private_map_cache)
    r = R.add_route(root, "me", route_gpx(TRAIL_LEGS))
    found = R.add_route(root, "me", route_gpx(TRAIL_LEGS), source="finder")
    R.save_searched(root, "me", found["id"], [0, 1], [0, 1], [0, 0], [True, False])
    assert job.run(Ctx(root))["routes"] == 1
    lab = L.route_labels(root, "me", r["id"])
    lat, lon = L.route_track(root, "me", r["id"])
    d = L.track_distance(lat, lon)
    assert len(lab) == len(lat) and np.all(lab[d < 450] == S.ROAD) and np.all(lab[d > 540] == S.TRAIL)
    assert L.route_labels(root, "me", found["id"]) is None  # a search's route keeps the search's flags


# --- the API --------------------------------------------------------------------------------------------------------


@pytest.fixture
def client(root):
    with TestClient(create_app(root)) as c:
        c.app.state.runner = pt.StubRunner()
        yield c


def test_an_import_starts_labelling_and_asks_once(client, root, private_map_cache):
    seed_cache(private_map_cache)
    stub = client.app.state.runner
    s = client.get("/api/p/me/surfaces").json()
    assert s["consent"] is None and s["available"] and "overpass-api.de" in s["confirm"]
    out = pt.upload(client, ("1_ACTIVITY.fit", run_fit(0, ROAD_LEGS, "generic")))
    assert out["surfaces_job"] is None and out["ask_surfaces"] is False  # a road run
    out = pt.upload(client, ("2_ACTIVITY.fit", run_fit(1, TRAIL_LEGS)))
    assert out["surfaces_job"]["kind"] == "surface_labels" and out["ask_surfaces"] is True
    assert stub.submitted.count("surface_labels") == 1
    # a menu request refuses without the agreement; an automatic one labels from the cache
    r = client.post("/api/p/me/surfaces/label", json={"fetch": True, "ask": True})
    assert r.status_code == 409 and "agreement" in r.json()["error"]
    assert client.put("/api/p/me/surfaces/consent", json={"allow": False}).json()["consent"] is False
    assert pt.upload(client, ("3_ACTIVITY.fit", run_fit(2, TRAIL_LEGS, seed=1)))["ask_surfaces"] is False


def test_a_route_import_and_an_override_start_labelling(client, root, private_map_cache):
    seed_cache(private_map_cache)
    stub = client.app.state.runner
    r = client.post("/api/p/me/routes", files={"file": ("r.gpx", route_gpx(TRAIL_LEGS))})
    assert r.status_code == 200 and stub.submitted == ["surface_labels"]
    stub.active.clear()
    job.run(Ctx(root))
    pt.upload(client, ("1_ACTIVITY.fit", run_fit(0, TRAIL_LEGS, "generic")))
    assert stub.submitted == ["surface_labels"]  # a road run starts nothing
    client.patch("/api/p/me/activities/1", json={"surface": "trail"})
    assert stub.submitted == ["surface_labels", "surface_labels"]
    # nothing to do: nothing started
    stub.active.clear()
    job.run(Ctx(root))
    assert client.post("/api/p/me/surfaces/label", json={"fetch": True}).json()["job"] is None


def test_why_a_routes_road_and_trail_are_not_known(client, root, private_map_cache):
    from mikes_app.store.fs import write_json

    seed_cache(private_map_cache)
    r = R.add_route(root, "me", route_gpx(TRAIL_LEGS))["id"]

    def detail():
        return client.get(f"/api/p/me/routes/{r}").json()["surface_str"]

    assert L.route_unknown(root, "me", r) == "it is not labelled yet"
    assert detail() == "not known: it is not labelled yet"
    job.run(Ctx(root))
    assert L.route_unknown(root, "me", r) is None and "trail" in detail()
    # labelled, but nowhere on the map: tiles still to fetch, or none
    rec = read_json(L.route_path(root, "me", r))
    n = rec["stretches"][-1][0] + 1
    write_json(L.route_path(root, "me", r), {**rec, "stretches": [[0, S.UNCOVERED]], "need": ["13/1/1"]})
    assert "Look up trail maps" in L.route_unknown(root, "me", r)
    L.set_consent(root, "me", True)
    assert L.route_unknown(root, "me", r) == "the map tiles along it are not downloaded yet"
    write_json(L.route_path(root, "me", r), {**rec, "stretches": [[0, S.OFF], [n // 2, S.UNCOVERED]], "need": []})
    assert detail() == "not known: OpenStreetMap shows no road or path along it"
    write_json(L.route_path(root, "me", r), {"classifier": S.VERSION, "file": rec["file"], "error": "no GPS positions"})
    assert L.route_unknown(root, "me", r) == "it could not be labelled (no GPS positions)"
