"""The plan endpoint against core.pacing.plan on Escarpment_Race.gpx, intervals, saved settings, exports."""

import csv
import datetime
import io
import re
import warnings
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core import pacing
from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import read_gpx
from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.server.display import MAX_POINTS
from mikes_app.server.pace import moving_pace, pace_axis
from mikes_app.server.routes_plan import dur_range, paused, with_range
from mikes_app.store import curves as curve_store
from mikes_app.store import routes as route_store
from mikes_app.store.profiles import create_profile

DATA = Path(__file__).parent.parent / "data"
ESC = DATA / "Escarpment_Race.gpx"
TIMED = DATA / "gpx_timed_outback.gpx"
MI = pacing.UNIT_M["mi"]
KM = pacing.UNIT_M["km"]
RANGE = re.compile(r"^\S+( /\S+)? \((\S+)–(\S+)\)$")


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    create_profile(tmp_path, "Alex", pid="alex", units="metric")
    with TestClient(create_app(tmp_path)) as c:
        c.root = tmp_path
        yield c


def add(client, path=ESC, pid="me"):
    return client.post(f"/api/p/{pid}/routes", files={"file": (path.name, path.read_bytes())}).json()["id"]


def plan_of(client, rid, pid="me", status=200, **body):
    r = client.post(f"/api/p/{pid}/routes/{rid}/plan", json=body)
    assert r.status_code == status, r.text
    return r.json()


def core(path=ESC, curve="strava", **kw):
    track, wps = read_gpx(path)
    return pacing.plan(
        track, curve if isinstance(curve, GradeCurve) else GradeCurve.load(curve), pacing.PlanSettings(**kw), wps
    )


def wobbly(k):
    """Draws that tilt the curve, so climbs and descents trade time between draws."""
    g = np.arange(-20.0, 21.0)
    f = 1.0 + 0.035 * g + 0.0015 * g**2
    rng = np.random.default_rng(3)
    draws = f * (1.0 + np.outer(rng.normal(0, 0.03, k), g / 20.0) + rng.normal(0, 0.01, (k, 1)))
    return GradeCurve(grade=g, f=f, draws=draws)


def stored(client, k, pid="me"):
    return curve_store.add_curve(client.root, pid, wobbly(k), f"wobbly {k}", "fitted", "trail")["id"]


def by_key(rows):
    return {m["key"]: m for m in rows}


def arr(x):
    return np.array([np.nan if v is None else v for v in x], dtype=float)


@pytest.mark.parametrize("pid,units,unit,unit_m", [("me", "imperial", "mi", MI), ("alex", "metric", "km", KM)])
def test_matches_core(client, pid, units, unit, unit_m):
    rid = add(client, pid=pid)
    client.put(f"/api/p/{pid}/settings", json={"route_smooth_m": 50})  # smoothing is the profile's
    j = plan_of(client, rid, pid, target={"field": "time", "text": "6:00:00"}, fatigue_pct=4, bias=0.01,
                technical="3-4 20", split_mode="distance-waypoints")  # fmt: skip
    p = core(target=("time", 21600.0), fatigue_per_h=0.04, bias=0.01, split_unit=unit, smoothing_m=50.0,
             technical=((3 * unit_m, 4 * unit_m, 0.2),), split_mode="distance-waypoints")  # fmt: skip
    assert (j["units"], j["dist_unit"], j["ele_unit"]) == (units, unit, "ft" if units == "imperial" else "m")

    m = by_key(j["metrics"])
    for key, attr in (("distance", "distance_m"), ("flat", "flat_m"), ("gain", "gain_m"), ("time", "time_s"),
                      ("pace", "avg_pace_s_per_m"), ("gap", "avg_gap_s_per_m"), ("initial_gap", "initial_gap_s_per_m"),
                      ("final_gap", "final_gap_s_per_m")):  # fmt: skip
        assert m[key]["value"] == getattr(p, attr), key
    assert m["distance"]["str"] == fmt.distance(p.distance_m, units) and m["distance"]["str"].endswith(unit)
    assert m["gain"]["str"] == fmt.elevation(p.gain_m, units)
    assert m["time"]["str"] == "6:00:00"
    assert m["gap"]["str"] == fmt.pace(p.avg_gap_s_per_m, units) and m["gap"]["str"].endswith("/" + unit)
    assert m["final_gap"]["str"] == fmt.pace(p.final_gap_s_per_m, units) != m["initial_gap"]["str"]
    assert m["grades"]["str"] == f"{p.grade_min:+.1f} / {p.grade_max:+.1f} %"

    t = j["targets"]
    assert t["driver"] == "time" and not t["is_default"]
    assert (t["time"]["text"], t["gap"]["text"], t["pace"]["text"]) == (
        "6:00:00",
        fmt.pace(p.avg_gap_s_per_m, units).split()[0],
        fmt.pace(p.avg_pace_s_per_m, units).split()[0],
    )
    assert all(t[k]["interval"] is None for k in ("time", "gap", "pace"))

    tr = j["track"]
    np.testing.assert_array_equal(tr["lat"], p.profile.lat)
    np.testing.assert_array_equal(tr["dist_disp"], p.profile.distance / unit_m)
    ele_k = 1 / fmt.M_PER_FT if units == "imperial" else 1.0
    np.testing.assert_array_equal(tr["ele_disp"], p.profile.elevation * ele_k)

    strips = {s["key"]: s for s in j["strips"]}
    assert list(strips) == ["grade", "effort", "pace", "elapsed", "vspeed", "gap"]
    for key, series in (("grade", p.profile.grade), ("effort", p.factor), ("elapsed", p.elapsed_s / 3600),
                        ("pace", p.pace_s_per_m * (unit_m / 60)), ("gap", p.gap_pace_s_per_m * (unit_m / 60)),
                        ("vspeed", p.vspeed_m_per_s * (3600 * ele_k))):  # fmt: skip
        np.testing.assert_array_equal(strips[key]["x"], p.profile.distance / unit_m)
        np.testing.assert_array_equal(arr(strips[key]["series"][0]["y"]), series)
        assert strips[key]["band"] is None and len(strips[key]["series"]) == 1
    assert strips["pace"]["y"]["log"] and strips["pace"]["y"]["invert"] and len(strips["pace"]["y"]["ticks"]) >= 2

    rows = j["splits"]["rows"]
    assert j["splits"]["title"] == ("Mile splits" if unit == "mi" else "Kilometre splits")
    assert [r["kind"] for r in rows] == [s.kind for s in p.splits]
    for r, s in zip(rows, p.splits):
        assert r["x"] == s.distance_m / unit_m
        assert r["cumulative"] == fmt.duration(s.elapsed_s)
        if s.kind == "passing":
            assert r["label"].startswith(s.name) and r["split"] == r["gain"] == "—"
        else:
            assert r["split"] == fmt.duration(s.duration_s)
            assert r["gain"] == f"{round(s.gain_m * ele_k):,}"
            assert r["pace"] == fmt.pace(s.pace_s_per_m, units).split()[0]
    assert rows[0]["label"] == "1" and rows[-1]["label"] == f"{p.distance_m / unit_m:.2f}"
    assert j["technical_bands"] == [[3.0, 4.0]]
    assert "Strava has no draws, so the plan has no intervals" in j["notes"]["uncertainty"]
    assert j["notes"]["support"].startswith(f"{p.outside_support * 100:.1f} % of the route")
    assert j["levels"] == [] and j["interval_label"] is None


