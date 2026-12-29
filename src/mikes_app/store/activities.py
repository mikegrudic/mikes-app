"""Activity library: ``profiles/<pid>/activities/``.

- ``raw/<aid>_ACTIVITY.fit``  the files as Garmin exports them; the only thing here that is not regenerable.
- ``annotations.json``        {aid: {"exclude": bool, "reason": str, "surface": "road" | "trail", "bad": [{"from",
                              "to", "reason"}]}}, set by hand. ``bad`` lists stretches flagged as bad data, in
                              seconds from the first record, sorted and not overlapping; fits leave them out.

Derived and deletable, under ``profiles/<pid>/cache/``: ``sessions/<aid>_ACTIVITY.npz`` (decoded records, see
``hrmodel.sessions.decode_cached``) and ``activities.json`` (one summary row per raw file, valid while the file's
size and mtime are unchanged).
"""

import dataclasses
import io
import os
import re
import threading
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from hrmodel import sessions as S

from mikes_app.store import places as P
from mikes_app.store.fs import NotFound, new_id, profile_dir, read_json, write_bytes, write_json

SPORTS = {"running": "run", "cycling": "ride"}  # FIT sport -> model sport
SURFACES = ("road", "trail")
MIN_MINUTES = 15.0
# 2: strap_frac; 3: start_lat, start_lon. A new version rebuilds every row, from the decode caches where they exist.
INDEX_VERSION = 3
# Heart-rate source of a run, from the share of its HR records with a chest-strap reading (``S.strap_fraction``).
# Runs cluster near 0 and near 1, few in between; the bounds are symmetric, so a class means 80 % from one sensor.
STRAP_MIN = 0.8  # at or above: strap. The strap-only fit rule keeps these (hrmodel's select(min_strap_frac=))
WRIST_MAX = 0.2  # at or below: wrist; between the two: mixed
DEG_PER_SEMICIRCLE = 180 / 2**31  # FIT positions are in semicircles
# Sub-sports recorded indoors or in a virtual world: any position in the file is not where the activity took place.
INDOOR = frozenset({"treadmill", "indoor_running", "indoor_cycling", "spin", "virtual_activity", "indoor_walking"})
PARALLEL_MIN = 4  # fewer files than this decode serially; starting worker processes costs about as much
_AID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}")
_lock = threading.Lock()  # the server lists and uploads from several threads; the index is read-modify-write


def check_aid(aid: str) -> str:
    if not isinstance(aid, str) or not _AID_RE.fullmatch(aid):
        raise NotFound(f"no activity {aid!r}")
    return aid


def activities_dir(root: Path, pid: str) -> Path:
    return profile_dir(root, pid) / "activities"


def raw_dir(root: Path, pid: str) -> Path:
    return activities_dir(root, pid) / "raw"


def cache_dir(root: Path, pid: str) -> Path:
    return profile_dir(root, pid) / "cache"


def session_cache(root: Path, pid: str) -> Path:
    return cache_dir(root, pid) / "sessions"


def raw_path(root: Path, pid: str, aid: str) -> Path:
    p = raw_dir(root, pid) / f"{check_aid(aid)}_ACTIVITY.fit"
    if not p.is_file():
        raise NotFound(f"no activity {aid!r}")
    return p


# --- summaries ----------------------------------------------------------------------------------------------


def start_position(summary: dict, cols: dict) -> tuple[float, float] | None:
    """(lat, lon) in degrees of the first record with a GPS fix; None for a file without one, and for indoor and
    virtual activities."""
    lat, lon = cols.get("position_lat"), cols.get("position_long")
    if lat is None or lon is None or summary.get("sub_sport") in INDOOR:
        return None
    lat, lon = lat * DEG_PER_SEMICIRCLE, lon * DEG_PER_SEMICIRCLE
    with np.errstate(invalid="ignore"):
        ok = (np.abs(lat) <= 90) & (np.abs(lon) <= 180) & ((lat != 0) | (lon != 0))  # NaN fails; 0, 0 is no fix
    i = np.flatnonzero(ok)
    return (round(float(lat[i[0]]), 6), round(float(lon[i[0]]), 6)) if len(i) else None


