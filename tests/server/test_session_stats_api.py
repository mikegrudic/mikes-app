"""The activity statistics of the Sessions view, on synthetic recordings whose numbers are known.

The run: flat at 3.0 m/s, a 6 % climb at 2.5 m/s, a 2 min pause, a 4 % descent at 3.5 m/s, flat again; barometer
noise on the altitude; cadence and a heart-rate spike. Its FIT session message carries the climb of the noise-free
profile, as a watch reports one.
"""

import importlib.util
import io
import struct
import warnings
from datetime import timedelta
from pathlib import Path

import fitparse
import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.core.fit_course import FIT_EPOCH_UNIX, _crc, _message
from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import session_stats as SS
from mikes_app.store.efforts import Source
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("fits_fixtures", Path(__file__).with_name("test_fits_api.py"))
ft = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ft)
fx = ft.fx

UINT8, UINT16, UINT32, ENUM = 0x02, 0x84, 0x86, 0x00
PAUSE_AT, PAUSE_S = 1200, 120


def known_run(seed=7):
    """(columns, truth) of the run described above, at 1 s."""
    rng = np.random.default_rng(seed)
    t = np.r_[np.arange(0, PAUSE_AT + 1), np.arange(PAUSE_AT + PAUSE_S, 2521)].astype(float)
    v = np.select([t < 600, t <= PAUSE_AT, t < 1920], [3.0, 2.5, 3.5], 3.0)
    g = np.select([t < 600, t <= PAUSE_AT, t < 1920], [0.0, 6.0, -4.0], 0.0)
    step = np.diff(t, prepend=0.0)
    dd = np.where(step <= 30, v * step, 0.0)  # the watch is paused: no distance across the pause
    d = np.cumsum(dd)
    clean = 100 + np.cumsum(g / 100 * dd)
    alt = clean + rng.normal(0, 0.15, len(t))  # recorded to 0.2 m below
    hr = np.round(120 + 25 * (1 - np.exp(-t / 300)) + 5 * np.sin(t / 50))
    hr[t == 1500] = 178
    cad = np.where(t < 10, 0.0, np.where(t < 1320, 85.0, 88.0))  # per foot, as FIT records running cadence
    up = np.diff(clean)
    cols = {"t": t, "hr": hr, "distance": d, "speed": v, "altitude": alt, "cadence": cad}
    return cols, {"gain": up[up > 0].sum(), "loss": -up[up < 0].sum()}


def fit_bytes(cols, start, sport=1, sub_sport=0, ascent=None, descent=None, laps=()):
    """A FIT activity: file_id, a record per sample (the columns given), a lap message starting at each of
    ``laps`` (s from the start) and a session message."""
    t = cols["t"]
    t0 = int(start.timestamp()) - FIT_EPOCH_UNIX
    body = bytearray()
    d, file_id = _message(0, 0, [(0, ENUM, "B"), (1, UINT16, "H"), (2, UINT16, "H"), (4, UINT32, "I")])
    body += d + file_id(4, 255, 0, t0)
    spec = {  # column -> (field, base type, struct format, scale, offset)
        "hr": (3, UINT8, "B", 1, 0),
        "distance": (5, UINT32, "I", 100, 0),
        "speed": (73, UINT32, "I", 1000, 0),
        "altitude": (78, UINT32, "I", 5, 500),
        "cadence": (4, UINT8, "B", 1, 0),
        "power": (7, UINT16, "H", 1, 0),
    }
    have = [k for k in spec if k in cols]
    d, record = _message(1, 20, [(253, UINT32, "I")] + [spec[k][:3] for k in have])
    body += d
    for i in range(len(t)):
        body += record(t0 + int(t[i]), *(round((cols[k][i] + spec[k][4]) * spec[k][3]) for k in have))
    if laps:
        d, lap = _message(3, 19, [(253, UINT32, "I"), (2, UINT32, "I")])
        body += d
        for a, b in zip(laps, [*laps[1:], int(t[-1])], strict=True):
            body += lap(t0 + b, t0 + a)
    d, session = _message(2, 18, [(253, UINT32, "I"), (2, UINT32, "I"), (5, ENUM, "B"), (6, ENUM, "B"),
                                  (7, UINT32, "I"), (8, UINT32, "I"), (22, UINT16, "H"), (23, UINT16, "H")])  # fmt: skip
    dur = int(t[-1] * 1000)
    body += d + session(t0 + int(t[-1]), t0, sport, sub_sport, dur, dur, ascent or 0xFFFF, descent or 0xFFFF)
    header = struct.pack("<BBHI4s", 14, 0x10, 2100, len(body), b".FIT")
    header += struct.pack("<H", _crc(header))
    out = header + bytes(body)
    return out + struct.pack("<H", _crc(out))


