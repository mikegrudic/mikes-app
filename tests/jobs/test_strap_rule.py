"""The heart-rate source of runs (chest strap, wrist, mixed) and the strap-only fit rule, on synthetic runs whose
files record the source the way Garmin's do. The wrist runs carry a planted distortion that tracks speed, as a
wrist sensor locked onto cadence would."""

import importlib.util
import json
import time
from datetime import timedelta
from pathlib import Path
from unittest import mock

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import efforts as E
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

UNTIL = "2026-09-30"
FAST = {"slow": False, "n_boot": 0, "cv": False, "workers": 1, "compare": False}
STRAP, WRIST, MIXED, UNKNOWN = "strap", "wrist", "mixed", "unknown"
# (id, day, source): six strap runs, three wrist runs, one mixed and one whose file does not say
LIBRARY = [("100", 0, STRAP), ("101", 1, WRIST), ("102", 2, STRAP), ("103", 3, WRIST), ("104", 4, STRAP),
           ("105", 5, MIXED), ("106", 6, STRAP), ("107", 7, WRIST), ("108", 8, STRAP), ("109", 9, UNKNOWN),
           ("110", 10, STRAP)]  # fmt: skip
FRAC = {STRAP: 1.0, WRIST: 0.0, MIXED: 0.5, UNKNOWN: None}


def wrist_lock(t, hr, v):
    """A wrist reading that overshoots with speed."""
    return hr + 12.0 * (v - 2.9), v


class Ctx:
    def __init__(self, root, params):
        self.data_root, self.pid, self.params = root, "me", params
        self.job_dir = root / "profiles" / "me" / "jobs" / f"j{time.monotonic_ns()}"
        self.job_dir.mkdir(parents=True)

    def emit(self, event):
        json.dumps(event, default=lambda x: x.tolist())

    def should_stop(self):
        return False

    def log(self, msg):
        pass


def run_fit(root, **params):
    return fit_kind.run(Ctx(root, {**FAST, "window": {"kind": "single", "until": UNTIL}, **params}))["fit_id"]


def ids_of(*sources):
    return [a for a, _, s in LIBRARY if s in sources]


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    root = tmp_path_factory.mktemp("strap")
    create_profile(root, "Me", pid="me")
    files = []
    for k, (aid, day, src) in enumerate(LIBRARY):
        bad = wrist_lock if src in (WRIST, MIXED) else None
        data = fx.synth_run(k, fx.T0 + timedelta(days=day), h=100 + k % 3, corrupt=bad, strap_frac=FRAC[src])
        files.append((f"{aid}_ACTIVITY.fit", data))
    files.append(("200_ACTIVITY.fit", fx.synth_ride(0, fx.T0 + timedelta(days=1))))
    files.append(("201_ACTIVITY.fit", fx.synth_ride(1, fx.T0 + timedelta(days=3))))
    assert not A.add_files(root, "me", files)["skipped"]
    return root


# --- classes and the library --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "frac, cls",
    [(1.0, "strap"), (A.STRAP_MIN, "strap"), (np.nextafter(A.STRAP_MIN, 0), "mixed"), (0.5, "mixed"),
     (np.nextafter(A.WRIST_MAX, 1), "mixed"), (A.WRIST_MAX, "wrist"), (0.0, "wrist"), (None, None)],
)  # fmt: skip
def test_class_bounds(frac, cls):
    assert A.hr_source({"fit_sport": "running", "strap_frac": frac}) == cls
    assert A.hr_source({"fit_sport": "cycling", "strap_frac": frac}) is None  # rides: never classed


def test_rows_carry_the_source(lib):
    rows = {r["id"]: r for r in A.list_activities(lib, "me")}
    for aid, _, src in LIBRARY:
        assert rows[aid]["strap_frac"] == FRAC[src]
        assert rows[aid]["hr_source"] == (None if src == UNKNOWN else src)
    # the synthetic rides, like a trainer app's, record no source
    assert rows["200"]["strap_frac"] is None and rows["200"]["hr_source"] is None


