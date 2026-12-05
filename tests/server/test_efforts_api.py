"""Best efforts under a fit: grade-adjusted pace for runs (with bands from the fit's draws), power for rides, date
ranges and the comparison line, and what flags and exclusions do to the records."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.fit import Fit
from hrmodel.models import quad_f

from mikes_app.core import efforts as E
from mikes_app.core.curves import GradeCurve
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import efforts as SE
from mikes_app.store import fits as F
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)
_spec = importlib.util.spec_from_file_location("model_ui", TESTS / "ui" / "test_model_ui.py")
model_ui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(model_ui)

SPIKE = slice(300, 303)  # records 600-604 s of a 2 s recording


def spiked(t, hr, v):
    v[SPIKE] = 12.0  # a GPS jump: 12 m/s for 6 s
    return hr, v


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    return tmp_path


@pytest.fixture
def client(root):
    with TestClient(create_app(root)) as c:
        yield c


def seed_rides(root, n=4):
    files = [(f"{5000 + i}_ACTIVITY.fit", fx.synth_ride(i, fx.T0 + timedelta(days=2 * i, hours=5))) for i in range(n)]
    ids = [r["id"] for r in A.add_files(root, "me", files)["added"]]
    params = {"sport": "ride", "ids": ids, "slow": False, "n_boot": 0, "compare": False, "cv": False,
              "window": {"kind": "single"}}  # fmt: skip
    from mikes_app.jobs.kinds import fit as fit_kind

    return ids, fit_kind.run(model_ui.Ctx(root, params))["fit_id"]


def efforts(client, fid, **q):
    r = client.get(f"/api/p/me/fits/{fid}/efforts", params=q)
    assert r.status_code == 200, r.text
    return r.json()


def at(out, line, d, key="y"):
    return out["lines"][line][key][out["x"].index(d)]


def brute_best(x_per_s, d):
    return np.convolve(x_per_s, np.ones(d) / d, "valid").max()


def published_curve(root, fid):
    """The fit's grade curve as Publish stores it."""
    with np.load(F.fit_dir(root, "me", fid) / "curve.npz") as z:
        return GradeCurve(grade=z["grade_pct"], f=z["f"])


def test_run_curve_is_speed_times_the_fits_grade_factor(root):
    ids, fid = model_ui.seed(root)
    meta = F.read_meta(root, "me", fid)
    fit = F.load_fit(root, "me", fid)
    aid = ids[1]
    day = SE.local_date(A.get_activity(root, "me", aid))
    _, (line,), skipped = SE.best_efforts(root, "me", fid, [(day, day)])
    assert not skipped and [r["id"] for r in line.rows] == [aid]
    # the session as the fit loads it, with f written out from the fitted a, b, c on the grades the fit covers and
    # the curve it publishes past them
    s = A.load_session(root, "me", aid, F.grade_window(meta["params"]), F.run_speed(meta["params"]))
    a, b, c = fit.theta[5:8]
    g = s.channels["g"]
    published = published_curve(root, fid)
    lo, hi = published.support
    assert (g < lo).any() or (g > hi).any()  # the hills reach past the fitted grades
    inside = (g >= lo) & (g <= hi)
    x = s.channels["v"] * np.where(inside, quad_f(a, b, c, g), published(g))
    per_s = np.repeat(x, 2)[:-1]  # records every 2 s, each held until the next; the last for 1 s
    longest = int(E.DURATIONS[E.DURATIONS <= 1199][-1])  # the run spans 1199 s
    for d in (5, 60, 300, 600, longest):
        j = np.searchsorted(E.DURATIONS, d)
        assert line.env.best[j] == pytest.approx(brute_best(per_s, d), rel=1e-12)
        assert line.env.which[j] == 0
        w = slice(int(line.env.start[j]), int(line.env.start[j]) + d)
        assert per_s[w].mean() == pytest.approx(line.env.best[j], rel=1e-12)
    assert np.isnan(line.env.best[E.DURATIONS > 1199]).all()


