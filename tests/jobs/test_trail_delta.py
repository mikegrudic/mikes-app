"""Joint fits with the trail offset Δ (trail_delta): trail runs' map labels per sample, Δ fitted from the runs that
switch surface, requests without the option keeping their old meaning, the rolling cache, and Average TAP and the
plan of a labelled route reading Δ. Synthetic runs along the made-up map of tests/core/test_surface.py."""

import importlib.util
import json
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.models import RunGapSurfacesModel
from hrmodel.sessions import load_run

from mikes_app.core import surface as S
from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.jobs.kinds import surface_labels as label_job
from mikes_app.server.app import create_app
from mikes_app.server.routes_plan import tap_source
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store import routes as R
from mikes_app.store import surface_labels as L
from mikes_app.store.fs import write_json
from mikes_app.store.profiles import create_profile

vcore = pytest.importorskip("vertmaxxer.core")
TESTS = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sl = _load("surface_label_tests", TESTS / "jobs" / "test_surface_labels.py")
jj = _load("joint_jobs", TESTS / "jobs" / "test_joint_surfaces.py")
fx, at, track = sl.fx, sl.at, sl.track

DELTA, REMAINDER = 6.0, 2.0  # bpm: on trail stretches, and trail runs' baselines above road's
THETA = np.r_[fx.RUN_THETA, jj.TRAIL_CURVE, DELTA]  # slow stage off, as FAST holds it
TRUE = RunGapSurfacesModel(trail_delta=True)
UNTIL = "2026-09-30"
WIN = {"kind": "single", "until": UNTIL}
NEW = {**jj.FAST, **jj.SEPARATE, "trail_delta": True, "window": WIN}
OLD = {**jj.FAST, **jj.SEPARATE, "window": WIN}  # a joint request stored before the option
LAP = {
    "road": ((-800, 0), (800, 0), (-800, 0)),
    "trail": ((0, 100), (0, 1400), (0, 100)),  # starts 100 m up the trail: never on the road
    "mixed": ((-800, 0), (0, 0), (0, 1400), (0, 0), (-800, 0)),
}


def on_trail(legs, d):
    """The true surface at distance d along legs: trail north of the road."""
    pts = np.asarray(legs, float)
    cum = np.r_[0, np.cumsum(np.hypot(*np.diff(pts, axis=0).T))]
    y = np.interp(d, cum, pts[:, 1])
    return (y > 0.5).astype(float)