def _summary_row(path: Path, cache: Path) -> dict:
    """What the library shows of one file, from its decoded records."""
    summary, cols = S.decode_cached(path, cache)
    t = cols["timestamp"]

    def finite(k):
        v = cols.get(k)
        return v is not None and bool(np.isfinite(v).any())

    timer = summary["total_timer_time"]
    if not timer and len(t):
        timer = float(t[-1] - t[0])
    dist = cols.get("distance")
    avg_hr = summary["avg_heart_rate"]
    if not avg_hr and finite("heart_rate"):
        avg_hr = float(np.nanmean(cols["heart_rate"]))
    start = summary["start_time"]
    if start is None and len(t):
        start = datetime.fromtimestamp(t[0], UTC)
    ll = start_position(summary, cols)
    return {
        "id": S.session_id(path),
        "start": start.isoformat() if start else None,
        "fit_sport": summary["sport"],
        "sub_sport": summary["sub_sport"],
        "timer_s": float(timer or 0.0),
        "distance_m": float(np.nanmax(dist)) if dist is not None and np.isfinite(dist).any() else None,
        "avg_hr": float(avg_hr) if avg_hr else None,
        "has_hr": finite("heart_rate"),
        "has_altitude": finite("enhanced_altitude"),
        "has_power": finite("power") and bool(np.nanmax(cols["power"]) > 0),
        "strap_frac": S.strap_fraction(cols),
        "start_lat": ll[0] if ll else None,
        "start_lon": ll[1] if ll else None,
    }


def _row_or_error(path: Path, cache: Path) -> dict:
    try:
        return _summary_row(path, cache)
    except Exception as ex:  # a file fitparse cannot read stays listed, flagged
        return {"id": S.session_id(path), "start": None, "error": f"{type(ex).__name__}: {ex}"}


def summarize(paths: list[Path], cache: Path, progress=None) -> list[dict]:
    """Summary rows of ``paths``, in order. The FIT decoder is slow, so several files are decoded in a process
    pool. ``progress(done, total)`` is called after each file."""
    rows: dict[Path, dict] = {}

    def done(p, row):
        rows[p] = row
        if progress:
            progress(len(rows), len(paths))

    if len(paths) >= PARALLEL_MIN:
        try:
            with ProcessPoolExecutor(max_workers=min(len(paths), os.cpu_count() or 1)) as ex:
                futures = {ex.submit(_row_or_error, p, cache): p for p in paths}
                for f in as_completed(futures):
                    done(futures[f], f.result())
        except (OSError, BrokenProcessPool):
            pass  # no worker processes here: the rest serially
    for p in paths:
        if p not in rows:
            done(p, _row_or_error(p, cache))
    return [rows[p] for p in paths]


def _refresh_index(root: Path, pid: str, progress=None) -> dict:
    """{file name: row} for every raw file, decoding only files that are new or changed since the last call."""
    rd, cd = raw_dir(root, pid), cache_dir(root, pid)
    ip = cd / "activities.json"
    with _lock:
        try:
            index = read_json(ip)
            if index.get("version") != INDEX_VERSION:
                index = {}
        except (NotFound, ValueError):
            index = {}
        old = index.get("files", {})
        files, todo = {}, []
        for p in sorted(rd.glob("*_ACTIVITY.fit")) if rd.is_dir() else []:
            st = p.stat()
            e = old.get(p.name)
            if e and e["size"] == st.st_size and e["mtime_ns"] == st.st_mtime_ns:
                files[p.name] = e
            else:
                files[p.name] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
                todo.append(p)
        for p, row in zip(todo, summarize(todo, cd / "sessions", progress), strict=True):
            files[p.name]["row"] = row
        if todo or set(files) != set(old):
            write_json(ip, {"version": INDEX_VERSION, "files": files})
        return {k: e["row"] for k, e in files.items()}


def read_annotations(root: Path, pid: str) -> dict:
    try:
        return read_json(activities_dir(root, pid) / "annotations.json")
    except NotFound:
        return {}


def effective_surface(row: dict, note: dict | None = None) -> str | None:
    """Road or trail for runs: the hand-set override, else from the FIT sub-sport."""
    if SPORTS.get(row.get("fit_sport")) != "run":
        return None
    if note and note.get("surface") in SURFACES:
        return note["surface"]
    return "road" if row.get("sub_sport") in S.ROAD else "trail" if row.get("sub_sport") in S.RUN_ALL else None