def test_runs_over_the_api_with_bands_ranges_and_a_comparison(root, client):
    ids, fid = model_ui.seed(root)
    out = efforts(client, fid)
    assert out["sport"] == "run" and out["title"] == "Best grade-adjusted pace by duration, road runs"
    assert (
        out["x"][0] == 5
        and out["x"][-1] == E.DURATIONS[E.DURATIONS <= 1199][-1]
        and out["y_invert"]
        and out["y_format"]["kind"] == "pace"
    )
    assert [t[1] for t in out["x_ticks"]] == ["5 s", "15 s", "1 min", "5 min"]
    (line,) = out["lines"]
    assert line["label"] == "All (6 road runs)" and line["bands"]
    y = np.array(line["y"], float)
    assert np.all(np.isfinite(y)) and y[-1] > y[0]  # pace in min/mi: slower for longer
    for lv in (68, 95):
        lo, hi = np.array(line[f"lo{lv}"], float), np.array(line[f"hi{lv}"], float)
        assert np.all(lo <= hi)
    # every point names the session and the stretch that set it
    assert all(a in ids for a in line["aid"]) and "into it" in line["notes"][0]
    assert all(lo < hi for lo, hi in zip(line["from_min"], line["to_min"]))
    assert "parameter draws" in out["note"]

    # From and Through, and a second line over dates of its own
    days = [SE.local_date(A.get_activity(root, "me", a)).isoformat() for a in ids]
    out = efforts(client, fid, **{"from": days[2], "through": days[4], "compare": "dates", "cmp_from": days[5]})
    main, cmp = out["lines"]
    assert main["label"] == f"{days[2]} to {days[4]} (3 road runs)" and set(main["aid"]) <= set(ids[2:5])
    assert cmp["label"] == f"From {days[5]} (1 road run)" and set(cmp["aid"]) == {ids[5]}
    out = efforts(client, fid, compare="42")
    assert out["lines"][1]["label"].startswith("Last 6 weeks (")
    for q in ({"from": days[4], "through": days[2]}, {"compare": "soon"}, {"from": "May"}):
        assert client.get(f"/api/p/me/fits/{fid}/efforts", params=q).status_code == 400


def test_draws_equal_to_the_fit_give_a_zero_width_band(root, client):
    _, fid = model_ui.seed(root)
    d = F.fit_dir(root, "me", fid)
    fit = Fit.load(d)
    fit.ensemble.draws = np.tile(fit.theta, (len(fit.ensemble.draws), 1))
    fit.save(d)
    (line,) = efforts(client, fid)["lines"]
    y = np.array(line["y"], float)
    for lv in (68, 95):
        assert np.allclose(line[f"lo{lv}"], y, rtol=1e-12) and np.allclose(line[f"hi{lv}"], y, rtol=1e-12)


def test_a_fit_without_draws_gives_no_band(root, client):
    _, fid = model_ui.seed(root)
    d = F.fit_dir(root, "me", fid)
    fit = Fit.load(d)
    fit.ensemble = None
    fit.save(d)
    out = efforts(client, fid)
    assert not out["lines"][0]["bands"] and "lo68" not in out["lines"][0] and "too few parameter draws" in out["note"]


def test_a_spike_sets_the_record_until_flagged_and_exclusion_leaves_a_session_out(root, client):
    _ids, fid = model_ui.seed(root)
    raw = fx.synth_run(99, fx.T0 + timedelta(days=13), corrupt=spiked)
    (_row,) = A.add_files(root, "me", [("7777_ACTIVITY.fit", raw)])["added"]
    before = efforts(client, fid)
    assert before["lines"][0]["label"] == "All (7 road runs)"
    five = at(before, 0, 5)
    assert at(before, 0, 5, "aid") == "7777" and "10:0" in at(before, 0, 5, "notes")  # set around 600 s
    fast = five * 60  # s per mi
    assert fast < 3.5 * 60  # faster than 3:30 /mi: the spike

    r = client.patch("/api/p/me/activities/7777", json={"bad": [{"from": 596, "to": 610, "reason": "GPS"}]})
    assert r.status_code == 200
    after = efforts(client, fid)
    assert at(after, 0, 5) > 4.0  # back among the real efforts
    assert after["lines"][0]["label"] == "All (7 road runs)"
    # nothing of the session reaches across the flagged stretch
    _, (line,), _ = SE.best_efforts(root, "me", fid, [(None, None)])
    for j, aid in enumerate(line.rows[k]["id"] if k >= 0 else None for k in line.env.which):
        if aid == "7777":
            a, b = line.env.start[j], line.env.start[j] + E.DURATIONS[j]
            assert b <= 596 or a > 610

    # excluded: out of the curve and the count
    best = at(after, 0, 60, "aid")
    client.patch(f"/api/p/me/activities/{best}", json={"exclude": True, "reason": "test"})
    out = efforts(client, fid)
    assert out["lines"][0]["label"] == "All (6 road runs)" and best not in out["lines"][0]["aid"]
    assert at(out, 0, 60) >= at(after, 0, 60)  # pace: no faster without it