def synth(kind, k, day):
    """(FIT bytes of a 30-minute run of laps of LAP[kind] given its heart rate, the true surface per record): about
    3 m/s, a record a second."""
    rng = np.random.default_rng(k)
    legs = LAP[kind] * 3
    n = 1800
    t = np.arange(n, dtype=float)
    v = np.repeat(rng.uniform(2.4, 3.6, n // 120 + 1), 120)[:n]
    d = np.r_[0, np.cumsum(v[1:])]
    pts = np.asarray(legs, float)
    cum = np.r_[0, np.cumsum(np.hypot(*np.diff(pts, axis=0).T))]
    x, y = np.interp(d, cum, pts[:, 0]), np.interp(d, cum, pts[:, 1])
    lat, lon = at(x + rng.normal(0, 3, n), y + rng.normal(0, 3, n))
    alt = 300 + 0.04 * y + 8 * np.sin(d / 400)  # the trail climbs gently, and both roll
    sub = "generic" if kind == "road" else "trail"

    def fit_bytes(hr):
        return fx.activity_fit(t, hr, start=fx.T0 + timedelta(days=day), sub_sport=sub, speed=v, altitude=alt,
                               position=(lat, lon), distance=d)  # fmt: skip

    return fit_bytes, on_trail(legs, d)


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    """Road, trail and mixed runs, every trail-labelled one labelled from the made-up map; the made-up map is in a
    cache of this module's own, set only while labelling."""
    root = tmp_path_factory.mktemp("delta")
    cache = tmp_path_factory.mktemp("map")
    create_profile(root, "Me", pid="me")
    sl.seed_cache(cache)
    ids = {}
    work = tmp_path_factory.mktemp("work")
    for i, kind in enumerate(["road", "trail", "mixed"] * 4):
        k = 100 + i
        fit_bytes, trail = synth(kind, k, i)
        p = work / f"{k}_ACTIVITY.fit"
        p.write_bytes(fit_bytes(np.full(1800, 120.0)))
        s = load_run(p, speed="distance")  # speed and grade as the app reads them
        s.channels["trail"] = trail
        h = 100.0 + (REMAINDER if kind != "road" else 0.0) + (i // 3) % 3  # the same day-to-day spread each
        hr = TRUE.predict(THETA, np.full(len(s.t), h), s) + np.random.default_rng(k).normal(0, 0.5, len(s.t))
        hr[0] = 120.0
        sl.add(root, (f"{k}_ACTIVITY.fit", fit_bytes(hr)))
        ids.setdefault(kind, []).append(str(k))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(vcore, "CACHE_DIR", cache)
        mp.setenv("VERTMAXXER_CACHE", str(cache))
        assert label_job.run(sl.Ctx(root))["runs"] == 8
    return root, ids, cache


@pytest.fixture(scope="module")
def fits(lib):
    root = lib[0]
    new = fit_kind.run(jj.Ctx(root, {**NEW, "n_boot": 32}))["fit_id"]  # enough for a 68 % band
    old = fit_kind.run(jj.Ctx(root, OLD))["fit_id"]
    return new, old


def test_the_labels_split_mixed_runs(lib):
    root, ids, _ = lib
    for kind in ("trail", "mixed"):
        for aid in ids[kind]:
            rec = L.run_labels(root, "me", aid)
            m = rec["m"]
            share = m["road"] / sum(m.values())
            assert (share < 0.01) if kind == "trail" else (0.3 < share < 0.5), (aid, m)
    assert all(L.run_labels(root, "me", a) is None for a in ids["road"])


def test_delta_is_fitted_from_the_runs_that_switch(lib, fits):
    root, ids, _ = lib
    new, _ = fits
    meta, f = F.read_meta(root, "me", new), F.load_fit(root, "me", new)
    assert meta["params"]["trail_delta"] is True and f.model_options.get("trail_delta") is True
    th = dict(zip(f.names, f.theta))
    assert "delta_t" in f.free and th["delta_t"] == pytest.approx(DELTA, abs=1.0)
    # the run-level surface stays each run's own, and the labels used are recorded
    assert meta["surfaces"] == {a: "road" if a in ids["road"] else "trail" for k in ids for a in ids[k]}
    assert set(meta["labels"]) == set(ids["trail"] + ids["mixed"])
    # trail runs' typical baseline is the day-level remainder above road's, not Δ as well
    with np.load(F.fit_dir(root, "me", new) / "h_typ_by.npz") as z:
        assert float(z["trail_hat"]) - float(z["road_hat"]) == pytest.approx(REMAINDER, abs=1.0)


def test_a_request_without_the_option_keeps_its_meaning(lib, fits):
    root, ids, _ = lib
    _, old = fits
    meta, f = F.read_meta(root, "me", old), F.load_fit(root, "me", old)
    assert meta["params"]["trail_delta"] is False and "delta_t" not in f.names and "labels" not in meta
    p = F.normalize(OLD)
    s = F.load_for(root, "me", ids["mixed"][0], p, surface="trail")
    assert np.all(s.channels["trail"] == 1.0) and F.surface_of(s) == "trail"  # run-level, labels or not
    assert F.refit_request(meta)["trail_delta"] is False
    redo = fit_kind.run(jj.Ctx(root, {**F.refit_request(meta), "workers": 1}))["fit_id"]
    assert "delta_t" not in F.load_fit(root, "me", redo).names
    # and a new request's model reads every sample of a run that starts on road
    s = F.load_for(root, "me", ids["mixed"][0], F.normalize(NEW), surface="trail")
    assert s.channels["trail"][0] == 0.0 and s.channels["trail"].max() == 1.0 and F.surface_of(s) == "trail"


def test_delta_is_held_at_zero_without_a_run_on_both(lib):
    root, ids, _ = lib
    fid = fit_kind.run(jj.Ctx(root, {**NEW, "n_boot": 0, "ids": ids["road"] + ids["trail"]}))["fit_id"]
    f = F.load_fit(root, "me", fid)
    assert "delta_t" not in f.free and f.theta[f.names.index("delta_t")] == 0.0
    assert f.options["fix"]["delta_t"] == 0.0


def test_an_override_to_road_drops_the_labels(lib):
    root, ids, _ = lib
    aid = ids["mixed"][1]
    A.annotate(root, "me", aid, surface="road")
    try:
        s = F.load_for(root, "me", aid, F.normalize(NEW), surface="road")
        assert np.all(s.channels["trail"] == 0.0) and F.surface_of(s) == "road"
    finally:
        A.annotate(root, "me", aid, surface=None)


def test_the_rolling_cache_follows_the_labels(lib):
    root, ids, _ = lib
    params = {**NEW, "n_boot": 0, "window": {"kind": "boxcar", "days": 4, "until": "2026-09-12"},
              "grid": {"from": "2026-09-06", "to": "2026-09-12", "step_days": 3}}  # fmt: skip
    first = jj.Ctx(root, params)
    out = rolling_fit.run(first)
    assert out["n_windows"] == 3
    again = jj.Ctx(root, params)
    assert rolling_fit.run(again)["n_computed"] == 0
    # one mixed run's labels change: only the windows holding it are fitted again
    aid = ids["mixed"][3]  # day 11
    p = L.run_path(root, "me", aid)
    rec = json.loads(p.read_text())
    write_json(p, {**rec, "stretches": [[0.0, S.TRAIL]]})
    try:
        changed = jj.Ctx(root, params)
        assert rolling_fit.run(changed)["n_computed"] == 1
    finally:
        write_json(p, rec)
    # a request without the option never reads labels, so its windows are as before
    old = {**params, "trail_delta": False}
    rolling_fit.run(jj.Ctx(root, old))
    write_json(p, {**rec, "stretches": [[0.0, S.TRAIL]]})
    try:
        assert rolling_fit.run(jj.Ctx(root, old))["n_computed"] == 0
    finally:
        write_json(p, rec)


def test_parameters_view_shows_delta_and_the_remainder(lib, fits):
    root, _, _ = lib
    new, old = fits
    with TestClient(create_app(root)) as c:
        s = c.get(f"/api/p/me/fits/{new}").json()
        rows = [p["name"] for p in s["params"]]
        j = rows.index("delta_t")
        assert s["params"][j]["label"].startswith("Trail offset Δ") and s["params"][j]["interval_str"]
        assert s["params"][j + 1]["secondary"] and "beyond Δ" in s["params"][j + 1]["label"]
        assert "trail_offset" not in {d["key"] for d in s["derived"]} and s["derived_note"].startswith("Δ is")
        assert r"\Delta_{\mathrm{t}}" in s["equations"]["latex"]
        o = c.get(f"/api/p/me/fits/{old}").json()
        assert "delta_t" not in [p["name"] for p in o["params"]] and "trail_offset" in {d["key"] for d in o["derived"]}


def test_average_tap_uses_delta(lib, fits):
    root, _, cache = lib
    new, old = fits
    F.set_current(root, "me", "run", new)
    f = F.load_fit(root, "me", new)
    j = f.names.index("delta_t")
    tap, why = tap_source(root, "me")
    assert why is None and tap.fitted and tap.offset == pytest.approx(f.theta[j])
    assert np.array_equal(tap.draws[:, 0], f.ensemble.draws[:, j]) and tap.n_draws == 32
    F.set_current(root, "me", "run", old)
    tap, _ = tap_source(root, "me")
    assert not tap.fitted and tap.offset != pytest.approx(f.theta[j], abs=1e-6)


def test_a_labelled_route_plans_trail_where_the_map_shows_it(lib, fits):
    root, _, cache = lib
    new, _ = fits
    F.set_current(root, "me", "run", new)
    rid = R.add_route(root, "me", sl.route_gpx(((-800, 0), (0, 0), (0, 1400)), step=20.0))["id"]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(vcore, "CACHE_DIR", cache)
        mp.setenv("VERTMAXXER_CACHE", str(cache))
        assert label_job.run(sl.Ctx(root))["routes"] == 1
    with TestClient(create_app(root)) as c:
        p = c.post(f"/api/p/me/routes/{rid}/plan", json={"target": {"field": "tap", "text": "10:00"}}).json()
        assert {r["key"] for r in p["metrics"]} >= {"tap", "trail_gap"}
        assert p["surface"][0][2] == "road" and p["surface"][-1][2] in ("trail", "dirt")  # the track at the end
        delta = next(r for r in p["metrics"] if r["key"] == "trail_gap")
        assert "OpenStreetMap shows" in delta["tip"] and "Δ" in delta["tip"]
        hr = c.post(f"/api/p/me/routes/{rid}/plan/hr", json={}).json()
        assert hr["ok"] and any("as OpenStreetMap shows it" in n for n in hr["notes"])
        d = c.get(f"/api/p/me/routes/{rid}").json()
        assert d["surface"] and d["surface_str"].startswith("trail")
