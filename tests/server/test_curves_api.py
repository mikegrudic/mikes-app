"""Grade-curve library over HTTP and through the store."""

from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core.curves import GradeCurve, for_search
from mikes_app.server.app import create_app
from mikes_app.store import curves as store
from mikes_app.store.profiles import create_profile

GRID = np.linspace(-60.0, 60.0, 241)
KEYS = {"id", "name", "kind", "surface", "n_draws", "support", "support_str", "created"}
LISTED = KEYS | {"searches", "plans", "used_str"}  # a listing adds what routes name each curve


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    create_profile(tmp_path, "Alex", pid="alex", units="metric")
    with TestClient(create_app(tmp_path)) as c:
        c.root = tmp_path
        yield c


def quad(g):
    return 1.0 + 0.04 * g + 0.0012 * g**2


def two_column(path):
    g = np.arange(-12.0, 17.0)
    np.savetxt(path, np.column_stack([g, quad(g)]))
    return path


def six_column(path):
    """The older personal table: grade, factor, sd, then three other curves; descending grades, a comment."""
    g = np.arange(10.0, -11.0, -1.0)
    cols = [g, quad(g), 0.01 + 0.001 * np.abs(g)] + [np.full_like(g, 9.0)] * 3
    np.savetxt(path, np.column_stack(cols), header="personal table\ngrade f sd a b c")
    return path


def with_draws(path, k=200, surface="trail"):
    g = np.arange(-20.0, 21.0)
    rng = np.random.default_rng(5)
    draws = quad(g) * (1.0 + np.outer(rng.normal(0, 0.03, k), g / 20.0))
    meta = {"name": "fitted trail", "surface": surface, "estimator": "bootstrap"}
    GradeCurve(grade=g, f=quad(g), sd=draws.std(axis=0), draws=draws, meta=meta).save(path)
    return path


def post(client, path, pid="me", **form):
    return client.post(f"/api/p/{pid}/curves", files={"file": (path.name, path.read_bytes())}, data=form)


def test_builtins_and_current(client):
    r = client.get("/api/p/me/curves").json()
    assert [c["id"] for c in r["curves"]] == ["strava", "minetti", "garmin"]
    for c in r["curves"]:
        assert set(c) == LISTED and c["kind"] == "builtin" and c["n_draws"] == 0 and c["created"] is None
    garmin = r["curves"][2]
    assert garmin["support"] == [-24.0, 14.0] and garmin["support_str"] == "-24% to +14%"
    assert r["current"] == {"road": "strava", "trail": "strava"}


def test_import_three_formats(client, tmp_path):
    a = post(client, two_column(tmp_path / "plain.dat"), name="Plain road", surface="road")
    assert a.status_code == 200, a.text
    a = a.json()
    assert set(a) == KEYS
    assert (a["name"], a["kind"], a["surface"], a["n_draws"]) == ("Plain road", "imported", "road", 0)
    assert a["support"] == [-12.0, 16.0] and a["support_str"] == "-12% to +16%" and a["created"]

    b = post(client, six_column(tmp_path / "mike_trail_gap_table.dat")).json()
    assert (b["name"], b["surface"], b["n_draws"], b["support"]) == ("mike_trail_gap_table", None, 0, [-10.0, 10.0])

    c = post(client, with_draws(tmp_path / "fit.dat")).json()
    assert (c["name"], c["surface"], c["n_draws"]) == ("fitted trail", "trail", 200)

    listed = client.get("/api/p/me/curves").json()["curves"]
    assert [x["id"] for x in listed] == ["strava", "minetti", "garmin", c["id"], b["id"], a["id"]]  # newest first

    # Stored curves evaluate as the files they came from, with sd and draws intact.
    for cid, src in ((a["id"], "plain.dat"), (b["id"], "mike_trail_gap_table.dat"), (c["id"], "fit.dat")):
        stored, orig = store.load_curve(client.root, "me", cid), GradeCurve.load(tmp_path / src)
        assert np.array_equal(stored(GRID), orig(GRID))
        for attr in ("sd", "draws"):
            x, y = getattr(stored, attr), getattr(orig, attr)
            assert (x is None and y is None) or np.array_equal(x, y), attr
    assert store.load_curve(client.root, "me", c["id"]).meta["estimator"] == "bootstrap"

    # Profiles do not share curves.
    assert [x["id"] for x in client.get("/api/p/alex/curves").json()["curves"]] == ["strava", "minetti", "garmin"]
    assert client.delete(f"/api/p/alex/curves/{a['id']}").status_code == 404