def test_rides_power_with_the_constant_work_curve(root, client):
    _ids, fid = seed_rides(root)
    out = efforts(client, fid)
    assert out["sport"] == "ride" and out["title"] == "Best power by duration" and not out["y_invert"]
    assert out["x"][0] == 1 and out["y_format"]["unit"] == "W"
    (line,) = out["lines"]
    assert line["label"] == "All (4 rides)" and not line["bands"] and "lo68" not in line
    # the rides hold their power for whole minutes, so the 1 s and 60 s bests agree
    p = np.array(line["y"], float)
    assert at(out, 0, 1) == pytest.approx(at(out, 0, 60)) and at(out, 0, 600) < at(out, 0, 60)
    # the reference curve P = W / t, W the geometric mean of P t over the grid, and work against duration
    d = np.array(out["x"], float)
    work = np.exp(np.mean(np.log(p * d)))
    assert np.allclose(out["reference"]["y"], work / d) and out["reference"]["work_kj"] == pytest.approx(work / 1e3)
    assert np.allclose(out["work"]["lines"][0], p * d / 1e3)
    assert f"{work / 1e3:.0f} kJ" in out["reference"]["label"]
    # rides do not depend on the fit: the cache is the profile's
    assert (root / "profiles/me/cache/efforts_ride.npz").is_file()


def test_curves_are_cached_per_session_and_flags_invalidate(root, monkeypatch):
    ids, fid = model_ui.seed(root)
    SE.best_efforts(root, "me", fid, [(None, None)])
    assert (F.fit_dir(root, "me", fid) / "efforts.npz").is_file()
    loaded = []
    real = SE.Source.session
    monkeypatch.setattr(SE.Source, "session", lambda self, aid: loaded.append(aid) or real(self, aid))
    monkeypatch.setattr(SE, "draw_envelopes", lambda *a: None)
    SE.best_efforts(root, "me", fid, [(None, None)])
    assert loaded == []
    A.annotate(root, "me", ids[0], bad=[{"from": 100, "to": 200}])
    SE.best_efforts(root, "me", fid, [(None, None)])
    assert loaded == [ids[0]]


# --- the monotone curve and the tables ------------------------------------------------------------------------


def test_runs_monotone_line_and_race_table(root, client):
    ids, fid = model_ui.seed(root)
    out = efforts(client, fid)
    (line,) = out["lines"]
    mono, obs = np.array(line["y"], float), np.array(line["observed"]["y"], float)
    assert np.all(np.diff(mono) >= -1e-12) and np.all(mono <= obs + 1e-12)  # pace: never faster for longer
    assert np.any(mono < obs - 1e-6)  # the synthetic hills leave bumps to fill
    # an inherited point says how long its effort was held, and opens that stretch
    k = int(np.argmax(obs - mono))
    assert line["notes"][k].startswith("held ") and line["to_min"][k] - line["from_min"][k] > out["x"][k] / 60

    t = out["table"]
    assert t["title"] == "Grade-adjusted distance covered, from the monotone curve" and "not race results" in t["note"]
    assert [c["title"] for c in t["columns"]] == ["Distance", "Time", "Pace (/mi)", "Time, 68 %", "Set by"]
    rows = {r["name"]: r for r in t["rows"]}
    assert list(rows)[:4] == ["400 m", "800 m", "1500 m", "1 mile"] and list(rows)[-1] == "100 miles"
    # the 20 min runs cover a mile but not 5 km
    mile, five = rows["1 mile"], rows["5 km"]
    assert mile["aid"] in ids and mile["time_s"] < 1199
    assert five["time_s"] is None and five["set"] == "not yet covered" and five["time"] == "—" and five["aid"] is None
    # time from the monotone curve: speed x time reaches the distance there; pace is time over distance
    d = np.array(out["x"], float)
    v = 1609.344 / (mono * 60)  # m/s
    tc, _ = E.cover_times(v, 1609.344, d)
    assert mile["time_s"] == pytest.approx(float(tc), rel=1e-9)
    assert mile["pace"] == mile["time"]  # a mile's pace per mile is its time
    lo, hi = (int(x) * 60 + int(y) for x, y in (p.split(":") for p in mile["interval"].split("–")))
    assert lo <= round(mile["time_s"]) <= hi + 1