def test_library_column_and_tooltip(lib):
    with TestClient(create_app(lib)) as c:
        rows = {r["id"]: r for r in c.get("/api/p/me/activities").json()["activities"]}
    shown = {
        aid: (rows[aid]["hr_source_str"], rows[aid]["hr_source_tip"]) for aid in ("100", "101", "105", "109", "200")
    }
    assert shown == {
        "100": ("strap", "Chest strap on 100 % of heart-rate records."),
        "101": ("wrist", "Chest strap on 0 % of heart-rate records."),
        "105": ("mixed", "Chest strap on 50 % of heart-rate records."),
        "109": (fmt.MISSING, "Heart-rate source not recorded in the file."),
        "200": (fmt.MISSING, "Heart-rate source: not used for rides."),
    }


def test_old_index_rows_gain_the_source_from_the_decode_cache(lib):
    """Rows indexed before the source existed are rebuilt from the decode caches, without reading a FIT file."""
    ip = A.cache_dir(lib, "me") / "activities.json"
    index = read_json(ip)
    for e in index["files"].values():
        e["row"].pop("strap_frac")
    write_json(ip, {**index, "version": 1})
    with mock.patch("hrmodel.sessions.decode", side_effect=AssertionError("decoded a FIT file")):
        rows = {r["id"]: r for r in A.list_activities(lib, "me")}
    assert rows["100"]["hr_source"] == "strap" and rows["101"]["hr_source"] == "wrist"
    assert read_json(ip)["version"] == A.INDEX_VERSION


def test_strap_fraction_of_a_partly_recorded_strap(tmp_path):
    p = tmp_path / "1_ACTIVITY.fit"
    p.write_bytes(fx.synth_run(0, fx.T0, strap_frac=0.96))
    (row,) = A.summarize([p], tmp_path / "cache")
    assert row["strap_frac"] == pytest.approx(0.96, abs=0.002)


# --- the rule -------------------------------------------------------------------------------------------------


def test_requests(lib):
    assert F.normalize({})["strap_only"] is False and F.normalize({}, None, True)["strap_only"] is True
    assert F.normalize({"strap_only": True})["strap_only"] is True
    assert F.normalize({"sport": "ride", "strap_only": True})["strap_only"] is False  # rides: never applied
    assert F.normalize({"strap_only": True, "ids": ["101"]})["strap_only"] is False  # ticked: no selection rules
    for bad in ("yes", 1, None):
        with pytest.raises(ValueError, match="strap_only"):
            F.normalize({"strap_only": bad})
    with TestClient(create_app(lib)) as c:
        r = c.post("/api/p/me/jobs", json={"kind": "fit", "params": {"strap_only": "yes"}})
        assert r.status_code == 400 and "strap_only" in r.text
        r = c.post("/api/p/me/jobs", json={"kind": "rolling_fit", "params": {"strap_only": 1}})
        assert r.status_code == 400
        # 6 strap runs of 11 that a fit could draw on (the rides do not count)
        assert c.get("/api/p/me/fit-defaults").json() == {
            "strap_only": True,
            "strap_note": "On by default: 6 of 11 runs have chest-strap heart rate, at least 50 %.",
        }


def under_fit(root, fid):
    """(k, mean RMS over the strap runs, {id: status}) of a stored fit."""
    perf = {p["id"]: p for p in F.performance(root, "me", fid)}
    rms = float(np.mean([perf[a]["rms"] for a in ids_of(STRAP)]))
    return F.load_fit(root, "me", fid).theta[0], rms, {a: perf[a]["in_fit"] for a in perf}


