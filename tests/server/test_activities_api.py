"""Activity library and its API on a temporary data root, with synthetic FIT files.

The FIT writer and synthetic sessions here are also used by the fit-job, Garmin-sync and Model-tab tests.
"""

import io
import struct
import zipfile
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.models import RidePowerModel, RunGapModel
from hrmodel.sessions import make_session

from mikes_app.core.fit_course import FIT_EPOCH_UNIX, _crc, _message
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store.profiles import create_profile

UINT8, UINT16, UINT32, SINT32, ENUM = 0x02, 0x84, 0x86, 0x85, 0x00
SEMICIRCLES = 2**31 / 180
SPORT = {"running": 1, "cycling": 2}
SUB_SPORT = {"generic": 0, "trail": 3, "virtual_activity": 58}
T0 = datetime(2026, 9, 1, 7, tzinfo=UTC)
RUN_THETA = np.array([12.0, 45.0, 0.0, 2.5, 600.0, 4.0, 15.0, 14.0])  # slow stage off
RIDE_THETA = np.array([15.0, 40.0, 0.0, 1.5, 600.0, 0.3, 0.0, 40.0])  # tau_dn = tau: HR rises and falls alike


def _u(x, scale=1.0, offset=0.0, bad=0xFFFFFFFF):
    return bad if x is None or not np.isfinite(x) else int(round((x + offset) * scale))


def activity_fit(
    t,
    hr,
    *,
    start,
    sport="running",
    sub_sport="generic",
    speed=None,
    altitude=None,
    power=None,
    cadence=None,
    avg_hr=True,
    distance=None,
    strap=None,
    wrist=None,
    position=None,
):
    """A minimal activity FIT file: file_id, one record per t (s from start), and a session message. Distance is
    the recorded speed integrated, unless given. strap and wrist are Garmin's per-record chest-strap and wrist heart
    rates (undocumented fields 144 and 136; NaN where not recorded), absent unless given. position is (lat, lon) per
    record in degrees, NaN where the GPS has no fix; absent unless given."""
    t = np.asarray(t, float)
    n = len(t)
    speed = np.zeros(n) if speed is None else np.asarray(speed, float)
    dist = np.r_[0, np.cumsum(speed[1:] * np.diff(t))] if distance is None else np.asarray(distance, float)
    t0 = int(start.timestamp()) - FIT_EPOCH_UNIX
    body = bytearray()
    d, file_id = _message(0, 0, [(0, ENUM, "B"), (1, UINT16, "H"), (2, UINT16, "H"), (4, UINT32, "I")])
    body += d + file_id(4, 255, 0, t0)
    fields = [(253, UINT32, "I"), (3, UINT8, "B"), (5, UINT32, "I"), (73, UINT32, "I")]
    if position is not None:
        fields += [(0, SINT32, "i"), (1, SINT32, "i")]
    if altitude is not None:
        fields.append((78, UINT32, "I"))
    if power is not None:
        fields += [(7, UINT16, "H"), (4, UINT8, "B")]
    extra = [(num, np.asarray(x, float)) for num, x in ((144, strap), (136, wrist)) if x is not None]
    fields += [(num, UINT8, "B") for num, _ in extra]
    d, record = _message(1, 20, fields)
    body += d
    for i in range(n):
        vals = [t0 + int(t[i]), _u(hr[i], bad=0xFF), _u(dist[i], 100), _u(speed[i], 1000)]
        if position is not None:
            vals += [_u(position[0][i], SEMICIRCLES, bad=0x7FFFFFFF), _u(position[1][i], SEMICIRCLES, bad=0x7FFFFFFF)]
        if altitude is not None:
            vals.append(_u(altitude[i], 5, 500))
        if power is not None:
            vals += [_u(power[i], bad=0xFFFF), _u(cadence[i], bad=0xFF)]
        vals += [_u(x[i], bad=0xFF) for _, x in extra]
        body += record(*vals)
    d, session = _message(
        2,
        18,
        [
            (253, UINT32, "I"),
            (2, UINT32, "I"),
            (5, ENUM, "B"),
            (6, ENUM, "B"),
            (7, UINT32, "I"),
            (8, UINT32, "I"),
            (9, UINT32, "I"),
            (16, UINT8, "B"),
        ],
    )
    mean_hr = int(round(np.nanmean(hr))) if avg_hr and np.isfinite(hr).any() else 0xFF
    dur = int(t[-1] * 1000)
    body += d + session(t0 + int(t[-1]), t0, SPORT[sport], SUB_SPORT[sub_sport], dur, dur, int(dist[-1] * 100), mean_hr)
    header = struct.pack("<BBHI4s", 14, 0x10, 2100, len(body), b".FIT")
    header += struct.pack("<H", _crc(header))
    out = header + bytes(body)
    return out + struct.pack("<H", _crc(out))