def known_ride():
    t = np.arange(0, 1200, dtype=float)
    w = np.select([t < 600, t < 660], [200.0, 0.0], 300.0)
    w[t == 900] = 600.0
    cad = np.select([t < 600, t < 660], [90.0, 0.0], 95.0)
    hr = np.round(110 + 20 * (1 - np.exp(-t / 200)) + 3 * np.sin(t / 40))
    return {"t": t, "hr": hr, "power": w, "cadence": cad, "speed": np.full(len(t), 8.0), "distance": 8.0 * t}


def hill_repeats(reps=6, seed=3):
    """(columns, lap starts) of 1 min up at +11 % and 1 min down at -11 %, a lap pressed at each turnaround."""
    rng = np.random.default_rng(seed)
    t = np.arange(0, 120 * reps + 1, dtype=float)
    up = (t // 60) % 2 == 0
    v = np.where(up, 2.3, 3.0)
    dd = np.r_[0.0, v[1:]]
    d = np.cumsum(dd)
    alt = 100 + np.cumsum(np.where(up, 0.11, -0.11) * dd) + rng.normal(0, 0.15, len(t))
    hr = np.round(140 + 10 * np.sin(t / 30))
    cols = {"t": t, "hr": hr, "distance": d, "speed": v, "altitude": alt, "cadence": np.full(len(t), 85.0)}
    return cols, tuple(range(0, 120 * reps, 60))


FLAG = (300.0, 430.0)  # 2:10
HR_GLITCH = (900.0, 910.0)  # heart rate no person reaches; detected with AUTO_MARGIN_S on each side
LAPS = (0, 600, PAUSE_AT + PAUSE_S, 1920)  # flat, the climb and the pause, the descent, flat


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    """A profile with three synthetic runs and a run fit of them, three rides and a ride fit, and the known run
    (500, 501 with a stretch flagged, 502 with a heart-rate glitch, 503 with laps), hill repeats with a lap
    at each turnaround (504), and ride (600)."""
    root = tmp_path_factory.mktemp("stats")
    create_profile(root, "Me", pid="me")
    runs = fx.seed_runs(root, "me", 3)
    rides = [(f"{60 + i}_ACTIVITY.fit", fx.synth_ride(i, fx.T0 + timedelta(days=i))) for i in range(3)]
    A.add_files(root, "me", rides)
    run_fid = ft.run_fit(root, ids=runs, n_boot=0, cv=False)
    ride_fid = ft.run_fit(root, sport="ride", ids=["60", "61", "62"], n_boot=0, cv=False)
    cols, truth = known_run()
    data, again = (fit_bytes(cols, fx.T0 + timedelta(days=d), ascent=round(truth["gain"]), descent=round(truth["loss"]))
                   for d in (10, 11))  # fmt: skip
    ride = fit_bytes(known_ride(), fx.T0 + timedelta(days=12), sport=2, sub_sport=58)
    out = A.add_files(root, "me", [("500_ACTIVITY.fit", data), ("501_ACTIVITY.fit", again), ("600_ACTIVITY.fit", ride)])
    assert not out["skipped"]
    A.annotate(root, "me", "501", bad=[{"from": FLAG[0], "to": FLAG[1], "reason": "strap"}])
    glitch = dict(cols, hr=cols["hr"].copy())
    glitch["hr"][(cols["t"] >= HR_GLITCH[0]) & (cols["t"] < HR_GLITCH[1])] = 252.0
    lapped = fit_bytes(cols, fx.T0 + timedelta(days=14), laps=LAPS)
    reps, rep_laps = hill_repeats()
    out = A.add_files(root, "me", [("502_ACTIVITY.fit", fit_bytes(glitch, fx.T0 + timedelta(days=13))),
                                   ("503_ACTIVITY.fit", lapped),
                                   ("504_ACTIVITY.fit", fit_bytes(reps, fx.T0 + timedelta(days=15), laps=rep_laps))])  # fmt: skip
    assert not out["skipped"]
    with TestClient(create_app(root)) as c:
        yield {"root": root, "c": c, "run_fid": run_fid, "ride_fid": ride_fid, "cols": cols, "truth": truth,
               "fit": data}  # fmt: skip


def stats(lib, aid, fid):
    r = lib["c"].get(f"/api/p/me/fits/{fid}/sessions/{aid}/stats")
    assert r.status_code == 200, r.text
    j = r.json()
    return j, j["values"], {x["label"]: x for x in j["rows"]}


def moving_pairs(t, flagged=None):
    """Steps between consecutive records that count as moving: at most 30 s, neither end flagged."""
    ok = np.diff(t) <= 30
    if flagged is not None:
        out = (t >= flagged[0]) & (t <= flagged[1])
        ok &= ~out[:-1] & ~out[1:]
    return ok


def test_run_statistics_match_the_recording(lib):
    j, v, rows = stats(lib, "500", lib["run_fid"])
    c = lib["cols"]
    t = c["t"]
    ok = moving_pairs(t)
    step = np.diff(t)
    moving = step[ok].sum()
    dist = np.diff(c["distance"])[ok].sum()
    assert moving == 2400 and v["moving_s"] == pytest.approx(moving)
    assert v["elapsed_s"] == pytest.approx(t[-1]) == 2520
    assert v["distance_m"] == pytest.approx(dist, abs=0.05) and dist == pytest.approx(600 * (3 + 2.5 + 3.5 + 3), abs=5)
    assert 1 / v["speed"] == pytest.approx(moving / dist, rel=1e-4)
    assert v["hr_avg"] == pytest.approx((c["hr"][:-1] * step)[ok].sum() / moving, abs=1e-6)
    assert v["hr_max"] == 178
    assert v["cadence"] == pytest.approx(2 * (c["cadence"][:-1] * step)[ok & (c["cadence"][:-1] > 0)].sum()
                                         / step[ok & (c["cadence"][:-1] > 0)].sum())  # fmt: skip
    assert v["excluded_s"] == 0 and j["note"] is None
    # the climb through 0.15 m of noise, against the noise-free profile and the FIT file's own session message
    truth = lib["truth"]
    assert v["gain_m"] == pytest.approx(truth["gain"], abs=1.5) and v["loss_m"] == pytest.approx(truth["loss"], abs=1.5)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)  # fitparse's utcfromtimestamp
        (sess,) = list(fitparse.FitFile(io.BytesIO(lib["fit"])).get_messages("session"))
    assert abs(v["gain_m"] - sess.get_value("total_ascent")) <= 2
    assert abs(v["loss_m"] - sess.get_value("total_descent")) <= 2
    # the display
    assert list(rows) == ["Distance", "Moving time", "Elapsed time", "Avg pace", "Avg GAP", "Gain / loss",
                          "HR avg / max", "HR source", "Avg cadence", "Surface"]  # fmt: skip
    assert rows["Distance"]["value"] == fmt.distance(dist, "imperial")
    assert rows["Moving time"]["value"] == "40:00" and rows["Elapsed time"]["value"] == "42:00"
    assert rows["Avg pace"]["value"] == fmt.pace(moving / dist, "imperial")
    assert rows["HR avg / max"]["value"].endswith(" / 178 bpm") and rows["Avg cadence"]["value"].endswith(" spm")
    assert rows["Surface"]["value"] == "road" and "30 s" in rows["Moving time"]["tip"]
    assert rows["HR source"]["value"] == fmt.MISSING and "not recorded" in rows["HR source"]["tip"]


