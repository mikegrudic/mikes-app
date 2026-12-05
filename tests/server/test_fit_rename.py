"""Renaming a stored fit: the name everywhere it shows, the automatic name back on an empty one, validation, and
nothing else about the fit changing."""

import hashlib
import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server.app import create_app
from mikes_app.store import curves as curve_store
from mikes_app.store import fits as F
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("fits_fixtures", Path(__file__).with_name("test_fits_api.py"))
ft = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ft)
fx = ft.fx


@pytest.fixture
def lib(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    ids = fx.seed_runs(tmp_path, "me", 6)
    fid = ft.run_fit(tmp_path, window={"kind": "boxcar", "days": 30, "until": "2026-09-30"})
    with TestClient(create_app(tmp_path)) as c:
        yield tmp_path, c, fid, ids


def files(d: Path) -> dict:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(d.iterdir()) if p.name != "meta.json"}


def listed(c, fid):
    return next(f for f in c.get("/api/p/me/fits").json()["fits"] if f["id"] == fid)


def test_rename_and_restore(lib):
    root, c, fid, _ = lib
    auto = "Run road, 30-day window to 2026-09-30"
    d = F.fit_dir(root, "me", fid)
    before, meta_before = files(d), F.read_meta(root, "me", fid)
    assert meta_before["name"] == auto and F.get_current(root, "me", "run") == fid
    r = c.patch(f"/api/p/me/fits/{fid}", json={"name": "  Spring base  "})
    assert r.status_code == 200 and r.json()["name"] == "Spring base" and r.json()["current"]
    # shown in the Result list, the Parameters view and the Predict tab's fit list
    assert listed(c, fid)["name"] == "Spring base"
    info = {x["label"]: x["value"] for x in c.get(f"/api/p/me/fits/{fid}").json()["info"]}
    assert info["Name"] == "Spring base"
    assert c.get("/api/p/me/predict/fits?sport=run").json()["fits"][0]["label"].startswith("Spring base · ")
    # nothing else changed: the files, the rest of meta.json, the current pointer
    assert files(d) == before and F.get_current(root, "me", "run") == fid
    assert {**F.read_meta(root, "me", fid), "name": auto} == meta_before
    # a curve published now names the fit as it is now; a refit is a new fit, with the automatic name
    pub = c.post(f"/api/p/me/fits/{fid}/publish", json={"name": "Spring curve"}).json()
    assert curve_store.load_curve(root, "me", pub["curve"]["id"]).meta["fit_name"] == "Spring base"
    assert F.refit_request(F.read_meta(root, "me", fid))["name"] is None
    # an empty name gives the automatic one back
    assert c.patch(f"/api/p/me/fits/{fid}", json={"name": "   "}).json()["name"] == auto
    assert c.patch(f"/api/p/me/fits/{fid}", json={"name": None}).json()["name"] == auto
    assert F.read_meta(root, "me", fid)["name"] == auto
    # the curve published under the old name keeps it
    assert curve_store.load_curve(root, "me", pub["curve"]["id"]).meta["fit_name"] == "Spring base"


@pytest.mark.parametrize(
    "body, why",
    [({"name": "x" * 101}, "at most 100"), ({"name": "a\tb"}, "control"), ({"name": "line\nbreak"}, "control"),
     ({"name": 5}, "text"), ({}, "name"), ({"name": "a", "current": True}, "name")],
)  # fmt: skip
def test_names_refused(lib, body, why):
    root, c, fid, _ = lib
    r = c.patch(f"/api/p/me/fits/{fid}", json=body)
    assert r.status_code == 400 and why in r.json()["error"]
    assert F.read_meta(root, "me", fid)["name"] == "Run road, 30-day window to 2026-09-30"


def test_limits_and_unknown_fits(lib):
    _, c, fid, _ = lib
    assert c.patch(f"/api/p/me/fits/{fid}", json={"name": "é" * 100}).json()["name"] == "é" * 100
    assert c.patch("/api/p/me/fits/20990101-000000-000000", json={"name": "x"}).status_code == 404


def test_a_rolling_fit_gets_its_own_automatic_name_back(lib):
    root, c, _, _ = lib
    p = {"slow": False, "n_boot": 0, "cv": False, "window": {"kind": "boxcar", "days": 6, "until": "2026-09-12"},
         "grid": {"from": "2026-09-08", "step_days": 4}}  # fmt: skip
    fid = rolling_fit.run(ft.Ctx(root, p))["fit_id"]
    auto = F.read_meta(root, "me", fid)["name"]
    assert auto == "Rolling: Run road, 6-day window to 2026-09-12"
    assert c.patch(f"/api/p/me/fits/{fid}", json={"name": "Weekly"}).json()["name"] == "Weekly"
    assert c.patch(f"/api/p/me/fits/{fid}", json={"name": ""}).json()["name"] == auto