def hr_source(row: dict) -> str | None:
    """The heart-rate source of a run whose file records it, "strap", "wrist" or "mixed"; None otherwise, and for
    rides (a trainer app's files do not record it)."""
    frac = row.get("strap_frac")
    if SPORTS.get(row.get("fit_sport")) != "run" or frac is None:
        return None
    return "strap" if frac >= STRAP_MIN else "wrist" if frac <= WRIST_MAX else "mixed"


def flags(row: dict) -> list[str]:
    """Why an activity would be left out of a fit by the selection rules (exclusion aside)."""
    if row.get("error"):
        return ["unreadable"]
    out = []
    sport = SPORTS.get(row.get("fit_sport"))
    if sport is None:
        out.append("not a run or ride")
    if not row.get("has_hr"):
        out.append("no HR")
    if sport == "run" and not row.get("has_altitude"):
        out.append("no altitude")
    if sport == "ride" and not row.get("has_power"):
        out.append("no power")
    if row.get("timer_s", 0) < 60 * MIN_MINUTES:
        out.append("short")
    return out


def list_activities(root: Path, pid: str, sport: str | None = None) -> list[dict]:
    """One row per activity, newest first: id, start (ISO), sport ("run" | "ride" | None), fit_sport, sub_sport,
    timer_s, distance_m, avg_hr, has_hr, has_altitude, has_power, strap_frac, hr_source, start_lat, start_lon, place,
    place_name, place_state (see ``places.fields``), surface, flags, exclude, reason, bad."""
    notes = read_annotations(root, pid)
    places = P.read(root, pid)
    out = []
    for row in _refresh_index(root, pid).values():
        note = notes.get(row["id"], {})
        r = {
            **row,
            "sport": SPORTS.get(row.get("fit_sport")),
            "surface": effective_surface(row, note),
            "hr_source": hr_source(row),
            **P.fields(row, places),
            "surface_override": note.get("surface"),
            "flags": flags(row),
            "exclude": bool(note.get("exclude")),
            "reason": note.get("reason") or None,
            "bad": note.get("bad", []),
        }
        if sport is None or r["sport"] == sport:
            out.append(r)
    out.sort(key=lambda r: (r["start"] or "", r["id"]), reverse=True)
    return out


def get_activity(root: Path, pid: str, aid: str) -> dict:
    check_aid(aid)
    for r in list_activities(root, pid):
        if r["id"] == aid:
            return r
    raise NotFound(f"no activity {aid!r}")


def load_session(
    root: Path, pid: str, aid: str, grade_half_m: float | None = None, speed: str | None = None
) -> S.Session:
    """The parsed, cached session, cleaned for the model of its sport. A run's grade uses the window
    ``grade_half_m`` and its speed the source ``speed``, each by default the profile's setting."""
    p = raw_path(root, pid, aid)
    summary, cols = S.decode_cached(p, session_cache(root, pid))
    sport = SPORTS.get(summary["sport"])
    if sport == "run":
        if grade_half_m is None or speed is None:
            from mikes_app.store.profiles import get_settings

            st = get_settings(root, pid)
            grade_half_m = st["grade_half_m"] if grade_half_m is None else grade_half_m
            speed = st["speed"] if speed is None else speed
        s = S.load_run(p, session_cache(root, pid), grade_half_m=grade_half_m, speed=speed)
        s.off_strap = off_strap(cols)  # for ``detect``
        return s
    if sport == "ride":
        return S.load_ride(p, session_cache(root, pid))
    raise ValueError(f"activity {aid} is a {summary['sport']} activity, not a run or ride")


# --- stretches flagged as bad data ----------------------------------------------------------------------------


def record_span(root: Path, pid: str, aid: str) -> float:
    """Seconds from the activity's first record to its last."""
    _, cols = S.decode_cached(raw_path(root, pid, aid), session_cache(root, pid))
    t = cols["timestamp"]
    return float(t[-1] - t[0]) if len(t) else 0.0


