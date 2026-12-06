"""Past the grades a fit's data cover, its published curve, the pacing plan, Best efforts and the heart-rate model all
use the fit's own grade factor; no curve but the built-in Strava reads Strava's table."""

import json
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.fit import fit, grade_curve_table, jackknife
from hrmodel.models import RunGapModel, quad_f
from hrmodel.sessions import make_session

from mikes_app.core import curves as C
from mikes_app.server.app import create_app
from mikes_app.store import curves as curve_store
from mikes_app.store import fits as F
from mikes_app.store import routes as route_store
from mikes_app.store.profiles import create_profile

RUN = RunGapModel()
TRUE = np.array([15.0, 45.0, 0.0, 2.5, 700.0, 3.5, 14.0, 10.0])  # k, tau, d, p_d, tau_w, a, b, c; no slow stage
FID = "20261201-070000-000001"
T0 = datetime(2026, 11, 1, 7, tzinfo=UTC)
MI = 1609.344
GAP = "12:00"  # min per mile


def gentle_fit(n=10, seed=0):
    """A fit to synthetic runs whose grades stay within ±20 %, with a 200-draw jackknife; and its sessions."""
    rng = np.random.default_rng(seed)
    sessions = []
    for i in range(n):
        t = np.arange(1200.0)
        v = np.repeat(rng.uniform(2.0, 3.8, 6), 200)
        g = 20 * np.sin(2 * np.pi * t / 400 + rng.uniform(0, 6))
        s = make_session(t, np.r_[110.0, np.full(1199, np.nan)], {"v": v, "g": g}, id=f"a{i}",
                         start=T0 + timedelta(days=2 * i))  # fmt: skip
        s.hr = RUN.predict(TRUE, np.full(1200, rng.normal(60, 2)), s) + rng.normal(0, 1, 1200)
        sessions.append(s)
    f = fit(RUN, sessions, fix={"d": 0.0, "p_d": 2.5, "tau_w": 700.0})
    f.ensemble = jackknife(f, n_draws=200)
    return f, sessions


def store_fit(root, pid="me"):
    """The fit in the store's layout with its grade table, made the current run fit."""
    f, sessions = gentle_fit()
    d = F.fits_dir(root, pid) / FID
    f.save(d)
    np.savez(d / "curve.npz", **grade_curve_table(RUN, f.ensemble, sessions, min_minutes=5.0))
    meta = {"id": FID, "sport": "run", "created": "2026-12-01T07:00:00-05:00", "name": "Gentle",
            "window": {"kind": "single"}, "surface": "road", "heldout_rms": 1.0, "n_sessions": len(sessions),
            "estimator": "jackknife", "model": {"id": "builtin", "name": "run_gap", "version": RUN.version}}  # fmt: skip
    (d / "meta.json").write_text(json.dumps(meta))
    F.set_current(root, pid, "run", FID)
    return f


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    with TestClient(create_app(tmp_path)) as c:
        c.root = tmp_path
        yield c


def publish(client, **body):
    r = client.post(f"/api/p/me/fits/{FID}/publish", json={"name": "Gentle", "surface": "road", **body})
    assert r.status_code == 200, r.text
    return r.json()["curve"]["id"]


def steep_route():
    """A straight route: flat, 400 m at +40 %, flat, 800 m at -35 %, flat. Returns the GPX and the pitches' spans
    (m along the route)."""
    legs = [(1500.0, 0.0), (400.0, 0.40), (800.0, 0.0), (800.0, -0.35), (1500.0, 0.0)]
    d = np.arange(0.0, sum(n for n, _ in legs) + 1, 5.0)
    ends = np.cumsum([n for n, _ in legs])
    slope = np.array([s for _, s in legs])[np.minimum(np.searchsorted(ends, d, "right"), len(legs) - 1)]
    ele = 300.0 + np.r_[0.0, np.cumsum(slope[:-1] * np.diff(d))]
    lat = 42.0 + np.degrees(d / 6_371_000.0)
    pts = "".join(f'<trkpt lat="{a:.9f}" lon="-74.0"><ele>{e:.4f}</ele></trkpt>' for a, e in zip(lat, ele))
    gpx = ('<?xml version="1.0" encoding="UTF-8"?><gpx version="1.1" creator="test" '
           f'xmlns="http://www.topografix.com/GPX/1/1"><trk><name>Steep</name><trkseg>{pts}</trkseg></trk></gpx>')  # fmt: skip
    return gpx.encode(), {"up": (ends[0], ends[1]), "down": (ends[2], ends[3])}


