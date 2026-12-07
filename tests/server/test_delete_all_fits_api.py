"""DELETE /api/p/{pid}/fits: every fit of the profile goes, none is current after, grade adjustments stay."""

import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient

from mikes_app.core.curves import GradeCurve
from mikes_app.server.app import create_app
from mikes_app.store import curves as curve_store
from mikes_app.store import fits as F
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).parents[1] / "ui" / "test_model_ui.py")
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)


def test_every_fit_is_deleted_and_none_is_current(tmp_path):
    from mikes_app.jobs.kinds import fit as fit_kind

    create_profile(tmp_path, "Me", pid="me")
    ids, first = mu.seed(tmp_path)
    params = {"ids": ids[2:], "slow": False, "n_boot": 0, "compare": False, "window": {"kind": "single"}}
    fit_kind.run(mu.Ctx(tmp_path, params))
    curve = curve_store.add_curve(tmp_path, "me", GradeCurve.load("strava"), "Kept", "imported")
    assert F.get_current(tmp_path, "me", "run") == first
    with TestClient(create_app(tmp_path)) as client:
        assert client.delete("/api/p/me/fits").json() == {"deleted": 2}
        assert client.get("/api/p/me/fits").json()["fits"] == []
        assert client.delete("/api/p/me/fits").json() == {"deleted": 0}
    assert F.get_current(tmp_path, "me", "run") is None
    assert not [p for p in F.fits_dir(tmp_path, "me").iterdir() if p.is_dir()]
    assert curve_store.load_curve(tmp_path, "me", curve["id"]).name == "Kept"