def test_gap_is_the_time_average_of_best_efforts_effort(lib):
    _, v, rows = stats(lib, "500", lib["run_fid"])
    src = Source(lib["root"], "me", lib["run_fid"])
    s = src.session("500")
    x = s.channels["v"] * src.factor(src.fit.theta, s.channels["g"])
    step = np.diff(s.t)
    ok = step <= 30
    assert v["gap_speed"] == pytest.approx((x[:-1] * step)[ok].sum() / step[ok].sum(), rel=1e-9)
    assert v["gap_speed"] > v["speed"]  # more climbing than descending, the climb slower
    assert rows["Avg GAP"]["value"] == fmt.pace(1 / v["gap_speed"], "imperial")
    assert src.meta["name"] in rows["Avg GAP"]["tip"].splitlines()[-1]


def test_a_flagged_stretch_is_left_out_and_noted(lib):
    j, v, _ = stats(lib, "501", lib["run_fid"])
    c = lib["cols"]
    t = c["t"]
    ok = moving_pairs(t, FLAG)
    step = np.diff(t)
    assert v["moving_s"] == pytest.approx(step[ok].sum()) and step[ok].sum() == 2400 - 132
    assert v["distance_m"] == pytest.approx(np.diff(c["distance"])[ok].sum(), abs=0.05)
    assert v["hr_avg"] == pytest.approx((c["hr"][:-1] * step)[ok].sum() / step[ok].sum(), abs=1e-6)
    assert v["elapsed_s"] == 2520 and v["excluded_s"] == pytest.approx(130)
    assert j["note"] == "Excludes 2:10 flagged as bad data."