def test_identical_draws_give_a_zero_width_time_interval(root, client):
    _, fid = model_ui.seed(root)
    d = F.fit_dir(root, "me", fid)
    fit = Fit.load(d)
    fit.ensemble.draws = np.tile(fit.theta, (len(fit.ensemble.draws), 1))
    fit.save(d)
    rows = [r for r in efforts(client, fid)["table"]["rows"] if r["time_s"]]
    assert rows and all(r["lo_s"] == pytest.approx(r["time_s"], rel=1e-12) for r in rows)
    assert all(r["hi_s"] == pytest.approx(r["time_s"], rel=1e-12) for r in rows)


def test_comparison_columns_and_csv(root, client):
    ids, fid = model_ui.seed(root)
    days = [SE.local_date(A.get_activity(root, "me", a)).isoformat() for a in ids]
    q = {"compare": "dates", "cmp_from": days[4]}
    t = efforts(client, fid, **q)["table"]
    assert [c["title"] for c in t["columns"]][-2:] == [f"Time, From {days[4]}", f"Pace, From {days[4]}"]
    mile = next(r for r in t["rows"] if r["name"] == "1 mile")
    assert mile["cmp_s"] >= mile["time_s"] - 1e-9  # two of six runs: no faster than all of them
    r = client.get(f"/api/p/me/fits/{fid}/efforts.csv", params=q)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "best%20efforts%20road%20runs.csv" in r.headers["content-disposition"]
    lines = r.text.splitlines()
    assert lines[0] == ("Distance,Distance (m),Time,Pace (/mi),Time 68 % low,Time 68 % high,Set on,From,To,Held for,"
                        f'"Time, From {days[4]}","Pace, From {days[4]}"')  # fmt: skip
    cells = next(x for x in lines if x.startswith("1 mile,")).split(",")
    assert cells[1] == "1609.34" and cells[2] == mile["time"] and cells[3] == mile["pace"]
    assert cells[-2:] == [mile["cmp_time"], mile["cmp_pace"]]
    assert lines[-1].startswith("100 miles,160934") and lines[-1].count(",,") >= 3  # not covered: empty cells
    assert client.get(f"/api/p/me/fits/{fid}/efforts.csv", params={"from": "2030-01-01"}).status_code == 400


def test_rides_table_and_csv(root, client):
    _, fid = seed_rides(root)
    out = efforts(client, fid, compare="dates", cmp_from=fx.T0.date().isoformat())
    t = out["table"]
    assert t["title"] == "Best power at standard durations, from the monotone curve"
    names = [r["name"] for r in t["rows"]]
    assert names == ["5 s", "15 s", "1 min", "5 min", "20 min", "1 h"]  # none longer: the rides last under 20 min
    for r in t["rows"]:
        if r["duration_s"] >= 1200:
            assert r["power_w"] is None and r["set"] == "not yet covered" and r["cmp_power"] == "—"
            continue
        assert r["power_w"] == pytest.approx(at(out, 0, r["duration_s"])) and r["aid"]
        assert r["cmp_power"] == r["power"]  # the comparison range holds every ride
    csv = client.get(f"/api/p/me/fits/{fid}/efforts.csv").text.splitlines()
    assert csv[0] == "Duration,Duration (s),Power (W),Set on,From,To,Held for"
    assert csv[3].startswith("1 min,60,") and len(csv) == 7


# --- road, trail or all runs ----------------------------------------------------------------------------------


def fast_stretch(t, hr, v):
    v[200:400] = 5.5  # 400 s at 5.5 m/s: faster than any of the road runs
    return hr, v


def add_trail_runs(root):
    """Two trail runs, the first with a stretch faster than any road run; returns their ids."""
    files = [
        (f"{8000 + k}_ACTIVITY.fit",
         fx.synth_run(50 + k, fx.T0 + timedelta(days=1 + 2 * k), sub_sport="trail",
                      corrupt=fast_stretch if k == 0 else None))
        for k in range(2)
    ]  # fmt: skip
    return [r["id"] for r in A.add_files(root, "me", files)["added"]]