def test_strap_only_fit_leaves_out_wrist_and_mixed_runs(lib, capsys):
    off = run_fit(lib, strap_only=False)
    on = run_fit(lib, strap_only=True)
    assert F.load_fit(lib, "me", off).session_ids == ids_of(STRAP, WRIST, MIXED, UNKNOWN)
    assert F.load_fit(lib, "me", on).session_ids == ids_of(STRAP)
    meta = F.read_meta(lib, "me", on)
    assert meta["params"]["strap_only"] is True and meta["strap_left_out"] == ids_of(WRIST, MIXED, UNKNOWN)
    assert F.read_meta(lib, "me", off)["strap_left_out"] == []
    # the runs left out are still listed, scored out-of-sample
    k_off, rms_off, st_off = under_fit(lib, off)
    k_on, rms_on, st_on = under_fit(lib, on)
    assert all(st_off[a] for a, *_ in LIBRARY)
    assert {a for a, i in st_on.items() if not i} == set(ids_of(WRIST, MIXED, UNKNOWN))
    with capsys.disabled():
        print(f"\nplanted wrist distortion; true k = {fx.RUN_THETA[0]:g}\n"
              f"  rule off: {len(st_off)} runs fitted, k = {k_off:.3f}, RMS on the strap runs {rms_off:.3f} bpm\n"
              f"  rule on:  {len(ids_of(STRAP))} runs fitted, k = {k_on:.3f}, RMS on the strap runs {rms_on:.3f} bpm")  # fmt: skip
    assert abs(k_on - fx.RUN_THETA[0]) < 0.3 < abs(k_off - fx.RUN_THETA[0])
    assert rms_on < 0.75 < rms_off
    # recorded, labelled, and carried into a refit
    with TestClient(create_app(lib)) as c:
        listed = {f["id"]: f for f in c.get("/api/p/me/fits").json()["fits"]}
        info = {x["label"]: x["value"] for x in c.get(f"/api/p/me/fits/{on}").json()["info"]}
        info_off = {x["label"]: x["value"] for x in c.get(f"/api/p/me/fits/{off}").json()["info"]}
        sample = {r["id"]: r["status"] for r in c.get(f"/api/p/me/fits/{on}/sessions").json()["sessions"]}
    assert listed[on]["strap_only"] and listed[on]["strap_str"] == "chest strap only" and not listed[off]["strap_only"]
    assert "5 runs in the window left out" in info["Heart rate"] and info_off["Heart rate"] == "any source"
    assert sample["101"] == "out-of-sample" and sample["100"] == "in-sample"
    assert F.refit_request(meta)["strap_only"] is True
    old = {**meta, "params": {k: v for k, v in meta["params"].items() if k != "strap_only"}}
    assert F.refit_request(old)["strap_only"] is False  # fits from before the rule used every run


def test_rolling_fit_follows_the_rule(lib):
    p = {
        **FAST,
        "window": {"kind": "boxcar", "days": 6, "until": "2026-09-11"},
        "grid": {"from": "2026-09-08", "step_days": 3},
    }
    fid = rolling_fit.run(Ctx(lib, {**p, "strap_only": True}))["fit_id"]
    meta = F.read_meta(lib, "me", fid)
    assert meta["params"]["strap_only"] and set(F.load_fit(lib, "me", fid).session_ids) <= set(ids_of(STRAP))
    assert set(read_json(F.fit_dir(lib, "me", fid) / "baselines.json")["ids"]) <= set(ids_of(STRAP))
    assert meta["strap_left_out"] and set(meta["strap_left_out"]) <= set(ids_of(WRIST, MIXED, UNKNOWN))
    every = rolling_fit.run(Ctx(lib, {**p, "strap_only": False}))["fit_id"]
    assert set(F.load_fit(lib, "me", every).session_ids) & set(ids_of(WRIST))


def test_rides_are_unaffected(lib):
    fid = run_fit(lib, sport="ride", strap_only=True)
    assert F.load_fit(lib, "me", fid).session_ids == ["200", "201"]  # their source is unknown, and they stay
    meta = F.read_meta(lib, "me", fid)
    assert meta["params"]["strap_only"] is False and meta["strap_left_out"] == []


def test_best_efforts_still_uses_every_run(lib):
    assert [r["id"] for r in E.candidates(lib, "me", "run")] == [a for a, *_ in LIBRARY]