def test_bad_tables(client, tmp_path):
    (tmp_path / "one.dat").write_text("1\n2\n3\n")
    r = post(client, tmp_path / "one.dat")
    assert r.status_code == 400 and "two columns" in r.json()["error"]
    (tmp_path / "neg.dat").write_text("0 1\n1 -1\n")
    r = post(client, tmp_path / "neg.dat")
    assert r.status_code == 400 and "neg.dat" in r.json()["error"] and "factors above 0" in r.json()["error"]
    two_column(tmp_path / "ok.dat")
    assert post(client, tmp_path / "ok.dat", surface="gravel").status_code == 400
    assert len(client.get("/api/p/me/curves").json()["curves"]) == 3


def test_delete_and_current(client, tmp_path):
    a = post(client, two_column(tmp_path / "road.dat")).json()["id"]
    b = post(client, with_draws(tmp_path / "trail.dat")).json()["id"]
    assert client.put("/api/p/me/curves/current", json={"road": a}).json() == {"road": a, "trail": "strava"}
    assert client.put("/api/p/me/curves/current", json={"trail": b}).json() == {"road": a, "trail": b}
    assert client.get("/api/p/me/curves").json()["current"] == {"road": a, "trail": b}
    assert client.put("/api/p/me/curves/current", json={"road": "nope"}).status_code == 404
    assert client.put("/api/p/me/curves/current", json={"road": "../x"}).status_code == 400

    r = client.delete("/api/p/me/curves/strava")
    assert r.status_code == 400 and "built in" in r.json()["error"]
    assert client.delete(f"/api/p/me/curves/{a}").json() == {"ok": True, "plans_reset": 0}
    assert client.delete(f"/api/p/me/curves/{a}").status_code == 404
    # a deleted current curve falls back to Strava's
    assert client.get("/api/p/me/curves").json()["current"] == {"road": "strava", "trail": b}
    assert [x["id"] for x in client.get("/api/p/me/curves").json()["curves"]][3:] == [b]


def test_curves_that_routes_name(client, tmp_path):
    """A search's curves are counted and cannot be deleted; a saved plan's choice is counted and, on delete, goes
    back to the default."""
    from mikes_app.store import routes as R

    a = post(client, two_column(tmp_path / "road.dat")).json()["id"]
    b = post(client, with_draws(tmp_path / "trail.dat")).json()["id"]
    gpx = (Path(__file__).parents[1] / "data" / "Escarpment_Race.gpx").read_bytes()
    found = R.add_route(client.root, "me", gpx, source="finder", metadata={"search": {"curves": {"road": a, "trail": a}}})
    plain = R.add_route(client.root, "me", gpx)
    R.save_plan(client.root, "me", plain["id"], "last", {"curve": b, "bias": 0.01})
    R.save_plan(client.root, "me", found["id"], "last", {"curve": None})
    listed = {c["id"]: c for c in client.get("/api/p/me/curves").json()["curves"]}
    assert (listed[a]["searches"], listed[a]["plans"], listed[a]["used_str"]) == (1, 0, "1 search")
    assert (listed[b]["searches"], listed[b]["plans"], listed[b]["used_str"]) == (0, 1, "1 plan")
    assert listed["strava"]["used_str"] == ""
    r = client.delete(f"/api/p/me/curves/{a}")
    assert r.status_code == 400 and "planning them as searched needs it" in r.json()["error"]
    assert client.delete(f"/api/p/me/curves/{b}").json() == {"ok": True, "plans_reset": 1}
    assert R.load_plan(client.root, "me", plain["id"], "last") == {"curve": None, "bias": 0.01}


@pytest.mark.parametrize("cid", ["strava", "minetti", "garmin", "stored"])
def test_write_table_for_vertmaxxer(client, tmp_path, cid):
    if cid == "stored":
        cid = post(client, with_draws(tmp_path / "fit.dat")).json()["id"]
    out = tmp_path / "out" / "road_gap_table.dat"
    store.write_table(client.root, "me", cid, out)
    curve = store.load_curve(client.root, "me", cid)
    table = np.loadtxt(out)[:, :2]
    g = table[:, 0]
    assert set(curve.grade) <= set(g) and np.array_equal(table[:, 1], curve(g))  # its own rows and values
    assert (g[0], g[-1]) == ((-60.0, 60.0) if cid != "strava" else (curve.grade[0], curve.grade[-1]))
    vcore = pytest.importorskip("vertmaxxer.core")
    # Minetti's polynomial is exact between its 1 % grid points, where a table can only interpolate.
    assert np.allclose(vcore.gap_factor(curve.grade, vcore.gap_table(out)), curve(curve.grade), rtol=1e-12, atol=0)
    x = np.linspace(-90, 90, 721)  # an as-searched plan reads it as vertmaxxer does
    assert np.array_equal(for_search(curve)(x), vcore.gap_factor(x, vcore.gap_table(out)))