def test_a_heart_rate_glitch_is_left_out_of_the_heart_rate_only(lib):
    """A stretch detected for heart rate alone: distance, times, pace, GAP, climb and cadence keep it."""
    j, v, _ = stats(lib, "502", lib["run_fid"])
    _, clean, _ = stats(lib, "500", lib["run_fid"])
    for k in ("moving_s", "distance_m", "speed", "gap_speed", "gain_m", "loss_m", "cadence"):
        assert v[k] == pytest.approx(clean[k], rel=1e-12), k
    c = lib["cols"]
    t = c["t"]
    lo, hi = HR_GLITCH[0] - A.AUTO_MARGIN_S, HR_GLITCH[1] - 1 + A.AUTO_MARGIN_S
    ok = moving_pairs(t, (lo, hi))
    step = np.diff(t)
    assert v["hr_avg"] == pytest.approx((c["hr"][:-1] * step)[ok].sum() / step[ok].sum(), abs=1e-6)
    assert v["hr_max"] == 178
    assert v["excluded_s"] == 0 and v["hr_excluded_s"] == pytest.approx(hi - lo)
    assert j["note"] == f"Heart rate also excludes {fmt.duration(hi - lo)} found bad for heart rate alone."


def test_laps_split_the_activity(lib):
    """Each lap's numbers on the records from its start to the next lap's: distances and times add up to the
    activity's, and the known profile's grades, climb and heart rate come out lap by lap."""
    j, v, _ = stats(lib, "503", lib["run_fid"])
    laps = v["laps"]
    assert [x["from_s"] for x in laps] == list(LAPS) and laps[-1]["to_s"] == 2520
    assert sum(x["distance_m"] for x in laps) == pytest.approx(v["distance_m"], rel=1e-12)
    assert sum(x["moving_s"] for x in laps) == pytest.approx(v["moving_s"], rel=1e-12)
    assert sum(x["gap_speed"] * x["moving_s"] for x in laps) == pytest.approx(v["gap_speed"] * v["moving_s"], rel=1e-9)
    # a lap holds the step from its last record to the next lap's first, at the next stretch's speed
    assert [x["distance_m"] for x in laps] == pytest.approx([1800, 1500, 2100, 1800], abs=3)
    assert [x["grade_pct"] for x in laps] == pytest.approx([0, 6, -4, 0], abs=0.1)
    assert laps[1]["gain_m"] == pytest.approx(0.06 * 1500, abs=1.5) and laps[2]["loss_m"] == pytest.approx(84, abs=1.5)
    assert laps[1]["speed"] == pytest.approx(2.5, rel=2e-3) and laps[1]["gap_speed"] > laps[1]["speed"]
    c, t = lib["cols"], lib["cols"]["t"]
    step, ok = np.diff(t), moving_pairs(t)
    for x, lo, hi in zip(laps, LAPS, [*LAPS[1:], np.inf], strict=True):
        m = ok & (t[:-1] >= lo) & (t[:-1] < hi)
        assert x["hr_avg"] == pytest.approx((c["hr"][:-1] * step)[m].sum() / step[m].sum(), abs=1e-6)
    # the table: units in the headings, a row per lap
    tab = j["laps"]
    assert [x["label"] for x in tab["columns"]] == ["Lap", "Time", "Dist", "Pace", "GAP", "Grade", "HR", "Gain"]
    assert [x["unit"] for x in tab["columns"]][2:] == ["mi", "/mi", "/mi", "%", "bpm", "ft"]
    row = tab["rows"][1]
    assert row["cells"][:3] == ["2", fmt.duration(laps[1]["moving_s"]), f"{laps[1]['distance_m'] / fmt.M_PER_MI:.2f}"]
    assert (
        row["cells"][5] == f"{laps[1]['grade_pct']:+.1f}"
        and row["cells"][7] == f"{round(laps[1]['gain_m'] / fmt.M_PER_FT):,}"
    )
    assert (row["from_min"], row["to_min"]) == (10, 22)
    # each row's colour by its GAP: the slowest lap at the dark end of the ramp, the fastest at the light
    g = [x["gap_speed"] for x in laps]
    colors = [r["color"] for r in tab["rows"]]
    assert colors[int(np.argmin(g))] == "#0d0887" and colors[int(np.argmax(g))] == "#da5a6a"
    assert len(set(colors)) == 4
    # without lap messages, no table
    j, v, _ = stats(lib, "500", lib["run_fid"])
    assert v["laps"] == [] and j["laps"] is None