def test_a_plan_at_fixed_gap_keeps_heart_rate_level_on_pitches_past_the_fits_grades(client):
    """The fit covers ±20 %; the route climbs at +40 % and descends at -35 %. Paced at a fixed GAP with the fit's
    published curve, the heart-rate forecast stays level on both pitches once past the transient."""
    store_fit(client.root)
    publish(client, make_current=True)
    gpx, pitches = steep_route()
    rid = route_store.add_route(client.root, "me", gpx)["id"]
    s = client.post(f"/api/p/me/routes/{rid}/plan/hr", json={"target": {"field": "gap", "text": GAP}}).json()
    assert s["ok"], s
    t, x, hr = np.array(s["t"]) * 60, np.array(s["x"]) * MI, np.array(s["median"])

    def settled(a, b, after=300.0):
        """Samples from ``after`` s past the start of the span [a, b] m to 30 m before its end."""
        start = t[np.searchsorted(x, a)]
        return (x >= a) & (x <= b - 30) & (t >= start + after)

    flat = settled(0.0, pitches["up"][0], after=600.0)
    level = np.median(hr[flat])
    assert np.ptp(hr[flat]) < 0.05
    for name, (a, b) in pitches.items():
        on = settled(a, b)
        assert on.sum() >= 10, name
        assert np.max(np.abs(hr[on] - level)) < 0.25, (name, np.max(np.abs(hr[on] - level)))
    note = client.post(f"/api/p/me/routes/{rid}/plan", json={}).json()["notes"]["support"]
    assert "outside Gentle's support" in note and note.endswith("there the fit's own grade factor is extrapolated.")


def test_the_published_table_spans_60_percent_and_its_form_carries_on_past_it(client):
    f = store_fit(client.root)
    cid = publish(client)
    c = curve_store.load_curve(client.root, "me", cid)
    with np.load(F.fit_dir(client.root, "me", FID) / "curve.npz") as z:
        data, minutes = (z["grade_pct"][0], z["grade_pct"][-1]), z["minutes"]
    assert -22 <= data[0] <= -15 and 15 <= data[1] <= 22 and c.support == data
    assert np.array_equal(c.grade, np.arange(-60.0, 61.0)) and np.array_equal(c.f, quad_f(*f.theta[5:8], c.grade))
    inside = (c.grade >= data[0]) & (c.grade <= data[1])
    assert np.all(c.minutes[~inside] == 0) and np.array_equal(c.minutes[inside], minutes)
    # the draws are the fit's draws' own curves, so the bands widen past the data
    assert np.array_equal(c.draws, np.array([quad_f(*th[5:8], c.grade) for th in f.ensemble.draws]))
    assert c.sd[0] > 2 * c.sd[inside].max() and c.sd[-1] > 2 * c.sd[inside].max()
    form = c.meta["form"]
    assert form["model"] == "run_gap" and form["params"] == ["a", "b", "c"] and form["floor"] == 0.1
    assert [form["a"], form["b"], form["c"]] == list(f.theta[5:8]) and len(form["draws"]) == 200
    past = np.r_[np.linspace(-150, -60.5, 50), np.linspace(60.5, 150, 50)]
    assert np.array_equal(c(past), RUN.grade_factor(f.theta, past))
    assert np.array_equal(c.draws_at(past), np.array([RUN.grade_factor(th, past) for th in f.ensemble.draws]))


def published_before_forms(client):
    """A fit's curve stored as Publish stored it before curves kept their fit's quadratic: the fit's grades only."""
    with np.load(F.fit_dir(client.root, "me", FID) / "curve.npz") as z:
        old = C.GradeCurve(grade=z["grade_pct"], f=z["f"], sd=z["f_sd"], minutes=z["minutes"], draws=z["draws"],
                           meta={"model": "run_gap", "fit_id": FID})  # fmt: skip
    return curve_store.add_curve(client.root, "me", old, "Old", "fitted", "road")["id"]