def clean_bad(ranges, span: float) -> list[dict]:
    """Flagged stretches checked, sorted and merged: [{"from", "to", "reason"}], seconds from the first record,
    within [0, span]. Overlapping or touching stretches become one, keeping each reason."""
    out = []
    for r in ranges or []:
        try:
            a, b = float(r["from"]), float(r["to"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("a flagged stretch needs numbers from and to, in seconds from the start") from None
        if not (np.isfinite(a) and np.isfinite(b) and round(a, 1) < round(b, 1)):
            raise ValueError(f"a flagged stretch must end after it starts, not {a:g} to {b:g} s")
        if b <= span + 1.0:  # a second's slack for a drag that ends on the last record
            b = min(b, span)
        if a < 0 or b > span or a >= b:
            raise ValueError(f"a flagged stretch must lie within the activity (0 to {span:g} s), not {a:g} to {b:g} s")
        a, b = round(a, 1), round(b, 1)
        out.append({"from": a, "to": b, "reason": str(r.get("reason") or "").strip()})
    merged = []
    for r in sorted(out, key=lambda r: (r["from"], r["to"])):
        m = merged[-1] if merged else None
        if m is None or r["from"] > m["to"]:
            merged.append(r)
            continue
        m["to"] = max(m["to"], r["to"])
        if r["reason"] and r["reason"] not in m["reason"].split("; "):
            m["reason"] = "; ".join(x for x in (m["reason"], r["reason"]) if x)
    return merged


def spans(bad: list[dict]) -> list[list[float]]:
    """[[from, to], ...] of flagged stretches: what a fit depends on (their reasons do not count)."""
    return [[r["from"], r["to"]] for r in bad or []]


def bad_spans(root: Path, pid: str) -> dict:
    """{aid: [[from, to], ...]} for every activity with flagged stretches."""
    return {aid: spans(n["bad"]) for aid, n in read_annotations(root, pid).items() if n.get("bad")}


def bad_mask(t: np.ndarray, sp) -> np.ndarray:
    """True for the samples at times t (s from the first record) inside any of the spans."""
    out = np.zeros(len(t), bool)
    for a, b in sp or []:
        out |= (t >= a) & (t <= b)
    return out


def drop_bad(s: S.Session, sp) -> S.Session:
    """The session without its samples inside the spans, which then reach neither residuals nor the model's
    state. The first sample after a dropped stretch restarts the heart rate at the measured value, as after a
    pause, but the slow stage carries over unchanged (decaying only over real pauses inside the stretch): the
    effort is taken to have gone on, while the stretch's own inputs, possibly bad, never enter. Times keep their
    place on the activity's clock."""
    out = bad_mask(s.t, sp)
    if not out.any():
        return s
    keep = ~out
    if not np.isfinite(s.hr[keep]).any():
        raise ValueError("every sample with heart rate is flagged as bad")
    idx = np.flatnonzero(keep)
    after = np.r_[False, out[:-1]][idx]  # kept samples that follow a dropped one
    dropped_gap = np.cumsum(np.where(out, s.gap, 0.0))[idx]
    gap = s.gap[idx] + np.diff(dropped_gap, prepend=0.0)  # real pauses inside a stretch still count
    reset = s.reset[idx] | after
    return dataclasses.replace(
        s,
        t=s.t[idx],
        dt=np.where(reset, 0.0, s.dt[idx]),
        gap=np.where(reset, gap, 0.0),
        reset=reset,
        hr=s.hr[idx],
        channels={k: v[idx] for k, v in s.channels.items()},
        seg=None,
    )


# --- selection ----------------------------------------------------------------------------------------------


def eligible(rows: list[dict], sport: str, surface: str = "road", strap_only: bool = False) -> list[dict]:
    """Rows the selection rules of the fit scripts admit, minus excluded ones, oldest first. Runs need HR,
    altitude, 15 minutes and the surface ("road" | "trail" | "both"), and with ``strap_only`` the chest strap on
    at least STRAP_MIN of their HR records (unknown source left out, as hrmodel's select(min_strap_frac=) does);
    rides need HR, power and 15 minutes."""
    want = {"road": ("road",), "trail": ("trail",), "both": SURFACES}[surface] if sport == "run" else None
    out = []
    for r in rows:
        if r.get("sport") != sport or r["exclude"] or r.get("error") or not r["start"]:
            continue
        if not r["has_hr"] or r["timer_s"] < 60 * MIN_MINUTES:
            continue
        if sport == "run" and (not r["has_altitude"] or r["surface"] not in want):
            continue
        if sport == "run" and strap_only and hr_source(r) != "strap":
            continue
        if sport == "ride" and not r["has_power"]:
            continue
        out.append(r)
    return sorted(out, key=lambda r: r["start"])


def fingerprint(root: Path, pid: str, aid: str) -> list:
    """(aid, size, mtime_ns) of the raw file: changes whenever the session's contents can."""
    st = raw_path(root, pid, aid).stat()
    return [aid, st.st_size, st.st_mtime_ns]


# --- stretches detected automatically -------------------------------------------------------------------------
# Samples no person can produce, and heart rates the watch's two sensors disagree on, are left out like flagged
# stretches. They are found on the session as loaded (a run's grade and speed depend on the grade window and speed
# source), never stored, and listed as "automatic".

DETECTOR_VERSION = 3  # bump when a rule changes, so caches of detected stretches are rebuilt
HR_MIN_BPM = 30.0  # nobody running or riding is below this; lower readings are a strap losing contact
HR_MAX_BPM = 250.0  # above the highest heart rates measured in people (about 220-230 bpm)
MAX_RUN_SPEED = 12.5  # m/s: faster than the fastest human sprint (about 12.4 m/s): a GPS or distance jump
MAX_GRADE_PCT = 100.0  # steeper than 45 degrees is climbing, not running: altitude changing with no distance
# Vertical speed v * grade, m/s: the vertical-kilometre record climbs at about 0.6 m/s; faster means an altitude jump.
MAX_CLIMB, MAX_DESCENT = 1.0, 1.5
AUTO_MARGIN_S = 5.0  # neighbours go too: speed is a +-2 s difference, so a glitch spreads into the next records
# The watch records the strap's heart rate while it trusts the strap, else the wrist sensor's. A recorded value
# this far from a strap reading in the same record means one of the two is wrong, and the file does not say which.
SENSOR_GAP_BPM = 10.0
HR_RULES = {"hr", "sensors"}  # rules that judge the heart rate alone


def off_strap(cols: dict) -> tuple[np.ndarray, np.ndarray]:
    """(t s from the first record, recorded minus strap, bpm) of the records whose heart rate is at least
    SENSOR_GAP_BPM from the chest strap's reading there. Empty for a file without strap readings."""
    hr, strap = cols.get("heart_rate"), cols.get(S.STRAP_HR)
    if hr is None or strap is None:
        return np.zeros(0), np.zeros(0)
    with np.errstate(invalid="ignore"):
        gap = np.asarray(hr, float) - np.asarray(strap, float)
        i = np.flatnonzero(np.abs(gap) >= SENSOR_GAP_BPM)  # NaN, a record without one of the two, never is
    return (cols["timestamp"] - cols["timestamp"][0])[i], gap[i]


def detect(s: S.Session) -> list[dict]:
    """Stretches of a loaded session that cannot be real, or whose heart rate the watch's sensors disagree on
    (``off_strap``, for a session from ``load_session``): [{"from", "to", "reason", "auto": True}], seconds from the
    first record. Each offending sample is widened by AUTO_MARGIN_S and overlapping ones merged; the reason names
    the worst value of each rule in the stretch, and ``hr_only`` says whether only heart-rate rules found it."""
    t = np.asarray(s.t, float)
    found = []  # (time, rule, value, badness)
    hr = np.asarray(s.hr, float)
    for i in np.flatnonzero(np.isfinite(hr) & ((hr < HR_MIN_BPM) | (hr > HR_MAX_BPM))):
        found.append((t[i], "hr", hr[i], max(HR_MIN_BPM - hr[i], hr[i] - HR_MAX_BPM)))
    found += [
        (float(ti), "sensors", float(gap), abs(float(gap))) for ti, gap in zip(*getattr(s, "off_strap", ((), ())))
    ]
    if "v" in s.channels:
        v, g = np.asarray(s.channels["v"], float), np.asarray(s.channels["g"], float)
        found += [(t[i], "speed", v[i], v[i]) for i in np.flatnonzero(v > MAX_RUN_SPEED)]
        found += [(t[i], "grade", g[i], abs(g[i])) for i in np.flatnonzero(np.abs(g) > MAX_GRADE_PCT)]
        vz = v * g / 100
        found += [(t[i], "vertical", vz[i], abs(vz[i])) for i in np.flatnonzero((vz > MAX_CLIMB) | (vz < -MAX_DESCENT))]
    if not found:
        return []
    span = float(t[-1]) if len(t) else 0.0
    text = {"hr": "heart rate {:.0f} bpm", "sensors": "heart rate {:+.0f} bpm from the chest strap's",
            "speed": "speed {:.1f} m/s", "grade": "grade {:+.0f} %", "vertical": "vertical speed {:+.1f} m/s"}  # fmt: skip
    out, worst = [], []
    for ti, rule, value, badness in sorted(found):
        a, b = round(max(0.0, ti - AUTO_MARGIN_S), 1), round(min(span, ti + AUTO_MARGIN_S), 1)
        if not out or a > out[-1]["to"]:
            out.append({"from": a, "to": b, "reason": "", "auto": True})
            worst.append({})
        out[-1]["to"] = max(out[-1]["to"], b)
        if rule not in worst[-1] or badness > worst[-1][rule][1]:
            worst[-1][rule] = (value, badness)
    for r, w in zip(out, worst, strict=True):
        r["reason"] = "; ".join(text[k].format(w[k][0]).replace("-", "−") for k in text if k in w)
        r["hr_only"] = set(w) <= HR_RULES
    return out


def all_spans(manual, auto: list[dict]) -> list[list[float]]:
    """[[from, to], ...] of the flagged stretches (``manual``, spans) and the detected ones, sorted and merged where
    they overlap: what a fit leaves out of a session and records. A detected stretch inside a flagged one adds
    nothing, so a session flagged by hand reads the same as before detection existed."""
    out = []
    for a, b in sorted([[float(a), float(b)] for a, b in manual or []] + spans(auto)):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def auto_stretches(root: Path, pid: str, aid: str, grade_half_m=None, speed=None) -> list[dict]:
    """``detect`` on the session loaded with this grade window and speed source, cached in
    ``cache/auto_flags.json`` by file, loading settings and DETECTOR_VERSION."""
    st = raw_path(root, pid, aid).stat()
    key = [st.st_size, st.st_mtime_ns, DETECTOR_VERSION, grade_half_m, speed]
    path = cache_dir(root, pid) / "auto_flags.json"
    try:
        cache = read_json(path)
    except (NotFound, ValueError):
        cache = {}
    hit = cache.get(aid)
    if hit and hit.get("key") == key:
        return hit["auto"]
    auto = detect(load_session(root, pid, aid, grade_half_m, speed))
    with _lock:
        try:
            cache = read_json(path)
        except (NotFound, ValueError):
            cache = {}
        cache[aid] = {"key": key, "auto": auto}
        write_json(path, cache)
    return auto


# --- laps ---------------------------------------------------------------------------------------------------


def lap_starts(root: Path, pid: str, aid: str) -> list[float]:
    """Start times of the activity's laps (the FIT file's lap messages), seconds from the first record, sorted;
    empty for a file without laps or one fitparse cannot read. Cached in ``cache/laps.json`` by file."""
    p = raw_path(root, pid, aid)
    st = p.stat()
    key = [st.st_size, st.st_mtime_ns]
    path = cache_dir(root, pid) / "laps.json"
    try:
        cache = read_json(path)
    except (NotFound, ValueError):
        cache = {}
    hit = cache.get(aid)
    if hit and hit.get("key") == key:
        return hit["starts"]
    import warnings

    import fitparse

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)  # fitparse calls datetime.utcfromtimestamp
            times = [m.get_value("start_time") for m in fitparse.FitFile(str(p)).get_messages("lap")]
    except Exception:  # fitparse raises several exception types for a bad file
        times = []
    _, cols = S.decode_cached(p, session_cache(root, pid))
    t0 = float(cols["timestamp"][0]) if len(cols["timestamp"]) else 0.0
    starts = sorted(round(x.replace(tzinfo=UTC).timestamp() - t0, 1) for x in times if x is not None)  # naive UTC
    with _lock:
        try:
            cache = read_json(path)
        except (NotFound, ValueError):
            cache = {}
        cache[aid] = {"key": key, "starts": starts}
        write_json(path, cache)
    return starts


# --- adding files -------------------------------------------------------------------------------------------


def _aid_from_name(name: str) -> str:
    """Garmin's activity ID from ``<id>_ACTIVITY.fit``; otherwise the file name reduced to a safe id."""
    stem = Path(name or "").name.rsplit(".", 1)[0].split("_")[0]
    aid = re.sub(r"[^A-Za-z0-9-]+", "-", stem).strip("-")[:64]
    return aid if aid and _AID_RE.fullmatch(aid) else ""


def _expand(name: str, data: bytes) -> list[tuple[str, bytes]]:
    """A zip (as Garmin Connect's "Export Original" gives) becomes its .fit members."""
    if data[:2] != b"PK":
        return [(name, data)]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            members = [m for m in zf.namelist() if m.lower().endswith(".fit")]
            base = _aid_from_name(name)
            return [(m if _aid_from_name(m) else f"{base}-{k}.fit", zf.read(m)) for k, m in enumerate(members)] or [
                (name, b"")
            ]
    except zipfile.BadZipFile:
        return [(name, data)]


def add_files(root: Path, pid: str, files: list[tuple[str, bytes]], progress=None) -> dict:
    """Store FIT files (or zips of them). Returns {"added": [row], "skipped": [{"name", "reason"}]}. A file whose
    activity ID is already present, or whose start time and sport match a stored or earlier activity, is skipped.
    ``progress(done, total)`` follows the decoding of the new files."""
    rd = raw_dir(root, pid)
    rd.mkdir(parents=True, exist_ok=True)
    items = []  # in input order: (name, aid, None) for a file written, (name, None, reason) for one skipped
    written = set()
    for name, data in (x for n, d in files for x in _expand(n, d)):
        aid = _aid_from_name(name) or f"upload-{new_id()}"
        target = rd / f"{aid}_ACTIVITY.fit"
        if target.exists():
            items.append((name, None, "already in the library"))
        elif data[8:12] != b".FIT":
            items.append((name, None, "not a FIT file"))
        else:
            write_bytes(target, data)
            written.add(aid)
            items.append((name, aid, None))
    _refresh_index(root, pid, progress)  # all the new files decoded at once
    rows = {r["id"]: r for r in list_activities(root, pid)}
    library = [r for r in rows.values() if r["id"] not in written]
    added, skipped = [], []
    for name, aid, reason in items:
        if aid is None:
            skipped.append({"name": name, "reason": reason})
            continue
        row = rows[aid]
        dup = next(
            (r for r in library if r["start"] and r["start"] == row["start"] and r["fit_sport"] == row["fit_sport"]),
            None,
        )
        reason = row.get("error") and f"unreadable: {row['error']}"
        if dup:
            reason = f"same activity as {dup['id']}"
        if reason:
            (rd / f"{aid}_ACTIVITY.fit").unlink()
            (session_cache(root, pid) / f"{aid}_ACTIVITY.npz").unlink(missing_ok=True)
            skipped.append({"name": name, "reason": reason})
            continue
        library.append(row)
        added.append(row)
    if skipped:
        _refresh_index(root, pid)  # drop index entries of files removed again
    return {"added": added, "skipped": skipped}


def add_raw(root: Path, pid: str, aid: str, data: bytes) -> Path:
    """Write one downloaded file as ``<aid>_ACTIVITY.fit`` (no checks; for Garmin sync)."""
    p = raw_dir(root, pid) / f"{check_aid(aid)}_ACTIVITY.fit"
    write_bytes(p, data)
    return p


def present_ids(root: Path, pid: str) -> set[str]:
    rd = raw_dir(root, pid)
    return {p.name.split("_")[0] for p in rd.glob("*_ACTIVITY*.fit")} if rd.is_dir() else set()


# --- annotations --------------------------------------------------------------------------------------------

_UNSET = object()


def annotate(root: Path, pid: str, aid: str, exclude=_UNSET, reason=_UNSET, surface=_UNSET, bad=_UNSET) -> dict:
    """Change an activity's exclusion, its reason, its surface override (None = from the FIT file), or its list
    of stretches flagged as bad data (replaced whole; see ``clean_bad``)."""
    raw_path(root, pid, aid)
    if surface is not _UNSET and surface not in (None, *SURFACES):
        raise ValueError(f"surface must be one of {SURFACES} or null, not {surface!r}")
    if bad is not _UNSET:
        bad = clean_bad(bad, record_span(root, pid, aid))
    with _lock:
        notes = read_annotations(root, pid)
        n = dict(notes.get(aid, {}))
        if exclude is not _UNSET:
            n["exclude"] = bool(exclude)
            if not exclude:
                n.pop("reason", None)
        if reason is not _UNSET:
            n["reason"] = (reason or "").strip()
        if surface is not _UNSET:
            n["surface"] = surface
        if bad is not _UNSET:
            n["bad"] = bad
        n = {k: v for k, v in n.items() if v not in (None, "", False, [])}
        if n:
            notes[aid] = n
        else:
            notes.pop(aid, None)
        write_json(activities_dir(root, pid) / "annotations.json", notes)
    return get_activity(root, pid, aid)


# --- Garmin settings ----------------------------------------------------------------------------------------


GARMIN_KEY_PAGE = "https://connect.garmin.com/app/settings/personalApiToken"
# Where Garmin's own client library looks for a key, in its order: the environment, then the file.
LOCAL_KEY_ENV = "GARMIN_PERSONAL_API_KEY"
LOCAL_KEY_FILE = "~/.config/garmin/connect-personal-api-key"
NO_KEY = "This profile has no Garmin key. Add one with Garmin > Sync…"


def secrets_dir(root: Path, pid: str) -> Path:
    return profile_dir(root, pid) / "secrets"


def garmin_key_path(root: Path, pid: str) -> Path:
    return secrets_dir(root, pid) / "garmin_api_key"


def garmin_token_cache(root: Path, pid: str) -> Path:
    """Where the bearer token exchanged for the profile's key is cached."""
    return secrets_dir(root, pid) / "garmin_bearer_token.json"


def has_garmin_key(root: Path, pid: str) -> bool:
    return garmin_key_path(root, pid).is_file()


def local_garmin_key() -> dict | None:
    """Where a key for Garmin's own client exists on this machine, {"source": "environment" | "file", "where"};
    never the key."""
    if os.environ.get(LOCAL_KEY_ENV, "").strip():
        return {"source": "environment", "where": f"the {LOCAL_KEY_ENV} environment variable"}
    p = Path(LOCAL_KEY_FILE).expanduser()
    if p.is_file() and p.stat().st_size > 0:
        return {"source": "file", "where": str(p)}
    return None


def set_garmin_key(root: Path, pid: str, key: str | None) -> None:
    """Store (or with None remove) the profile's Garmin Personal API key, readable by the owner only."""
    p = garmin_key_path(root, pid)
    garmin_token_cache(root, pid).unlink(missing_ok=True)
    if key is None:
        p.unlink(missing_ok=True)
        return
    key = key.strip()
    if not key or any(c.isspace() for c in key):
        raise ValueError("The key must be one line with no spaces.")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.parent.chmod(0o700)
    write_bytes(p, (key + "\n").encode())
    p.chmod(0o600)


def adopt_local_garmin_key(root: Path, pid: str, source: str) -> None:
    """Copy the machine's own Garmin key (see ``local_garmin_key``) from ``source`` into the profile."""
    found = local_garmin_key()
    if found is None or found["source"] != source:
        raise NotFound(f"no Garmin key in the {source} on this machine")
    if source == "environment":
        key = os.environ[LOCAL_KEY_ENV]
    else:
        key = Path(LOCAL_KEY_FILE).expanduser().read_text(encoding="utf-8")
    set_garmin_key(root, pid, key)


def garmin_key(root: Path, pid: str) -> str:
    """The profile's key; ValueError (``NO_KEY``) when it has none."""
    p = garmin_key_path(root, pid)
    if not p.is_file():
        raise ValueError(NO_KEY)
    return p.read_text().strip()