def test_gap_fits_the_grade_within_each_lap(lib):
    """In one lap the grade is hrmodel's; with laps, a lap on one steady grade gets that grade's factor throughout,
    where a window reaching across its ends would blend in the flat, the pause and the descent beside it."""
    root, fid = lib["root"], lib["run_fid"]
    src = Source(root, "me", fid)
    s = src.session("500")
    _, cols = SS.S.decode_cached(A.raw_path(root, "me", "500"), A.session_cache(root, "me"))
    dist, alt = SS.track(cols, len(s.t))
    assert np.array_equal(SS.lap_grade(dist, alt, s.t, [0.0], s.grade_half_m), s.channels["g"])
    _, v, _ = stats(lib, "503", fid)
    th = src.fit.theta

    def f(g):
        return float(np.asarray(src.factor(th, np.array([g])))[0])

    for lap, g in zip(v["laps"][1:3], (6.0, -4.0), strict=True):
        assert lap["gap_speed"] / lap["speed"] == pytest.approx(f(g), rel=3e-3)
    # 1 min repeats: hrmodel's grade, its window across each turnaround, misses by far more
    _, v, _ = stats(lib, "504", fid)
    s4 = src.session("504")
    effort, w = src.effort(s4), SS.weights(s4)
    within, across = [], []
    for k, lap in enumerate(v["laps"]):
        g = 11.0 if k % 2 == 0 else -11.0
        m = (s4.t >= lap["from_s"]) & (s4.t < lap["to_s"])
        within.append(lap["gap_speed"] / lap["speed"] / f(g) - 1)
        across.append(SS.time_mean(effort, w, m) / lap["speed"] / f(g) - 1)
    # within: off by at most the one 1 s step past each turnaround the lap holds
    assert np.max(np.abs(within)) < 0.015 and np.mean(np.abs(within)) < 0.005, within
    assert np.mean(np.abs(across)) > 0.025 and max(across[0::2]) < 0 < min(across[1::2]), across  # climbs too easy


def test_the_share_data_carries_the_laps(lib):
    r = lib["c"].get(f"/api/p/me/fits/{lib['run_fid']}/sessions/503/share")
    assert r.status_code == 200, r.text
    d = r.json()
    assert len(d["laps"]["rows"]) == 4 and d["laps_filename"] == d["filename"][: -len(".png")] + " laps.png"


def test_ride_statistics(lib):
    _, v, rows = stats(lib, "600", lib["ride_fid"])
    c = known_ride()
    w, cad = c["power"][:-1], c["cadence"][:-1]  # each value holds for the second up to the next record
    assert v["moving_s"] == 1199 and v["power_max"] == 600
    assert v["power_avg"] == pytest.approx(w.mean()) and v["work_kj"] == pytest.approx(w.sum() / 1000)
    assert v["cadence"] == pytest.approx(cad[cad > 0].mean())
    assert v["hr_avg"] == pytest.approx(c["hr"][:-1].mean()) and v["hr_max"] == c["hr"].max()
    assert v["distance_m"] == pytest.approx(8 * 1199, abs=0.05)
    assert list(rows) == ["Distance", "Moving time", "Elapsed time", "Power avg / max", "Work", "Avg speed",
                          "HR avg / max", "Avg cadence"]  # fmt: skip
    assert rows["Power avg / max"]["value"] == f"{w.mean():.0f} / 600 W"
    assert rows["Work"]["value"] == f"{w.sum() / 1000:,.0f} kJ" and rows["Avg speed"]["value"] == "17.9 mph"
    # a virtual ride with no distance in its records shows neither distance nor speed
    _, v, rows = stats(lib, "60", lib["ride_fid"])
    assert v["distance_m"] is None and "Distance" not in rows and "Avg speed" not in rows


def test_the_other_sports_fit(lib):
    """A run under a ride fit: no GAP, shown as a dash; a ride under a run fit: its own numbers."""
    _, v, rows = stats(lib, "500", lib["ride_fid"])
    assert v["gap_speed"] is None and rows["Avg GAP"]["value"] == fmt.MISSING and "rides" in rows["Avg GAP"]["tip"]
    assert v["moving_s"] == 2400 and v["gain_m"] == pytest.approx(lib["truth"]["gain"], abs=1.5)
    _, v, _ = stats(lib, "600", lib["run_fid"])
    assert v["power_max"] == 600 and v["gap_speed"] is None