def test_arrivals_under_a_strap_only_fit(tmp_path):
    """A new wrist run gets no forecast under a strap-only current fit, as a trail run gets none under a road fit."""
    create_profile(tmp_path, "Me", pid="me")
    fx.seed_runs(tmp_path, "me", 4, strap_frac=1.0)
    F.set_current(tmp_path, "me", "run", run_fit(tmp_path, strap_only=True))
    new = [("900_ACTIVITY.fit", fx.synth_run(9, fx.T0 + timedelta(days=20), strap_frac=0.0)),
           ("901_ACTIVITY.fit", fx.synth_run(8, fx.T0 + timedelta(days=21), strap_frac=1.0))]  # fmt: skip
    A.add_files(tmp_path, "me", new)
    out = F.on_arrival(tmp_path, "me", ["900", "901"])
    assert [r["id"] for r in out["forecasts"]] == ["901"] and out["refit"]["run"]["strap_only"] is True


# --- the default ------------------------------------------------------------------------------------------------


def test_default_follows_the_share_of_strap_runs(tmp_path):
    """On from half the runs a fit could draw on: excluded runs do not count, runs of unknown source count against."""
    create_profile(tmp_path, "Me", pid="me")
    assert F.strap_default(tmp_path, "me") == {
        "on": False,
        "n_strap": 0,
        "n_runs": 0,
        "note": "Off by default: no runs.",
    }
    src = {"500": 1.0, "501": 1.0, "502": 1.0, "503": 1.0, "504": 0.0, "505": 0.0, "506": 0.5, "507": None}
    files = [
        (f"{a}_ACTIVITY.fit", fx.synth_run(k, fx.T0 + timedelta(days=k), strap_frac=f))
        for k, (a, f) in enumerate(src.items())
    ]
    files.append(("590_ACTIVITY.fit", fx.synth_ride(0, fx.T0 + timedelta(days=1))))  # rides do not count
    A.add_files(tmp_path, "me", files)

    def share():
        d = F.strap_default(tmp_path, "me")
        return d["on"], d["n_strap"], d["n_runs"]

    assert share() == (True, 4, 8)  # exactly half, the unknown run counting against
    A.annotate(tmp_path, "me", "504", exclude=True)
    assert share() == (True, 4, 7)  # just over
    A.annotate(tmp_path, "me", "504", exclude=False)
    A.annotate(tmp_path, "me", "500", exclude=True)
    assert share() == (False, 3, 7)  # just under: the excluded strap run is out
    A.annotate(tmp_path, "me", "500", exclude=False)
    A.add_files(tmp_path, "me", [("508_ACTIVITY.fit", fx.synth_run(9, fx.T0 + timedelta(days=9)))])
    d = F.strap_default(tmp_path, "me")
    assert (d["on"], d["n_strap"], d["n_runs"]) == (False, 4, 9)  # one more of unknown source tips it
    assert d["note"] == "Off by default: 4 of 9 runs have chest-strap heart rate, under 50 %."
    # a request that does not say gets the default and records it; an explicit choice wins either way
    assert F.normalize_for(tmp_path, "me", {})["strap_only"] is False
    assert F.normalize_for(tmp_path, "me", {"strap_only": True})["strap_only"] is True
    A.annotate(tmp_path, "me", "508", exclude=True)
    assert F.normalize_for(tmp_path, "me", {})["strap_only"] is True
    assert F.normalize_for(tmp_path, "me", {"strap_only": False})["strap_only"] is False
    assert F.normalize_for(tmp_path, "me", {"sport": "ride"})["strap_only"] is False
    fid = run_fit(tmp_path)
    meta = F.read_meta(tmp_path, "me", fid)
    assert meta["params"]["strap_only"] is True and F.load_fit(tmp_path, "me", fid).session_ids == [
        "500",
        "501",
        "502",
        "503",
    ]
    assert F.read_meta(tmp_path, "me", run_fit(tmp_path, strap_only=False))["params"]["strap_only"] is False
    # the refit offer carries the stored fit's own choice, whatever the default is now
    A.annotate(tmp_path, "me", "508", exclude=False)
    assert F.strap_default(tmp_path, "me")["on"] is False and F.refit_request(meta)["strap_only"] is True