def test_a_curve_published_before_forms_takes_its_fits_form(client):
    f = store_fit(client.root)
    cid = published_before_forms(client)
    c = curve_store.load_curve(client.root, "me", cid)
    assert c.meta["form"] == F.curve_form(f) and c.support == (c.grade[0], c.grade[-1])
    past = np.r_[np.linspace(-90, c.grade[0] - 0.5, 40), np.linspace(c.grade[-1] + 0.5, 90, 40)]
    assert np.array_equal(c(past), RUN.grade_factor(f.theta, past))
    assert np.array_equal(c.draws_at(past), np.array([RUN.grade_factor(th, past) for th in f.ensemble.draws]))
    # with the fit gone, the quadratic fitted to the curve's own table, which is the fit's to rounding
    F.delete_fit(client.root, "me", FID)
    c = curve_store.load_curve(client.root, "me", cid)
    assert "form" not in c.meta
    assert np.allclose(c(past), RUN.grade_factor(f.theta, past), rtol=1e-9, atol=0)


def test_no_curve_but_strava_reads_stravas_table(client, monkeypatch, tmp_path):
    store_fit(client.root)
    ids = [publish(client), published_before_forms(client)]
    g = np.arange(-25.0, 31.0)
    np.savetxt(tmp_path / "plain.dat", np.column_stack([g, 1 + 0.035 * g + 0.0014 * g**2]))
    r = client.post("/api/p/me/curves", files={"file": ("plain.dat", (tmp_path / "plain.dat").read_bytes())})
    ids.append(r.json()["id"])
    gpx, _ = steep_route()
    rid = route_store.add_route(client.root, "me", gpx)["id"]

    def refuse():
        raise AssertionError("Strava's table read")

    monkeypatch.setattr(C, "_strava_table", refuse)
    for cid in (*ids, "garmin", "minetti"):
        r = client.post(f"/api/p/me/routes/{rid}/plan", json={"curve": cid, "target": {"field": "gap", "text": GAP}})
        assert r.status_code == 200, (cid, r.text)
        curve_store.write_table(client.root, "me", cid, tmp_path / f"{cid}.dat")
    with pytest.raises(AssertionError, match="Strava"):  # the spy works
        client.post(f"/api/p/me/routes/{rid}/plan", json={"curve": "strava"})


def hiking_fit(n=4, hours=2.0, seed=1):
    """A fit to synthetic trail runs whose grades sweep evenly over ±40 %, run at 3 m/s within ±10 % and hiked at
    0.7 m/s up and 0.9 m/s down past that; and its sessions."""
    rng = np.random.default_rng(seed)
    sessions = []
    for i in range(n):
        t = np.arange(0.0, hours * 3600, 2.0)
        g = 40 * (2 * np.abs((t / 1800 + i / n) % 2 - 1) - 1)
        v = np.where(g > 10, 0.7, np.where(g < -10, 0.9, 3.0))
        s = make_session(t, np.r_[110.0, np.full(len(t) - 1, np.nan)], {"v": v, "g": g}, id=f"h{i}",
                         start=T0 + timedelta(days=2 * i))  # fmt: skip
        s.hr = RUN.predict(TRUE, np.full(len(t), rng.normal(60, 2)), s) + rng.normal(0, 1, len(t))
        sessions.append(s)
    f = fit(RUN, sessions, fix={"d": 0.0, "p_d": 2.5, "tau_w": 700.0})
    f.ensemble = jackknife(f, n_draws=50)
    return f, sessions


def test_slow_hiking_on_steep_grades_counts_toward_the_support(client):
    from mikes_app.jobs.kinds import fit as fit_kind

    f, sessions = hiking_fit()
    d = F.fits_dir(client.root, "me") / FID
    f.save(d)
    w = np.ones(len(sessions))
    fit_kind.Checks(None, None, [], f.ensemble, []).save(d, RUN, sessions, w)
    with np.load(d / "curve.npz") as z:
        g, minutes = z["grade_pct"], z["minutes"]
    assert g[0] <= -37 and g[-1] >= 37 and np.all(minutes > 0)  # 20 min within ±2 % of each grade
    old = grade_curve_table(RUN, f.ensemble, sessions, w)  # moving only above 1 m/s
    assert old["grade_pct"][0] >= -11 and old["grade_pct"][-1] <= 11
    meta = {"id": FID, "sport": "run", "name": "Hiking", "window": {"kind": "single"}, "surface": "trail"}
    (d / "meta.json").write_text(json.dumps(meta))
    c = curve_store.load_curve(client.root, "me", publish(client, surface="trail"))
    assert c.support == (g[0], g[-1]) and np.array_equal(c.minutes[np.isin(c.grade, g)], minutes)