@pytest.mark.parametrize("field,text", [("time", "5:10:20"), ("gap", "15:30"), ("pace", "19:45")])
def test_each_target_drives(client, field, text):
    rid = add(client)
    j = plan_of(client, rid, target={"field": field, "text": text}, fatigue_pct=3)
    if field == "time":
        value = 5 * 3600 + 10 * 60 + 20
    else:
        mm, ss = text.split(":")
        value = (int(mm) * 60 + int(ss)) / MI
    p = core(target=(field, value), fatigue_per_h=0.03)
    t = j["targets"]
    assert t["driver"] == field and t[field]["text"] == text
    assert (
        t["time"]["text"] == f"{round(p.time_s) // 3600}:{round(p.time_s) % 3600 // 60:02d}:{round(p.time_s) % 60:02d}"
    )
    assert t["gap"]["text"] == fmt.pace(p.avg_gap_s_per_m, "imperial").split()[0]
    assert t["pace"]["text"] == fmt.pace(p.avg_pace_s_per_m, "imperial").split()[0]
    assert by_key(j["metrics"])["time"]["value"] == p.time_s
    np.testing.assert_array_equal(arr(j["strips"][3]["series"][0]["y"]), p.elapsed_s / 3600)


def test_default_target(client):
    rid = add(client)
    j = plan_of(client, rid)
    p = core()
    assert j["targets"]["driver"] == "time" and j["targets"]["is_default"]
    assert j["default_target"] == {"field": "time", "text": j["targets"]["time"]["text"]}
    assert by_key(j["metrics"])["time"]["value"] == p.default_time_s == p.time_s


def test_bad_targets(client):
    rid = add(client)
    for field, text, msg in (
        ("time", "6:00", "h:mm:ss"),
        ("gap", "9:75", "m:ss per mi"),
        ("pace", "0:00", "more than zero"),
    ):
        r = client.post(f"/api/p/me/routes/{rid}/plan", json={"target": {"field": field, "text": text}})
        assert r.status_code == 400 and msg in r.json()["error"], r.text
    r = client.post(f"/api/p/me/routes/{rid}/plan", json={"technical": "4-3 10"})
    assert r.status_code == 400 and "end must be after start" in r.json()["error"]
    assert client.post("/api/p/me/routes/nope/plan", json={}).status_code == 404
    assert client.post(f"/api/p/me/routes/{rid}/plan", json={"curve": "nope"}).status_code == 404


def test_intervals_fixed_time(client):
    rid, cid = add(client), stored(client, 200)
    j = plan_of(client, rid, curve=cid, target={"field": "time", "text": "6:00:00"}, split_mode="distance-waypoints")
    assert j["levels"] == [68, 95] and j["level"] == 68 and j["interval_label"] == "grade-adjustment uncertainty only"
    assert "68 % over 200 draws, grade-adjustment uncertainty only" in j["notes"]["uncertainty"]
    t = j["targets"]
    assert t["time"]["interval"] is None and t["pace"]["interval"] is None  # fixed by the target
    assert re.fullmatch(r"\d+:\d\d–\d+:\d\d", t["gap"]["interval"])  # the average GAP that 6:00:00 requires
    el = next(s for s in j["strips"] if s["key"] == "elapsed")
    lo, hi = arr(el["band"]["lo"]), arr(el["band"]["hi"])
    assert el["band"]["level"] == 68 and "grade-adjustment uncertainty only" in el["band"]["label"]
    assert lo[0] == hi[0] == 0.0 and lo[-1] == pytest.approx(hi[-1], abs=1e-9)  # bounds meet at the finish
    assert np.max(hi - lo) > 0.01
    rows = [r for r in j["splits"]["rows"] if r["kind"] == "distance"]
    assert "(" not in rows[-1]["cumulative"]
    assert sum(bool(RANGE.match(r["cumulative"])) for r in rows) >= len(rows) // 2
    assert any(RANGE.match(r["split"]) for r in rows)
    assert "(" in by_key(j["metrics"])["gap"]["str"] and "(" not in by_key(j["metrics"])["time"]["str"]

    # The same numbers as core at the 68 % level.
    p = core(curve=wobbly(200), target=("time", 21600.0), split_mode="distance-waypoints")
    np.testing.assert_array_equal(lo, p.elapsed_lo / 3600)
    s = next(sp for sp in p.splits if sp.kind == "distance" and sp.distance_m > 5 * MI)
    row = next(r for r in rows if r["x"] == s.distance_m / MI)
    assert row["cumulative"] == with_range(fmt.duration(s.elapsed_s), dur_range(s.elapsed_lo, s.elapsed_hi))

    j95 = plan_of(client, rid, curve=cid, target={"field": "time", "text": "6:00:00"}, level=95)
    el95 = next(s for s in j95["strips"] if s["key"] == "elapsed")
    assert el95["band"]["level"] == 95 and np.all(arr(el95["band"]["hi"]) >= hi - 1e-12)


