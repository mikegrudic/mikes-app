"""Road + trail's option: one grade curve by default, Separate grade curves for the joint model. The trail effort
factor s_t (trail_scale) is gone: a request asking for it is refused, and a stored request with trail_scale: false,
as normalize used to write it, still normalizes and refits. Synthetic runs as in test_joint_surfaces."""

import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from hrmodel.models import RunGapModel

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.server.app import create_app
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("joint_jobs", Path(__file__).with_name("test_joint_surfaces.py"))
jj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jj)

BOTH = {**jj.FAST, "n_boot": 0, "surface": "both", "window": {"kind": "single", "until": jj.UNTIL}}


def test_options_pick_the_model():
    """Road + trail fits one curve unless separate_curves, which other surfaces and rides ignore; the joint model
    has no s_t."""

    def built(**p):
        q = F.normalize({"surface": "both", **p})
        return q, F.build_model(None, q)

    q, m = built()
    assert q["separate_curves"] is False and m.name == "run_gap"
    q, m = built(separate_curves=True)
    assert m.name == F.JOINT and "s_t" not in m.names and m.options == {}
    for p in ({"surface": "road"}, {"sport": "ride", "surface": "both"}):
        assert F.normalize({**p, "separate_curves": True})["separate_curves"] is False
    for p in ({}, {"separate_curves": True}):
        assert "trail_scale" not in F.normalize({"surface": "both", **p})


def test_trail_scale_is_refused():
    with pytest.raises(ValueError, match="trail effort factor s_t .* no longer offered"):
        F.normalize({"surface": "both", "separate_curves": True, "trail_scale": True})


def test_road_and_trail_by_default_is_one_curve(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    jj.seed_joint(tmp_path, n=3)
    fid = fit_kind.run(jj.Ctx(tmp_path, BOTH))["fit_id"]
    meta = F.read_meta(tmp_path, "me", fid)
    assert meta["model"]["name"] == "run_gap" and F.load_fit(tmp_path, "me", fid).names == RunGapModel().names
    assert "surfaces" not in meta and not (F.fit_dir(tmp_path, "me", fid) / "curve_trail.npz").exists()


def test_stored_requests_with_trail_scale_false_still_open_and_refit(tmp_path):
    """A joint fit stored when requests carried trail_scale: false opens as it was, and its refit, which copies its
    request, normalizes without the key and fits the joint model again."""
    create_profile(tmp_path, "Me", pid="me")
    jj.seed_joint(tmp_path, n=3)
    fid = fit_kind.run(jj.Ctx(tmp_path, {**BOTH, "separate_curves": True}))["fit_id"]
    d = F.fit_dir(tmp_path, "me", fid)
    meta = read_json(d / "meta.json")
    meta["params"]["trail_scale"] = False
    write_json(d / "meta.json", meta)
    with TestClient(create_app(tmp_path)) as c:
        s = c.get(f"/api/p/me/fits/{fid}").json()
    assert "a grade curve each" in str(s["info"]) and "s_t" not in str(s) and "params_note" not in s
    req = F.refit_request(meta)
    assert req["trail_scale"] is False and "trail_scale" not in F.normalize(req)
    new = fit_kind.run(jj.Ctx(tmp_path, {**req, "workers": 1}))["fit_id"]
    f = F.load_fit(tmp_path, "me", new)
    assert f.model_name == F.JOINT and f.model_options == {} and f.names == F.load_fit(tmp_path, "me", fid).names
    assert "trail_scale" not in F.read_meta(tmp_path, "me", new)["params"]


def test_joint_fits_from_before_the_option_still_open(tmp_path):
    """A joint fit stored before the option existed: no separate_curves in its request, no options in its model.
    It opens as the joint model, and its refit stays joint."""
    create_profile(tmp_path, "Me", pid="me")
    jj.seed_joint(tmp_path, n=3)
    fid = fit_kind.run(jj.Ctx(tmp_path, {**BOTH, "separate_curves": True}))["fit_id"]
    d = F.fit_dir(tmp_path, "me", fid)
    meta = read_json(d / "meta.json")
    del meta["params"]["separate_curves"]
    write_json(d / "meta.json", meta)
    assert read_json(d / "result.json")["model"] == {"name": F.JOINT, "version": 1, "options": {}}
    with TestClient(create_app(tmp_path)) as c:
        s = c.get(f"/api/p/me/fits/{fid}").json()
    assert "a grade curve each" in str(s["info"]) and "param=a_t" in s["equations"]["latex"]
    assert F.normalize(F.refit_request(F.read_meta(tmp_path, "me", fid)))["separate_curves"] is True
