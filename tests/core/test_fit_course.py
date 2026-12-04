import datetime
import importlib.machinery
import importlib.util
import io
import os
from pathlib import Path

import numpy as np
import pytest

from mikes_app.core import fit_course
from mikes_app.core.curves import GradeCurve
from mikes_app.core.gpx import read_gpx
from mikes_app.core.pacing import PlanSettings, plan

fitparse = pytest.importorskip("fitparse")
pytestmark = pytest.mark.filterwarnings("ignore:datetime.datetime.utcfromtimestamp:DeprecationWarning")

DATA = Path(__file__).parent.parent / "data"
LEGACY = Path(os.environ.get("MYG_TRAINING_DIR", Path.home() / "code" / "myg_training_2025"))
PYC = LEGACY / "gap_calculator" / "__pycache__" / "fit_course.cpython-313.pyc"
NOW = 1_780_000_000.0


def synthetic_course(n=300, seed=4):
    rng = np.random.default_rng(seed)
    d = np.cumsum(np.r_[0.0, rng.uniform(0.5, 12.0, n - 1)])
    lat = 44.27 + d / 111_195.0
    lon = -71.30 + 0.002 * np.sin(d / 500.0)
    alt = 600.0 + 250.0 * np.sin(d / 900.0) + rng.normal(0, 0.3, n)
    elapsed = np.cumsum(np.r_[0.0, rng.uniform(0.2, 4.0, n - 1)])  # sub-second steps get dropped
    return "Synthetic ridge é", lat, lon, alt, d, elapsed


def decode(data):
    fit = fitparse.FitFile(io.BytesIO(data), check_crc=True)
    return {
        name: [m.get_values() for m in fit.get_messages(name)]
        for name in ("file_id", "course", "lap", "event", "record")
    }


def test_decodes_with_fitparse(monkeypatch):
    monkeypatch.setattr(fit_course.time, "time", lambda: NOW)
    name, lat, lon, alt, d, elapsed = synthetic_course()
    m = decode(fit_course.course_fit(name, lat, lon, alt, d, elapsed))

    assert m["file_id"][0]["type"] == "course" and m["course"][0]["name"] == name
    assert m["course"][0]["sport"] == "running"
    start = datetime.datetime.fromtimestamp(int(NOW), datetime.UTC).replace(tzinfo=None)
    seconds = np.round(elapsed).astype(int)
    keep = [0] + [i for i in range(1, len(seconds)) if seconds[i] > seconds[:i].max()]
    if keep[-1] != len(seconds) - 1:
        keep[-1] = len(seconds) - 1
    rec = m["record"]
    assert len(rec) == len(keep) < len(elapsed)
    t = np.array([(r["timestamp"] - start).total_seconds() for r in rec])
    assert np.array_equal(t, seconds[keep])  # timestamps follow the plan
    assert np.all(np.diff(t) > 0)
    np.testing.assert_allclose([r["position_lat"] for r in rec], lat[keep] * 2**31 / 180, atol=0.5)
    np.testing.assert_allclose([r["distance"] for r in rec], d[keep], atol=0.005)
    np.testing.assert_allclose([r["altitude"] for r in rec], alt[keep], atol=0.1)

    lap = m["lap"][0]
    assert lap["total_elapsed_time"] == lap["total_timer_time"] == seconds[-1]
    assert lap["total_distance"] == pytest.approx(d[-1], abs=0.005)
    climbs = np.diff(alt[keep])
    assert lap["total_ascent"] == round(climbs[climbs > 0].sum())
    assert lap["total_descent"] == round(-climbs[climbs < 0].sum())
    assert [(e["event"], e["event_type"]) for e in m["event"]] == [("timer", "start"), ("timer", "stop_disable_all")]


def test_course_from_a_pacing_plan(monkeypatch):
    monkeypatch.setattr(fit_course.time, "time", lambda: NOW)
    track, wps = read_gpx(DATA / "Escarpment_Race.gpx")
    p = plan(track, GradeCurve.load("strava"), PlanSettings(target=("time", 6 * 3600.0), fatigue_per_h=0.04), wps)
    prof = p.profile
    m = decode(fit_course.course_fit("Escarpment", prof.lat, prof.lon, prof.elevation, prof.distance, p.elapsed_s))
    rec = m["record"]
    assert (rec[-1]["timestamp"] - rec[0]["timestamp"]).total_seconds() == 6 * 3600
    assert rec[-1]["distance"] == pytest.approx(p.distance_m, abs=0.005)


@pytest.mark.local
@pytest.mark.skipif(not PYC.exists(), reason="legacy fit_course bytecode not present")
def test_bytes_equal_the_original(monkeypatch):
    loader = importlib.machinery.SourcelessFileLoader("legacy_fit_course", str(PYC))
    spec = importlib.util.spec_from_loader("legacy_fit_course", loader)
    legacy = importlib.util.module_from_spec(spec)
    loader.exec_module(legacy)
    monkeypatch.setattr(fit_course.time, "time", lambda: NOW)  # the same time module in both
    for seed in (4, 5):
        args = synthetic_course(seed=seed)
        assert fit_course.course_fit(*args) == legacy.course_fit(*args)
    _, lat, lon, alt, d, elapsed = synthetic_course(n=2)
    assert fit_course.course_fit("x" * 300, lat, lon, alt, d, elapsed, sport=2) == legacy.course_fit(
        "x" * 300, lat, lon, alt, d, elapsed, sport=2
    )