def test_intervals_fixed_gap(client):
    rid, cid = add(client), stored(client, 200)
    j = plan_of(client, rid, curve=cid, target={"field": "gap", "text": "15:00"})
    t = j["targets"]
    assert t["gap"]["interval"] is None
    assert re.fullmatch(r"\d+:\d\d–\d+:\d\d", t["time"]["interval"]) and t["pace"]["interval"]
    finish = j["splits"]["rows"][-1]
    assert RANGE.match(finish["cumulative"])  # the finish time has an interval
    p = core(curve=wobbly(200), target=("gap", 900 / MI))
    assert finish["cumulative"] == fmt.duration_interval(p.time_s, *p.time_ci)
    assert by_key(j["metrics"])["time"]["str"] == fmt.duration_interval(p.time_s, *p.time_ci)
    el = next(s for s in j["strips"] if s["key"] == "elapsed")
    w = arr(el["band"]["hi"]) - arr(el["band"]["lo"])
    assert w[0] == 0 and w[len(w) // 2] < w[-1]


def test_no_draws_no_intervals(client):
    rid = add(client)
    j = plan_of(client, rid, curve="minetti", target={"field": "gap", "text": "15:00"})
    assert all(j["targets"][k]["interval"] is None for k in ("time", "gap", "pace"))
    assert next(s for s in j["strips"] if s["key"] == "elapsed")["band"] is None
    assert not any("(" in r["cumulative"] or "(" in r["split"] for r in j["splits"]["rows"])
    assert "Minetti 2002 has no draws, so the plan has no intervals" in j["notes"]["uncertainty"]


def test_pace_band(client):
    rid, cid = add(client), stored(client, 200)
    body = {"curve": cid, "target": {"field": "time", "text": "6:00:00"}}
    p = core(curve=wobbly(200), target=("time", 21600.0))
    pace = next(s for s in plan_of(client, rid, **body)["strips"] if s["key"] == "pace")
    lo, hi = arr(pace["band"]["lo"]), arr(pace["band"]["hi"])
    np.testing.assert_array_equal(lo, p.pace_lo * (MI / 60))
    np.testing.assert_array_equal(hi, p.pace_hi * (MI / 60))
    assert pace["band"]["level"] == 68 and "grade-adjustment uncertainty only" in pace["band"]["label"]
    assert hi[0] > lo[0] and hi[-1] > lo[-1]  # unlike elapsed time, pace is uncertain at both ends
    lo_r, hi_r = pace["y"]["range"]
    line = arr(pace["series"][0]["y"])
    assert pace["y"]["range"] == pytest.approx(pace_axis([line, lo, hi], "mi")["range"])  # the band counts
    assert np.mean((lo >= lo_r) & (hi <= hi_r)) > 0.99  # which shows all of it but the steepest pitch

    # per-unit steps: each draw's own pace over each unit
    step = next(s for s in plan_of(client, rid, step_averages=True, **body)["strips"] if s["key"] == "pace")
    assert step["series"][0]["step"]
    np.testing.assert_array_equal(arr(step["band"]["lo"]), np.r_[p.step_pace_lo, p.step_pace_lo[-1]] * (MI / 60))
    np.testing.assert_array_equal(arr(step["band"]["hi"]), np.r_[p.step_pace_hi, p.step_pace_hi[-1]] * (MI / 60))

    # no draws, no band
    plain = plan_of(client, rid, curve="minetti", step_averages=True, target=body["target"])
    assert next(s for s in plain["strips"] if s["key"] == "pace")["band"] is None


def test_95_refused_with_30_draws(client):
    rid, cid = add(client), stored(client, 30)
    j = plan_of(client, rid, curve=cid)
    assert j["levels"] == [68] and "95 % needs at least 200 draws" in j["notes"]["uncertainty"]
    r = client.post(f"/api/p/me/routes/{rid}/plan", json={"curve": cid, "level": 95})
    assert r.status_code == 400
    assert (
        "95 % intervals need at least 200 grade-adjustment draws" in r.json()["error"] and "has 30" in r.json()["error"]
    )


def test_technical_sections_and_reverse(client):
    rid = add(client)
    D = route_store.get_route(client.root, "me", rid)["distance_m"]
    base = {"target": {"field": "time", "text": "6:00:00"}}
    fwd = plan_of(client, rid, technical="3-4.5 25", **base)
    p = core(target=("time", 21600.0), technical=((3 * MI, 4.5 * MI, 0.25),))
    assert by_key(fwd["metrics"])["flat"]["value"] == p.flat_m
    assert fwd["settings"]["technical"] == "3-4.5 25"  # as typed when nothing moved it

    # Reversing: the sections stay on the same terrain and the text is rewritten for the new direction.
    rev = plan_of(
        client, rid, technical="3-4.5 25", technical_unit="mi", technical_reversed=False, reverse=True, **base
    )
    pr = core(target=("time", 21600.0), technical=((3 * MI, 4.5 * MI, 0.25),), reverse=True)
    assert by_key(rev["metrics"])["flat"]["value"] == pytest.approx(pr.flat_m, rel=1e-12)
    a, b = (D - 4.5 * MI) / MI, (D - 3 * MI) / MI
    assert rev["settings"]["technical"] == f"{a:.2f}-{b:.2f} 25" and rev["settings"]["technical_reversed"] is True
    assert rev["technical_bands"][0] == pytest.approx([a, b], abs=1e-9)
    np.testing.assert_array_equal(rev["track"]["lat"], pr.profile.lat)
    assert rev["has_times"] is False

    # Units: the text follows a change of units.
    km = plan_of(
        client, rid, technical="3-4.5 25", technical_unit="mi", technical_reversed=False, units="metric", **base
    )
    assert km["settings"]["technical"] == f"{3 * MI / 1000:.2f}-{4.5 * MI / 1000:.2f} 25"
    assert km["dist_unit"] == "km" and by_key(km["metrics"])["distance"]["str"].endswith(" km")


def test_split_modes(client):
    rid = add(client)
    names = [w.name for w in read_gpx(ESC)[1]]
    for mode in ("distance", "distance-waypoints", "waypoints"):
        j = plan_of(client, rid, split_mode=mode, target={"field": "time", "text": "6:00:00"})
        p = core(split_mode=mode, target=("time", 21600.0))
        rows = j["splits"]["rows"]
        assert [r["kind"] for r in rows] == [s.kind for s in p.splits], mode
        if mode == "waypoints":
            assert j["splits"]["title"] == "Waypoint splits" and j["splits"]["columns"][0]["title"] == "Waypoint"
            assert any(r["label"].split(" (")[0] in names for r in rows)
        elif mode == "distance":
            assert all(r["kind"] == "distance" for r in rows)


def test_steps_and_overlay(client):
    rid = add(client, TIMED)
    j = plan_of(client, rid, step_averages=True, overlay=True, target={"field": "time", "text": "1:00:00"})
    p = core(TIMED, target=("time", 3600.0))
    assert j["has_times"]
    s = {x["key"]: x for x in j["strips"]}
    np.testing.assert_array_equal(s["pace"]["x"], p.steps.edges_m / MI)
    np.testing.assert_array_equal(
        arr(s["pace"]["series"][0]["y"]), np.r_[p.steps.pace_s_per_m, p.steps.pace_s_per_m[-1]] * (MI / 60)
    )
    assert s["pace"]["series"][0]["step"] and s["pace"]["series"][1]["label"] == "Actual (GPX)"
    np.testing.assert_array_equal(
        arr(s["vspeed"]["series"][1]["y"])[:-1], p.overlay.step_vspeed_m_per_s * (3600 / fmt.M_PER_FT)
    )
    # Per point: the plan and the GPX's own times on one x grid.
    j = plan_of(client, rid, overlay=True, target={"field": "time", "text": "1:00:00"})
    el = next(x for x in j["strips"] if x["key"] == "elapsed")
    x, plan_y, actual = np.array(el["x"]), arr(el["series"][0]["y"]), arr(el["series"][1]["y"])
    keep = np.isfinite(plan_y)
    np.testing.assert_array_equal(x[keep], p.profile.distance / MI)
    np.testing.assert_array_equal(actual[np.isfinite(actual)], p.overlay.time_s / 3600)
    assert np.all(np.diff(x) > 0)
    assert len(next(x for x in j["strips"] if x["key"] == "pace")["series"]) == 2


def last_of_ties(px, py):
    """A series' points with one per distance: where it stood still, the last."""
    keep = np.r_[px[1:] > px[:-1], True]
    return px[keep], py[keep]


def gaps_are_real(xs, ys, px, py):
    """Where the joined series (xs, ys) has no value, the series' own points (px, py) have none either: before or
    after them, or between two of them of which one is missing."""
    j = np.searchsorted(px, xs, side="right") - 1
    k = np.minimum(j + 1, len(px) - 1)
    exact = (j >= 0) & (px[np.maximum(j, 0)] == xs)
    outside = (j < 0) | (xs > px[-1])
    real = outside | np.where(
        exact, ~np.isfinite(py[np.maximum(j, 0)]), ~np.isfinite(py[np.maximum(j, 0)]) | ~np.isfinite(py[k])
    )
    return np.all(real[~np.isfinite(ys)])


def test_every_series_has_a_value_wherever_it_covers_the_route(client):
    """The plan and the recording are on different distance grids; at a grid point of one, the other's value is
    there too (as its line is drawn), so the cursor reads both. Only real gaps stay empty."""
    rid = add(client, TIMED)
    j = plan_of(client, rid, overlay=True, target={"field": "time", "text": "1:00:00"}, curve=stored(client, 60))
    p = core(TIMED, curve=wobbly(60), target=("time", 3600.0))
    vs_k = 3600 / fmt.M_PER_FT

    ov, x, gx = p.overlay, p.profile.distance / MI, p.overlay.grid_distance_m / MI

    def recorded(s_per_m):  # broken where stopped: in the pause, or within standing-still noise
        return np.where(paused(ov), np.nan, moving_pace(s_per_m * (MI / 60), "mi"))

    own = {
        "pace": ((x, p.pace_s_per_m * (MI / 60)), last_of_ties(gx, recorded(ov.pace_s_per_m))),
        "vspeed": ((x, p.vspeed_m_per_s * vs_k), last_of_ties(gx, ov.vspeed_m_per_s * vs_k)),
        "gap": ((x, p.gap_pace_s_per_m * (MI / 60)), last_of_ties(gx, recorded(ov.gap_pace_s_per_m))),
        "elapsed": ((x, p.elapsed_s / 3600), (ov.distance_m / MI, ov.time_s / 3600)),
    }
    strips = {s["key"]: s for s in j["strips"]}
    for key, series in own.items():
        st = strips[key]
        xs = np.array(st["x"])
        assert len(xs) <= MAX_POINTS
        for (px, py), out in zip(series, st["series"], strict=True):
            ys = arr(out["y"])
            assert gaps_are_real(xs, ys, px, py), (key, out["label"], int(np.sum(~np.isfinite(ys))))
            at = np.isin(xs, px)  # the series' own points keep their own values
            np.testing.assert_array_equal(ys[at], py[np.searchsorted(px, xs[at])])
        actual = arr(st["series"][1]["y"])
        assert np.isfinite(actual).mean() > 0.95, key  # the recording covers the route, with a pause
    band = strips["pace"]["band"]
    assert np.all(np.isfinite(arr(band["lo"]))) and np.all(np.isfinite(arr(band["hi"])))
    el = strips["elapsed"]["band"]
    assert np.all(np.isfinite(arr(el["lo"])))
    # Between two of its points a series follows the line drawn between them: straight in log pace on the log axis.
    xs, ys = np.array(strips["pace"]["x"]), arr(strips["pace"]["series"][1]["y"])
    (gx, gy) = own["pace"][1]
    i = np.flatnonzero(~np.isin(xs, gx) & np.isfinite(ys))[len(xs) // 4]
    lo = np.searchsorted(gx, xs[i]) - 1
    w = (xs[i] - gx[lo]) / (gx[lo + 1] - gx[lo])
    assert ys[i] == pytest.approx(np.exp(np.log(gy[lo]) + w * (np.log(gy[lo + 1]) - np.log(gy[lo]))), rel=1e-12)


def test_segment_and_colours(client):
    rid = add(client)
    j = plan_of(client, rid, range=[4.5, 3.0], colour="grade", target={"field": "time", "text": "6:00:00"})
    seg = j["segment"]
    assert seg["technical_range"] == "3.00-4.50" and seg["x0"] == 3.0
    rows = {r["label"]: r["value"] for r in seg["rows"]}
    p = core(target=("time", 21600.0))
    t0, t1 = np.interp([3 * MI, 4.5 * MI], p.profile.distance, p.elapsed_s)
    assert rows["Stretch"] == "3.00–4.50 mi" and rows["Planned time"] == fmt.duration(t1 - t0)
    assert rows["Arrive at end"] == fmt.duration(t1)
    mc = j["map_colour"]
    assert len(mc["scalar"]) == len(p.profile.grade) and mc["stops"][0] == [-20, "#000080"]
    pace = plan_of(client, rid, colour="pace")["map_colour"]
    v = [s[0] for s in pace["stops"]]
    assert v == sorted(v) and len(pace["legend"]) == len(v) and pace["legend"][0]["label"].count(":") == 1
    assert plan_of(client, rid)["map_colour"] is None and plan_of(client, rid)["segment"] is None
    cid = stored(client, 200)
    seg = plan_of(client, rid, curve=cid, range=[3, 4.5], target={"field": "gap", "text": "15:00"})["segment"]
    assert RANGE.match({r["label"]: r["value"] for r in seg["rows"]}["Arrive at end"])


def test_saved_settings(client):
    rid = add(client)
    url = f"/api/p/me/routes/{rid}/plan/settings"
    assert client.get(url).json() == {"settings": None}
    j = plan_of(client, rid, target={"field": "gap", "text": "15:00"}, fatigue_pct=2, technical="1-2 10", reverse=True,
                technical_reversed=False, split_mode="waypoints", colour="pace")  # fmt: skip
    saved = client.put(url, json=j["settings"]).json()["settings"]
    assert client.get(url).json()["settings"] == saved == j["settings"]
    assert saved["target"] == {"field": "gap", "text": "15:00"} and saved["technical_reversed"] is True
    again = plan_of(client, rid, **saved)
    assert again["metrics"] == j["metrics"] and again["settings"] == saved
    assert client.put(url, json={"level": 50}).status_code == 422
    assert client.get(f"/api/p/alex/routes/{rid}/plan/settings").status_code == 404


@pytest.mark.filterwarnings("ignore:datetime.datetime.utcfromtimestamp:DeprecationWarning")
def test_course_file(client):
    fitparse = pytest.importorskip("fitparse")
    rid = add(client)
    body = {"target": {"field": "gap", "text": "14:30"}, "reverse": True}
    r = client.post(f"/api/p/me/routes/{rid}/course.fit", json=body)
    assert r.status_code == 200 and r.headers["content-type"] == "application/vnd.ant.fit"
    assert "Escarpment" in r.headers["content-disposition"] and ".fit" in r.headers["content-disposition"]
    fit = fitparse.FitFile(io.BytesIO(r.content), check_crc=True)
    rec = [m.get_values() for m in fit.get_messages("record")]
    total = by_key(plan_of(client, rid, **body)["metrics"])["time"]["value"]
    assert (rec[-1]["timestamp"] - rec[0]["timestamp"]).total_seconds() == round(total)
    p = core(target=("gap", 870 / MI), reverse=True)
    assert total == p.time_s
    assert rec[0]["position_lat"] == round(p.profile.lat[0] * 2**31 / 180)


def test_plan_gpx(client):
    rid = add(client)
    r = client.post(f"/api/p/me/routes/{rid}/plan.gpx", json={"target": {"field": "time", "text": "6:00:00"}})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/gpx+xml")
    track, wps = read_gpx(r.content)
    p = core(target=("time", 21600.0))
    np.testing.assert_array_equal(track.lat, p.profile.lat)
    np.testing.assert_allclose(track.time - track.time[0], p.elapsed_s, atol=1e-5)
    assert len(wps) == 7 and datetime.datetime.fromtimestamp(track.time[0]).year >= 2026
    # the stored elevation, unsmoothed, so the file is smoothed once when imported
    np.testing.assert_array_equal(track.ele, pacing.build_profile(read_gpx(ESC)[0], smoothing_m=0).elevation)


def fit_records(content):
    with warnings.catch_warnings():  # fitparse's own utcfromtimestamp deprecation, once per record
        warnings.simplefilter("ignore", DeprecationWarning)
        fit = pytest.importorskip("fitparse").FitFile(io.BytesIO(content))
        return [m.get_values() for m in fit.get_messages("record")]


def fit_duration(content):
    rec = fit_records(content)
    return (rec[-1]["timestamp"] - rec[0]["timestamp"]).total_seconds()


def test_exports_without_a_body_use_the_saved_settings(client):
    rid = add(client)
    url = f"/api/p/me/routes/{rid}"
    default = core()
    # nothing saved: the defaults, as an empty body gives
    r = client.get(url + "/course.fit")
    assert r.status_code == 200 and r.headers["content-type"] == "application/vnd.ant.fit"
    assert "Escarpment%20Race%20Route.fit" in r.headers["content-disposition"]
    assert (
        fit_duration(r.content)
        == round(default.time_s)
        == fit_duration(client.post(url + "/course.fit", json={}).content)
    )

    saved = {"target": {"field": "time", "text": "6:00:00"}, "reverse": True}
    assert client.put(url + "/plan/settings", json=saved).status_code == 200
    assert fit_duration(client.get(url + "/course.fit").content) == 6 * 3600
    r = client.get(url + "/plan.gpx")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/gpx+xml")
    assert "Escarpment%20Race%20Route%20plan.gpx" in r.headers["content-disposition"]
    track, _ = read_gpx(r.content)
    p = core(target=("time", 21600.0), reverse=True)
    np.testing.assert_array_equal(track.lat, p.profile.lat)  # the saved direction
    np.testing.assert_allclose(track.time - track.time[0], p.elapsed_s, atol=1e-5)

    # a posted body still wins, and an empty one still means the defaults
    body = {"target": {"field": "time", "text": "4:00:00"}}
    assert fit_duration(client.post(url + "/course.fit", json=body).content) == 4 * 3600
    assert fit_duration(client.post(url + "/course.fit", json={}).content) == round(default.time_s)
    track, _ = read_gpx(client.post(url + "/plan.gpx", json=body).content)
    assert track.time[-1] - track.time[0] == pytest.approx(4 * 3600, abs=1e-3)


def test_exports_without_a_body_fall_back_from_stale_settings(client):
    rid = add(client)
    url = f"/api/p/me/routes/{rid}"
    stale = {"curve": "20000101-000000-000000", "target": {"field": "time", "text": "7:00:00"}}
    assert client.put(url + "/plan/settings", json=stale).status_code == 200
    assert plan_of(client, rid, status=404, **stale)  # what the panel then replaces with the defaults
    assert fit_duration(client.get(url + "/course.fit").content) == round(core().time_s)
    assert client.get("/api/p/me/routes/nope/course.fit").status_code == 404


def test_searched_route_exports_as_searched(client):
    track, _ = read_gpx(ESC)
    meta = route_store.add_route(client.root, "me", ESC.read_bytes(), source="finder",
                                 metadata={"search": {"curves": {"road": "strava", "trail": "minetti"}}})  # fmt: skip
    rid = meta["id"]
    road = np.arange(len(track.lat)) % 400 < 150
    route_store.save_searched(
        client.root, "me", rid, track.lat, track.lon, track.ele + 3.0 * np.sin(np.arange(len(track.lat))), road
    )
    route_store.save_plan(client.root, "me", rid, route_store.LAST_PLAN,
                          {"as_searched": True, "target": {"field": "gap", "text": "12:30"}, "units": "imperial"})  # fmt: skip
    url = f"/api/p/me/routes/{rid}"
    gap = {"field": "gap", "text": "12:30"}
    searched = by_key(plan_of(client, rid, as_searched=True, target=gap)["metrics"])["time"]["value"]
    ordinary = by_key(plan_of(client, rid, target=gap)["metrics"])["time"]["value"]
    assert abs(searched - ordinary) > 60
    assert fit_duration(client.get(url + "/course.fit").content) == round(searched)
    t, _ = read_gpx(client.get(url + "/plan.gpx").content)
    assert t.time[-1] - t.time[0] == pytest.approx(searched, abs=1e-3)
    # both carry the GPX's elevation, not the search's
    raw = pacing.build_profile(track, smoothing_m=0)
    np.testing.assert_array_equal(t.ele, raw.elevation)
    rec = fit_records(client.get(url + "/course.fit").content)
    at = np.interp([r["distance"] for r in rec], raw.distance, raw.elevation)
    np.testing.assert_allclose([r["altitude"] for r in rec], at, atol=0.11)  # 0.2 m steps


def test_route_detail_display_units_and_info(client):
    rid = add(client, pid="alex")
    d = client.get(f"/api/p/alex/routes/{rid}").json()
    tr = d["track"]
    assert (tr["dist_unit"], tr["ele_unit"], d["info"]) == ("km", "m", [])
    np.testing.assert_array_equal(tr["dist_disp"], np.array(tr["dist_m"]) / 1000.0)
    np.testing.assert_array_equal(tr["ele_disp"], tr["ele_m"])
    info = [{"label": "Shape", "value": "loop"}, {"label": "Gain vs bound", "value": "1,234 / 1,300 ft"}]
    r = route_store.add_route(client.root, "me", ESC.read_bytes(), source="finder", metadata={"info": info})
    d = client.get(f"/api/p/me/routes/{r['id']}").json()
    assert d["info"] == info and d["track"]["dist_unit"] == "mi"
    np.testing.assert_array_equal(d["track"]["ele_disp"], np.array(d["track"]["ele_m"]) / fmt.M_PER_FT)


def test_split_gap_sort_values_and_csv(client):
    rid = add(client)
    target = {"field": "time", "text": "6:00:00"}
    j = plan_of(client, rid, target=target)
    p = core(target=("time", 21600.0))
    rows = j["splits"]["rows"]
    assert [c["key"] for c in j["splits"]["columns"]] == ["label", "gain", "split", "pace", "gap", "cumulative"]
    np.testing.assert_allclose([r["num"]["split"] for r in rows], [s.duration_s for s in p.splits])
    np.testing.assert_allclose([r["num"]["cumulative"] for r in rows], [s.elapsed_s for s in p.splits])
    np.testing.assert_allclose([r["num"]["label"] for r in rows], [s.distance_m / MI for s in p.splits])
    # An even effort: every split at the plan's average GAP, their flat-equivalent lengths adding up to the route's.
    np.testing.assert_allclose([r["num"]["gap"] for r in rows], p.avg_gap_s_per_m, rtol=1e-9)
    assert sum(s.flat_m for s in p.splits) == pytest.approx(p.flat_m)
    assert {r["gap"] for r in rows} == {by_key(j["metrics"])["gap"]["str"].split(" ")[0]}

    r = client.post(f"/api/p/me/routes/{rid}/splits.csv", json={"target": target})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "Escarpment%20Race%20Route%20splits.csv" in r.headers["content-disposition"]
    table = list(csv.reader(io.StringIO(r.text)))
    assert table[0] == ["Mile", "Distance (mi)", "Gain (ft)", "Split", "Pace (/mi)", "GAP (/mi)", "Cumulative"]
    assert len(table) == len(p.splits) + 1
    assert table[1][:2] == ["1", "1.00"] and table[-1][-1] == "6:00:00"
    seconds = lambda t: sum(int(x) * k for x, k in zip(t.split(":"), (3600, 60, 1), strict=True))
    assert sum(seconds(row[3]) for row in table[1:]) == pytest.approx(21600, abs=len(p.splits) / 2)  # whole seconds

    banded = client.post(
        f"/api/p/me/routes/{rid}/splits.csv", json={"target": target, "curve": stored(client, 200), "level": 95}
    )
    head = next(csv.reader(io.StringIO(banded.text)))
    assert head[4:6] == ["Split low (95 %)", "Split high (95 %)"]
    assert head[-2:] == ["Cumulative low (95 %)", "Cumulative high (95 %)"]


def test_bias_moves_gap_not_flat(client):
    """The up/down bias shifts time between climbs and descents: the GAP strip and split GAPs show it, while the
    flat-equivalent distance, average GAP and Effort strip stay in the unbiased model."""
    rid = add(client)
    target = {"field": "time", "text": "6:00:00"}
    j0, j1 = (plan_of(client, rid, target=target, bias=b, technical="3-4 20") for b in (0.0, 0.02))
    m0, m1 = by_key(j0["metrics"]), by_key(j1["metrics"])
    for key in ("time", "flat", "gap", "initial_gap", "final_gap", "pace"):
        assert m1[key] == m0[key], key
    assert "bias" in m1["flat"]["tip"] and "fatigue trend" in m1["initial_gap"]["tip"]
    assert j1["targets"]["gap"] == j0["targets"]["gap"]

    tech = ((3 * MI, 4 * MI, 0.2),)
    p0, p1 = (core(target=("time", 21600.0), bias=b, technical=tech) for b in (0.0, 0.02))
    s0, s1 = ({s["key"]: s for s in j["strips"]} for j in (j0, j1))
    assert s1["effort"] == s0["effort"]
    np.testing.assert_array_equal(arr(s1["effort"]["series"][0]["y"]), p0.factor)
    np.testing.assert_array_equal(arr(s1["gap"]["series"][0]["y"]), p1.pace_s_per_m / p0.factor * (MI / 60))
    assert s1["gap"]["series"] != s0["gap"]["series"] and s1["pace"]["series"] != s0["pace"]["series"]

    # Split GAP: the split's planned time over its unbiased flat-equivalent length, slower than even effort on
    # the climbing splits and faster on the descending ones.
    rows0, rows1 = j0["splits"]["rows"], j1["splits"]["rows"]
    gap0, gap1 = (np.array([r["num"]["gap"] for r in rows]) for rows in (rows0, rows1))
    np.testing.assert_allclose(gap1, [s1.duration_s / s0.flat_m for s1, s0 in zip(p1.splits, p0.splits)], rtol=1e-12)
    dist, ele = p0.profile.distance, p0.profile.elevation
    ends = np.r_[0.0, [s.distance_m for s in p0.splits]]
    climb = np.diff(np.interp(ends, dist, ele))
    assert (climb > 50).sum() >= 3 and (climb < -50).sum() >= 3
    assert np.all(np.sign(gap1 - gap0)[np.abs(climb) > 50] == np.sign(climb)[np.abs(climb) > 50])
    assert np.ptp(gap0) < 1e-9 * gap0.mean() < np.ptp(gap1)

    # Under a GAP target the finish time does not depend on the bias.
    gap_target = {"field": "gap", "text": "15:00"}
    t0, t1 = (by_key(plan_of(client, rid, target=gap_target, bias=b)["metrics"])["time"] for b in (0.0, -0.03))
    assert t1 == t0


def test_recorded_times_join_the_splits(client):
    rid = add(client, TIMED)
    plain = plan_of(client, rid)
    assert "actual" not in plain["splits"]["rows"][0]
    j = plan_of(client, rid, overlay=True)
    p = core(TIMED)
    ov = p.overlay
    assert [c["key"] for c in j["splits"]["columns"]][-4:] == ["actual", "diff", "actual_gap", "actual_cumulative"]
    num = [r["num"] for r in j["splits"]["rows"]]
    np.testing.assert_allclose(
        [n["actual_cumulative"] for n in num], np.interp([s.distance_m for s in p.splits], ov.distance_m, ov.time_s)
    )
    assert sum(n["actual"] for n in num) == pytest.approx(ov.time_s[-1])
    np.testing.assert_allclose([n["diff"] for n in num], [n["actual"] - n["split"] for n in num])
    np.testing.assert_allclose(
        [n["actual_gap"] for n in num], [n["actual"] / s.flat_m for n, s in zip(num, p.splits, strict=True)]
    )
    assert "actual_tap" not in [c["key"] for c in j["splits"]["columns"]]  # no Tap: no recorded TAP
    head = next(csv.reader(io.StringIO(client.post(f"/api/p/me/routes/{rid}/splits.csv", json={"overlay": True}).text)))
    assert head[-4:] == ["Actual split", "Actual - plan", "Actual GAP (/mi)", "Actual cumulative"]
    # A route without times has nothing to compare.
    untimed = plan_of(client, add(client), overlay=True)
    assert "actual" not in untimed["splits"]["rows"][0] and untimed["recorded"] is None


def test_the_note_names_the_targets_source(client):
    esc, timed = add(client), add(client, TIMED)
    world = "Default: twice the world-record time for the route's flat-equivalent distance"
    assert plan_of(client, esc)["targets"]["note"] == f"Even GAP · {world}"
    assert plan_of(client, timed)["targets"]["note"] == "Even GAP · Default: the GPX's elapsed time (0:43:10)"
    assert plan_of(client, timed, reverse=True)["targets"]["note"] == f"Even GAP · {world}"  # reversed: no times
    for field, text, hold, note in (("time", "1:00:00", "gap", "Even GAP · Typed: total time"),
                                    ("gap", "9:00", "pace", "Even pace · Typed: average GAP"),
                                    ("pace", "12:00", "gap", "Even GAP · Typed: average pace")):  # fmt: skip
        t = plan_of(client, timed, target={"field": field, "text": text}, hold=hold)["targets"]
        assert t["note"] == note and not t["is_default"]


def recorded_rows(j):
    return {r["key"]: r for r in j["recorded"]["rows"]}


def test_as_recorded(client):
    """The GPX's own elapsed and moving figures, whatever the target and hold; without a Tap, no TAP, saying why."""
    rid = add(client, TIMED)
    j = plan_of(client, rid)
    p = core(TIMED)
    r = p.overlay.recorded
    rows = recorded_rows(j)
    assert [c["key"] for c in j["recorded"]["columns"]] == ["time", "pace", "gap", "tap"] and list(rows) == [
        "elapsed", "moving"]  # fmt: skip
    for key, t in (("elapsed", r.elapsed_s), ("moving", r.moving_s)):
        pace, gap, _ = r.averages(key == "moving")
        assert rows[key]["time"] == {"value": t, "str": fmt.duration(t), "tip": None}
        assert rows[key]["pace"]["value"] == pace and rows[key]["gap"]["str"] == fmt.pace(gap, "imperial")
        tap = rows[key]["tap"]
        assert tap["value"] is None and tap["str"] == "—" and "there is no run fit yet" in tap["tip"]
    assert rows["elapsed"]["time"]["value"] == p.overlay.time_s[-1] - p.overlay.time_s[0] == 2590
    assert rows["moving"]["time"]["value"] < 2590 - 60  # the fixture's pause
    # The default target is the recorded time, so the plan's averages are the recording's elapsed ones.
    m = by_key(j["metrics"])
    assert {k: rows["elapsed"][k]["value"] for k in ("time", "pace", "gap")} == {
        k: m[k]["value"] for k in ("time", "pace", "gap")}  # fmt: skip
    assert "actual_time" not in m and "actual_gap" not in m  # moved into the group
    assert j["recorded"]["caption"] == "From the GPX's timestamps. GAP by Strava; no TAP: there is no run fit yet."
    assert "0.2 m/s (134:07 /mi)" in rows["moving"]["tip"] and "technical sections" in j["recorded"]["tip"]
    # nothing the plan sets changes it, nor does showing the recording on the plots
    other = plan_of(client, rid, target={"field": "time", "text": "2:00:00"}, hold="pace", fatigue_pct=5, bias=0.02,
                    overlay=True)  # fmt: skip
    assert other["recorded"] == j["recorded"]
    # but the terrain does: a technical section lengthens the flat-equivalent distance, so the same time is a faster GAP
    tech = recorded_rows(plan_of(client, rid, technical="0.5-1 30"))
    assert tech["moving"]["time"] == rows["moving"]["time"] and tech["moving"]["gap"]["value"] < rows["moving"]["gap"][
        "value"]  # fmt: skip
    assert plan_of(client, add(client))["recorded"] is None


def test_recorded_tap(client, monkeypatch):
    """With a Tap, the group's TAP and each split's recorded TAP, as core counts them; trail everywhere on a trail
    grade adjustment."""
    from mikes_app.server import routes_plan

    tap = pacing.Tap(offset=6.0, k=12.0, slow=12.0, p_d=2.5)
    monkeypatch.setattr(routes_plan, "tap_source", lambda root, pid, fid=None: (tap, None))
    rid, cid = add(client, TIMED), stored(client, 60)
    j = plan_of(client, rid, curve=cid, overlay=True, step_averages=True)
    track, wps = read_gpx(TIMED)
    p = pacing.plan(
        track, wobbly(60), pacing.PlanSettings(), wps, tap=pacing.Tap(6.0, 12.0, 12.0, 2.5, surface="trail")
    )
    ov, r = p.overlay, p.overlay.recorded
    rows = recorded_rows(j)
    for key in ("elapsed", "moving"):
        _, gap, tap_pace = r.averages(key == "moving")
        assert rows[key]["tap"]["value"] == tap_pace < gap and rows[key]["tap"]["tip"] is None
    assert j["recorded"]["caption"] == "From the GPX's timestamps. GAP by wobbly 60; TAP by the model."

    cols = [c["key"] for c in j["splits"]["columns"]]
    assert cols[-5:] == ["actual", "diff", "actual_gap", "actual_tap", "actual_cumulative"]
    num = [row["num"] for row in j["splits"]["rows"]]
    tap_len = np.diff(np.interp([s.distance_m for s in p.splits], ov.distance_m, ov.tap_m), prepend=0.0)
    np.testing.assert_allclose([n["actual_tap"] for n in num], [n["actual"] for n in num] / tap_len, rtol=1e-12)
    assert all(n["actual_tap"] < n["actual_gap"] for n in num)  # trail: faster in TAP than in GAP
    assert j["splits"]["rows"][0]["actual_tap"] == fmt.pace(num[0]["actual_tap"], "imperial").split()[0]
    gap = next(s for s in j["strips"] if s["key"] == "gap")
    assert [s["label"] for s in gap["series"]] == ["Plan", "Actual (GPX)", "Actual TAP (GPX)"]
    step_tap = np.r_[ov.step_tap_pace_s_per_m, ov.step_tap_pace_s_per_m[-1]]
    np.testing.assert_array_equal(arr(gap["series"][2]["y"]), moving_pace(step_tap * (MI / 60), "mi"))
    head = next(csv.reader(io.StringIO(client.post(f"/api/p/me/routes/{rid}/splits.csv",
                                                   json={"overlay": True, "curve": cid}).text)))  # fmt: skip
    assert head[-3:] == ["Actual GAP (/mi)", "Actual TAP (/mi)", "Actual cumulative"]
    # per point, there is no recorded TAP to draw
    gap = next(s for s in plan_of(client, rid, curve=cid, overlay=True)["strips"] if s["key"] == "gap")
    assert len(gap["series"]) == 2


# ---------------------------------------------------------------- what the plan holds even


@pytest.mark.parametrize("field,text", [("time", "5:10:20"), ("gap", "15:30"), ("pace", "19:45")])
def test_holding_pace(client, field, text):
    rid = add(client)
    j = plan_of(client, rid, target={"field": field, "text": text}, hold="pace", fatigue_pct=3, bias=0.02,
                technical="3-4 20")  # fmt: skip
    value = 5 * 3600 + 10 * 60 + 20 if field == "time" else (int(text[:2]) * 60 + int(text[3:])) / MI
    p = core(target=(field, value), hold="pace", fatigue_per_h=0.03, bias=0.02, technical=((3 * MI, 4 * MI, 0.2),))
    unbiased = core(target=(field, value), hold="pace", fatigue_per_h=0.03, technical=p.technical_m)
    assert np.array_equal(p.elapsed_s, unbiased.elapsed_s)  # the bias has nothing to act on
    m = by_key(j["metrics"])
    assert m["time"]["value"] == p.time_s and m["gap"]["value"] == p.avg_gap_s_per_m
    assert m["initial_pace"]["value"] == p.initial_held_s_per_m and m["final_pace"]["label"] == "Final pace"
    assert "initial_gap" not in m and "average pace" in m["initial_pace"]["tip"]
    np.testing.assert_array_equal(arr(j["strips"][3]["series"][0]["y"]), p.elapsed_s / 3600)
    t = j["targets"]
    assert t["driver"] == field and t["hold"]["value"] == "pace"
    assert "nothing to act on" in t["hold"]["bias_why"] and "there is no run fit yet" in t["hold"]["tap_why"]
    assert j["notes"]["bias"] == "The up/down bias (+0.020) is not used: an even pace shares time by distance alone."
    assert j["settings"]["hold"] == "pace" and j["settings"]["bias"] == 0.02  # kept, for when the hold changes back
    assert plan_of(client, rid, hold="pace")["notes"]["bias"] is None
    assert plan_of(client, rid, bias=0.02)["targets"]["hold"]["bias_why"] is None


def test_holding_tap_without_a_fit_says_why(client):
    rid = add(client)
    r = client.post(f"/api/p/me/routes/{rid}/plan", json={"hold": "tap"})
    assert r.status_code == 400 and r.json()["error"] == "Even TAP is not available: there is no run fit yet."
    assert client.post(f"/api/p/me/routes/{rid}/plan", json={"hold": "hr"}).status_code == 422


def test_settings_from_before_hold_keep_an_even_tap(client):
    """Saved settings without a hold: a TAP target held the TAP even, every other target the GAP."""
    from mikes_app.server.routes_plan import PlanSettingsIn, Target

    rid = add(client)
    url = f"/api/p/me/routes/{rid}/plan/settings"
    for target, hold in (({"field": "tap", "text": "10:00"}, "tap"), ({"field": "gap", "text": "10:00"}, "gap"),
                         (None, "gap")):  # fmt: skip
        route_store.save_plan(client.root, "me", rid, route_store.LAST_PLAN, {"target": target, "fatigue_pct": 1})
        assert client.get(url).json()["settings"]["hold"] == hold
    route_store.save_plan(client.root, "me", rid, route_store.LAST_PLAN,
                          {"target": {"field": "tap", "text": "10:00"}, "hold": "pace"})  # fmt: skip
    assert client.get(url).json()["settings"]["hold"] == "pace"  # an explicit hold stays
    assert PlanSettingsIn(target=Target(field="tap", text="10:00")).hold == "tap"
    assert PlanSettingsIn(target=Target(field="tap", text="10:00"), hold="gap").hold == "gap"