def test_surface_selects_the_runs_and_everything_follows(root, client, monkeypatch):
    ids, fid = model_ui.seed(root)
    trail = add_trail_runs(root)
    assert [A.get_activity(root, "me", a)["surface"] for a in trail] == ["trail", "trail"]
    out = {s: efforts(client, fid, surface=s) for s in ("road", "trail", "all")}
    assert efforts(client, fid)["surface"] == "road"  # the fit's own surface by default
    labels = {s: o["lines"][0]["label"] for s, o in out.items()}
    assert labels == {"road": "All (6 road runs)", "trail": "All (2 trail runs)", "all": "All (8 runs)"}
    assert out["trail"]["title"].endswith(", trail runs") and out["all"]["title"].endswith(", all runs")
    # the trail record sets the curve and the mile under Trail and All, not under Road
    for s in ("trail", "all"):
        assert at(out[s], 0, 300, "aid") == trail[0]
        assert next(r for r in out[s]["table"]["rows"] if r["name"] == "1 mile")["aid"] == trail[0]
    assert set(out["road"]["lines"][0]["aid"]) <= set(ids)
    assert next(r for r in out["road"]["table"]["rows"] if r["name"] == "1 mile")["aid"] in ids
    assert at(out["all"], 0, 300) < at(out["road"], 0, 300)  # faster pace with the trail runs in
    # and the comparison line too
    cmp = efforts(client, fid, surface="road", compare="dates", cmp_from="2026-09-01")["lines"][1]
    assert cmp["label"] == "From 2026-09-01 (6 road runs)"
    # the CSV says what it holds
    for s in ("road", "trail", "all"):
        r = client.get(f"/api/p/me/fits/{fid}/efforts.csv", params={"surface": s})
        assert f"best%20efforts%20{s}%20runs.csv" in r.headers["content-disposition"]
    mile = next(x for x in client.get(f"/api/p/me/fits/{fid}/efforts.csv", params={"surface": "trail"}).text
                .splitlines() if x.startswith("1 mile,"))  # fmt: skip
    assert mile.split(",")[2] == next(r for r in out["trail"]["table"]["rows"] if r["name"] == "1 mile")["time"]
    assert client.get(f"/api/p/me/fits/{fid}/efforts", params={"surface": "gravel"}).status_code == 400

    # switching only selects sessions: every curve comes from the cache
    loaded = []
    real = SE.Source.session
    monkeypatch.setattr(SE.Source, "session", lambda self, aid: loaded.append(aid) or real(self, aid))
    monkeypatch.setattr(SE, "draw_envelopes", lambda *a: None)
    for s in ("road", "trail", "all"):
        SE.best_efforts(root, "me", fid, [(None, None)], s)
    assert loaded == []


def test_default_surface_follows_the_fit(root, client):
    from mikes_app.jobs.kinds import fit as fit_kind

    ids, road_fid = model_ui.seed(root)
    trail = add_trail_runs(root)
    common = {"slow": False, "n_boot": 0, "compare": False, "cv": False, "window": {"kind": "single"}}
    trail_fid = fit_kind.run(model_ui.Ctx(root, {**common, "ids": trail, "surface": "trail"}))["fit_id"]
    both_fid = fit_kind.run(model_ui.Ctx(root, {**common, "ids": ids[:3] + trail, "surface": "both"}))["fit_id"]
    assert efforts(client, road_fid)["surface"] == "road"
    assert efforts(client, trail_fid)["surface"] == "trail"
    out = efforts(client, both_fid)
    assert out["surface"] == "all" and out["lines"][0]["label"] == "All (8 runs)"
    assert [k for k, _ in out["surfaces"]] == ["road", "trail", "all"]
    _, ride_fid = seed_rides(root)
    ride = efforts(client, ride_fid, surface="trail")  # rides have no surface
    assert ride["surface"] is None and ride["surfaces"] is None and ride["lines"][0]["label"] == "All (4 rides)"


# --- flags against the record windows, on the session's own clock ----------------------------------------------


def paused_run_with_fast_stretch():
    """FIT bytes of a 20 min flat run, 2 s records, with a 62 s pause at 5 min and 100 s at 5.5 m/s after it."""
    t = np.r_[np.arange(0.0, 300.0, 2.0), np.arange(362.0, 1200.0, 2.0)]
    v = np.full(len(t), 3.0)
    v[(t >= 600) & (t < 700)] = 5.5
    return fx.activity_fit(t, np.full(len(t), 140.0), start=fx.T0 + timedelta(days=15), speed=v,
                           altitude=np.full(len(t), 300.0))  # fmt: skip