def synth_run(
    seed,
    start,
    minutes=20,
    h=100.0,
    theta=RUN_THETA,
    step=2.0,
    sub_sport="generic",
    corrupt=None,
    strap_frac=None,
    start_ll=None,
    no_fix=0,
    off_strap=None,
):
    """FIT bytes of a run whose HR follows the running model at theta with baseline h, over rolling hills.
    corrupt(t, hr, v) -> (hr, v) spoils the recording after the model has made the HR (a strap or GPS fault).
    strap_frac records the HR source: the strap's reading on that share of the records (the first ones), the
    wrist's on all; None records neither. start_ll (lat, lon) in degrees records a GPS track heading north from
    there, without a fix on the first ``no_fix`` records; None records no position. off_strap (from s, to s, bpm):
    a strap run in which the watch records the wrist's reading between those times, bpm above the strap's."""
    rng = np.random.default_rng(seed)
    t = np.arange(0, minutes * 60, step)
    ph = rng.uniform(0, 2 * np.pi)
    v = np.repeat(rng.uniform(2.2, 3.6, len(t) // 60 + 1), 60)[: len(t)]
    g = np.where((t // 600) % 2 == 0, 8.0, 3.0) * np.sin(2 * np.pi * t / 600 + ph)  # steep and gentle stretches
    alt = 300 + np.r_[0, np.cumsum(g[1:] / 100 * v[1:] * step)]
    hr = np.full(len(t), np.nan)
    hr[0] = 115.0
    s = make_session(t, hr, {"v": v, "g": g})
    hr = RunGapModel().predict(theta, np.full(len(t), h), s) + rng.normal(0, 0.5, len(t))
    hr[0] = 115.0
    if corrupt is not None:
        hr, v = corrupt(t, hr.copy(), v.copy())
    src = {}
    if strap_frac is not None:
        n_strap = round(strap_frac * len(t))
        src = {"wrist": hr, "strap": np.where(np.arange(len(t)) < n_strap, hr, np.nan)} if n_strap else {"wrist": hr}
    if off_strap is not None:
        a, b, bpm = off_strap
        strap = np.round(hr)
        hr = np.where((t >= a) & (t < b), strap + bpm, strap)
        src = {"wrist": hr, "strap": strap}
    if start_ll is not None:
        north = start_ll[0] + np.r_[0, np.cumsum(v[1:] * step)] / 111_320
        fix = np.arange(len(t)) >= no_fix
        src["position"] = (np.where(fix, north, np.nan), np.where(fix, start_ll[1], np.nan))
    return activity_fit(t, hr, start=start, sport="running", sub_sport=sub_sport, speed=v, altitude=alt, **src)


def synth_ride(seed, start, minutes=20, h=90.0):
    rng = np.random.default_rng(seed)
    t = np.arange(0, minutes * 60, 2.0)
    w = np.repeat(rng.uniform(120, 260, len(t) // 60 + 1), 60)[: len(t)]
    cad = np.full(len(t), 85.0)
    hr = np.full(len(t), np.nan)
    hr[0] = 100.0
    s = make_session(t, hr, {"w": w, "cad": cad})
    hr = RidePowerModel().predict(RIDE_THETA, np.full(len(t), h), s) + rng.normal(0, 0.5, len(t))
    hr[0] = 100.0
    return activity_fit(t, hr, start=start, sport="cycling", sub_sport="virtual_activity", power=w, cadence=cad)


def seed_runs(root, pid, n, first_id=1000, start=T0, every_days=2, **kw):
    """n synthetic runs added through the store; returns their ids."""
    files = [
        (f"{first_id + i}_ACTIVITY.fit", synth_run(i, start + timedelta(days=every_days * i), h=100 + (i % 3), **kw))
        for i in range(n)
    ]
    out = A.add_files(root, pid, files)
    assert not out["skipped"], out["skipped"]
    return [r["id"] for r in out["added"]]


# --- tests --------------------------------------------------------------------------------------------------


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    return tmp_path


@pytest.fixture
def client(root):
    with TestClient(create_app(root)) as c:
        yield c


def test_store_adds_lists_and_loads(root):
    out = A.add_files(root, "me", [("111_ACTIVITY.fit", synth_run(0, T0))])
    assert [r["id"] for r in out["added"]] == ["111"]
    (row,) = A.list_activities(root, "me")
    assert row["sport"] == "run" and row["surface"] == "road" and row["flags"] == []
    assert row["timer_s"] == pytest.approx(1198) and row["distance_m"] > 2000 and 100 < row["avg_hr"] < 200
    s = A.load_session(root, "me", "111")
    assert s.id == "111" and set(s.channels) == {"v", "g"} and np.isfinite(s.hr).mean() > 0.99
    assert (root / "profiles/me/activities/raw/111_ACTIVITY.fit").is_file()
    assert (root / "profiles/me/cache/sessions/111_ACTIVITY.npz").is_file()
    assert A.list_activities(root, "me", sport="ride") == []


def test_duplicates_and_junk_are_skipped(root):
    data = synth_run(0, T0)
    A.add_files(root, "me", [("111_ACTIVITY.fit", data)])
    out = A.add_files(root, "me", [("111_ACTIVITY.fit", data), ("2026-09-01.fit", data), ("x.fit", b"nope" * 10)])
    assert out["added"] == []
    assert [s["reason"] for s in out["skipped"]] == ["already in the library", "same activity as 111", "not a FIT file"]
    assert [r["id"] for r in A.list_activities(root, "me")] == ["111"]


def test_zip_upload(root):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("222_ACTIVITY.fit", synth_ride(0, T0))
    out = A.add_files(root, "me", [("222.zip", buf.getvalue())])
    assert [r["id"] for r in out["added"]] == ["222"] and out["added"][0]["sport"] == "ride"


def test_index_is_rebuilt_from_raw_files(root):
    seed_runs(root, "me", 2)
    (root / "profiles/me/cache/activities.json").unlink()
    assert len(A.list_activities(root, "me")) == 2


def batch():
    """Runs, a ride, a repeat of the first run under another name, a truncated file and junk."""
    files = [(f"{60 + i}_ACTIVITY.fit", synth_run(i, T0 + timedelta(days=i))) for i in range(4)]
    files += [("70_ACTIVITY.fit", synth_ride(0, T0)), ("2026-09-01.fit", files[0][1])]
    files += [("71_ACTIVITY.fit", synth_run(9, T0)[:300]), ("x.fit", b"nope" * 10)]
    return files


def test_parallel_and_serial_summaries_agree(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    paths = []
    for name, data in batch()[:-1]:
        paths.append(raw / f"{A._aid_from_name(name)}_ACTIVITY.fit")
        paths[-1].write_bytes(data)
    futures, seen = [], []

    class Spy(A.ProcessPoolExecutor):
        def submit(self, *a, **kw):
            futures.append(super().submit(*a, **kw))
            return futures[-1]

    monkeypatch.setattr(A, "ProcessPoolExecutor", Spy)
    parallel = A.summarize(paths, tmp_path / "c1", progress=lambda k, n: seen.append((k, n)))
    assert len(futures) == len(paths) and all(f.exception() is None for f in futures)  # no serial fallback
    assert seen == [(k + 1, len(paths)) for k in range(len(paths))]
    monkeypatch.setattr(A, "PARALLEL_MIN", 10**6)
    assert parallel == A.summarize(paths, tmp_path / "c2")
    assert "error" in parallel[-1] and {r.get("fit_sport") for r in parallel[:-1]} == {"running", "cycling"}


def test_parallel_and_serial_imports_agree(tmp_path, monkeypatch):
    out = {}
    for mode, n in (("parallel", A.PARALLEL_MIN), ("serial", 10**6)):
        monkeypatch.setattr(A, "PARALLEL_MIN", n)
        create_profile(tmp_path / mode, "Me", pid="me")
        A.add_files(tmp_path / mode, "me", [("63_ACTIVITY.fit", synth_run(3, T0 + timedelta(days=3)))])
        out[mode] = A.add_files(tmp_path / mode, "me", batch()), A.list_activities(tmp_path / mode, "me")
    assert out["parallel"] == out["serial"]
    added, skipped = out["parallel"][0].values()
    assert [r["id"] for r in added] == ["60", "61", "62", "70"]
    assert [s["reason"].split(":")[0] for s in skipped] == [
        "already in the library", "same activity as 60", "unreadable", "not a FIT file"
    ]  # fmt: skip


def test_annotations_and_eligibility(root):
    ids = seed_runs(root, "me", 3)
    A.annotate(root, "me", ids[0], exclude=True, reason="strap died")
    A.annotate(root, "me", ids[1], surface="trail")
    rows = {r["id"]: r for r in A.list_activities(root, "me")}
    assert rows[ids[0]]["exclude"] and rows[ids[0]]["reason"] == "strap died"
    assert rows[ids[1]]["surface"] == "trail" and rows[ids[1]]["surface_override"] == "trail"
    all_rows = list(rows.values())
    assert [r["id"] for r in A.eligible(all_rows, "run", "road")] == [ids[2]]
    assert [r["id"] for r in A.eligible(all_rows, "run", "both")] == ids[1:]
    A.annotate(root, "me", ids[0], exclude=False)
    assert not A.get_activity(root, "me", ids[0])["exclude"] and A.get_activity(root, "me", ids[0])["reason"] is None


def test_flags(root):
    t = np.arange(0, 600, 2.0)
    data = activity_fit(t, np.full(len(t), np.nan), start=T0, speed=np.full(len(t), 3.0), avg_hr=False)
    A.add_files(root, "me", [("5_ACTIVITY.fit", data)])
    assert A.get_activity(root, "me", "5")["flags"] == ["no HR", "no altitude", "short"]


def test_list_endpoint_has_display_strings(client, root):
    seed_runs(root, "me", 2)
    r = client.get("/api/p/me/activities").json()
    a = r["activities"][0]
    assert a["id"] == "1001" and a["date_str"].startswith("2026-09-0")
    assert a["distance_str"].endswith(" mi") and a["duration_str"] == "19:58" and a["avg_hr_str"].endswith(" bpm")
    assert a["type_str"] == "Run (road)" and a["flags_str"] == ""
    assert client.get("/api/p/me/activities?sport=ride").json()["activities"] == []


def test_upload_annotate_series_endpoints(client, root):
    files = [("files", (f"{n}_ACTIVITY.fit", synth_run(n, T0 + timedelta(days=n)))) for n in (7, 8)]
    files.append(("files", ("bad.fit", b"x" * 40)))
    r = client.post("/api/p/me/activities", files=files).json()
    assert sorted(a["id"] for a in r["added"]) == ["7", "8"] and r["skipped"][0]["name"] == "bad.fit"
    assert r["forecasts"] == [] and r["refit"] is None  # no current fit yet
    a = client.patch("/api/p/me/activities/7", json={"exclude": True, "reason": "treadmill"}).json()
    assert a["exclude"] and a["reason"] == "treadmill"
    assert client.patch("/api/p/me/activities/7", json={"surface": "lava"}).status_code == 400
    assert client.patch("/api/p/me/activities/99", json={"exclude": True}).status_code == 404
    s = client.get("/api/p/me/activities/8/series").json()
    assert len(s["t_min"]) == len(s["hr"]) == len(s["speed"]) and s["speed_unit"] == "mph"
    assert client.get("/api/p/me/activities/..%2Fx/series").status_code == 404


def test_garmin_key_is_never_returned(client, root):
    assert client.get("/api/p/me/garmin").json()["has_key"] is False
    r = client.put("/api/p/me/garmin/key", json={"key": "sekrit-123"})
    assert r.json()["has_key"] is True and "sekrit" not in r.text
    p = root / "profiles/me/secrets/garmin_api_key"
    assert p.read_text().strip() == "sekrit-123" and p.stat().st_mode & 0o077 == 0
    assert "sekrit" not in client.get("/api/p/me/garmin").text
    assert client.delete("/api/p/me/garmin/key").json()["has_key"] is False and not p.exists()


def test_import_legacy_copies_and_leaves_sources(tmp_path):
    from mikes_app.cli import main
    from mikes_app.store import curves

    runs, rides = tmp_path / "runs", tmp_path / "rides" / "heat"
    runs.mkdir()
    rides.mkdir(parents=True)
    (runs / "31_ACTIVITY.fit").write_bytes(synth_run(0, T0))
    (rides / "41_ACTIVITY.fit").write_bytes(synth_ride(0, T0))
    table = tmp_path / "road_gap_table.dat"
    table.write_text("-10 0.8\n0 1.0\n10 1.3\n")
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in tmp_path.rglob("*") if p.is_file()}
    data = tmp_path / "data"
    argv = ["import-legacy", "--data", str(data), "--profile", "em", "--runs", str(runs),
            "--rides", str(tmp_path / "rides"), "--road-table", str(table)]  # fmt: skip
    main(argv)
    assert {r["id"]: r["sport"] for r in A.list_activities(data, "em")} == {"31": "run", "41": "ride"}
    cur = curves.get_current(data, "em")
    assert cur["trail"] == "strava" and curves.load_curve(data, "em", cur["road"]).f[1] == 1.0
    assert {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in before} == before
    main(argv[:-2])  # again: nothing new
    assert len(A.list_activities(data, "em")) == 2