def seconds(clock: str) -> float:
    parts = [int(x) for x in clock.split(":")]
    return float(sum(p * 60**k for k, p in enumerate(reversed(parts))))


def test_a_flag_made_at_the_times_shown_removes_the_record(root, client):
    """The times a record is shown at (tooltip, table, zoom) are the session's clock, which a flag uses, also
    after a pause: flagging exactly them takes the record away."""
    _, fid = model_ui.seed(root)
    (row,) = A.add_files(root, "me", [("9100_ACTIVITY.fit", paused_run_with_fast_stretch())])["added"]
    out = efforts(client, fid)
    assert at(out, 0, 60, "aid") == row["id"]
    note = at(out, 0, 60, "notes")
    a, b = (seconds(x) for x in note.split(", ")[1].split(" into")[0].split("–"))
    assert 600 <= a and b <= 700  # the planted stretch, on the clock that counts the pause
    lo, hi = at(out, 0, 60, "from_min") * 60, at(out, 0, 60, "to_min") * 60
    assert lo <= a and hi >= b  # the click-through zoom shows it
    assert client.patch(f"/api/p/me/activities/{row['id']}", json={"bad": [{"from": a, "to": b}]}).status_code == 200
    after = efforts(client, fid)
    w_aid, w_note = at(after, 0, 60, "aid"), at(after, 0, 60, "notes")
    if w_aid == row["id"]:  # what is left of the stretch is shorter than a minute on either side of the flag
        s, e = (seconds(x) for x in w_note.split(", ")[1].split(" into")[0].split("–"))
        assert e <= a or s >= b
    assert at(after, 0, 60) > at(out, 0, 60)  # slower than the flagged record


# --- the grade factor past the fitted grades ---------------------------------------------------------------------


def test_factor_is_the_fits_on_its_grades_and_the_published_curves_past_them(root):
    _, fid = model_ui.seed(root)
    src = SE.Source(root, "me", fid)
    published = published_curve(root, fid)
    lo, hi = published.support
    g = np.linspace(-120, 120, 961)
    inside = (g >= lo) & (g <= hi)
    for th in (src.fit.theta, *src.fit.ensemble.draws[:5]):
        f = src.factor(th, g)
        assert np.allclose(f[inside], src.model.grade_factor(th, g[inside]), rtol=1e-12)
        ends = src.model.grade_factor(th, np.array([lo, hi]))
        table = GradeCurve(grade=np.array([lo, hi]), f=ends)  # past its ends a curve depends on its end values only
        assert np.allclose(f[~inside], table(g[~inside]), rtol=1e-12)
    assert np.allclose(src.factor(src.fit.theta, g)[~inside], published(g[~inside]), rtol=1e-9)


def test_a_steep_hike_is_not_a_record_by_the_bare_quadratic(root, client):
    """A walk up a 40 % hill on a run under a fit made on gentle grades: its grade-adjusted pace is the walking
    speed times the published curve there, not times the fit's quadratic carried that far."""
    _, fid = model_ui.seed(root)
    t = np.arange(0.0, 1200.0)
    v = np.full(len(t), 3.0)
    climb = (t >= 100) & (t < 280)
    v[climb] = 1.2
    alt = 300.0 + np.cumsum(np.where(climb, 0.40 * v, 0.0))
    raw = fx.activity_fit(t, np.full(len(t), 140.0), start=fx.T0 + timedelta(days=16), speed=v, altitude=alt)
    (row,) = A.add_files(root, "me", [("9300_ACTIVITY.fit", raw)])["added"]
    src = SE.Source(root, "me", fid)
    published = published_curve(root, fid)
    s = A.load_session(root, "me", row["id"], F.grade_window(src.params), F.run_speed(src.params))
    lo, hi = published.support
    g = s.channels["g"]
    f = np.where((g >= lo) & (g <= hi), src.model.grade_factor(src.fit.theta, g), published(g))
    per_s = s.channels["v"] * f
    day = SE.local_date(A.get_activity(root, "me", row["id"]))
    _, (line,), _ = SE.best_efforts(root, "me", fid, [(day, day)])
    j = int(np.searchsorted(E.DURATIONS, 120))
    assert line.env.best[j] == pytest.approx(brute_best(per_s, 120), rel=1e-9)
    bare = s.channels["v"] * src.model.grade_factor(src.fit.theta, g)
    assert brute_best(bare, 120) > 1.15 * line.env.best[j]  # what the quadratic made of the climb
