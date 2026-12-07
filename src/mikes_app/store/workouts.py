"""Workout library and prediction settings of a profile.

``profiles/<pid>/workouts/<wid>.json`` = {name, sport, text, created, updated}; the text (core.workouts format)
is the stored form. ``profiles/<pid>/predict_settings.json`` holds core.workouts.Settings (SI units). A race pace
left unset there is filled in from the capability estimate under the current run fit (see ``race_defaults``).
"""

import dataclasses
import threading
from pathlib import Path

import numpy as np

from mikes_app.core.workouts import RACE_M, RIEGEL, SPORTS, Settings, format_workout, parse_workout, riegel_pace
from mikes_app.store.fs import NotFound, check_id, new_id, now_iso, profile_dir, read_json, write_json

SUMMARY_KEYS = ("id", "name", "sport", "created", "updated")
_ESTIMATES = {}  # (root, pid) -> what _estimate returns
_ESTIMATES_LOCK = threading.Lock()


def _dir(root: Path, pid: str) -> Path:
    return profile_dir(root, pid) / "workouts"


def _path(root: Path, pid: str, wid: str) -> Path:
    p = _dir(root, pid) / f"{check_id(wid, 'workout id')}.json"
    if not p.is_file():
        raise NotFound(f"no workout {wid!r}")
    return p


def _check(name: str, sport: str, text: str) -> tuple[str, str]:
    """(name, normalized text); ValueError listing the text's errors by line."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("a workout needs a name")
    if sport not in SPORTS:
        raise ValueError(f"sport must be one of {SPORTS}, not {sport!r}")
    w, errors = parse_workout(text, sport, name.strip())
    if errors:
        raise ValueError("The workout has errors:\n" + "\n".join(f"line {n}: {m}" for n, m in errors))
    return name.strip()[:100], format_workout(w)


def list_workouts(root: Path, pid: str) -> list[dict]:
    """Summaries (SUMMARY_KEYS), newest first."""
    d = _dir(root, pid)
    if not d.is_dir():
        return []
    out = [{"id": p.stem, **read_json(p)} for p in sorted(d.glob("*.json"), reverse=True)]
    return [{k: w[k] for k in SUMMARY_KEYS} for w in out]


def get_workout(root: Path, pid: str, wid: str) -> dict:
    return {"id": wid, **read_json(_path(root, pid, wid))}


def add_workout(root: Path, pid: str, name: str, sport: str, text: str) -> dict:
    name, text = _check(name, sport, text)
    wid, now = new_id(), now_iso()
    rec = {"name": name, "sport": sport, "text": text, "created": now, "updated": now}
    write_json(_dir(root, pid) / f"{wid}.json", rec)
    return {"id": wid, **rec}


def update_workout(root: Path, pid: str, wid: str, name: str, sport: str, text: str) -> dict:
    p = _path(root, pid, wid)
    name, text = _check(name, sport, text)
    rec = {**read_json(p), "name": name, "sport": sport, "text": text, "updated": now_iso()}
    write_json(p, rec)
    return {"id": wid, **rec}


def delete_workout(root: Path, pid: str, wid: str) -> None:
    _path(root, pid, wid).unlink()


def get_settings(root: Path, pid: str) -> Settings:
    p = profile_dir(root, pid) / "predict_settings.json"
    if not p.is_file():
        return Settings()
    known = {f.name for f in dataclasses.fields(Settings)}
    return Settings(**{k: None if v is None else float(v) for k, v in read_json(p).items() if k in known})


def set_settings(root: Path, pid: str, **changes) -> Settings:
    """Replace the given fields (SI units); each must be a positive number, or None for an optional field (a race
    pace then takes its default)."""
    s = dataclasses.replace(get_settings(root, pid), **{k: None if v is None else float(v) for k, v in changes.items()})
    for f in dataclasses.fields(s):
        v = getattr(s, f.name)
        if v is None and f.default is None:
            continue
        if v is None or not v > 0:
            raise ValueError(f"{f.name} must be more than zero")
    write_json(profile_dir(root, pid) / "predict_settings.json", dataclasses.asdict(s))
    return s


def _estimate(root: Path, pid: str, refresh: bool) -> tuple[str | None, dict, str | None, str | None]:
    """(fid, {race: s/m where the capability estimate reaches the distance}, what the estimate is, why there is none)
    under the current run fit (fid None without one). Kept in memory per profile and fit."""
    try:
        from mikes_app.store import efforts as SE
        from mikes_app.store import fits as F
    except ImportError:
        return None, {}, None, "stored fits are not available"
    fid = F.get_current(root, pid, "run")
    if fid is None:
        return None, {}, None, "no current run fit"
    key = (str(root), pid)
    with _ESTIMATES_LOCK:  # one computation at a time; the others then find it here
        hit = _ESTIMATES.get(key)
        if hit is not None and hit[0] == fid and not refresh:
            return hit
        try:
            cap, meta = SE.fit_capability(root, pid, fid)
        except (ValueError, LookupError, OSError):  # a fit without a grade factor, its files or its params
            cap = None
        if cap is None:
            _ESTIMATES[key] = (fid, {}, None, "no capability estimate under the current run fit")
        else:
            lo, hi = SE.fit_range(meta)
            dates = f"{lo.isoformat()} to {hi.isoformat()}" if lo else f"through {hi.isoformat()}"
            times = {k: cap.race(d)[0] for k, d in RACE_M.items()}
            paces = {k: t / RACE_M[k] for k, t in times.items() if np.isfinite(t)}
            _ESTIMATES[key] = (fid, paces, f"the capability estimate of fit {meta.get('name') or fid!r}, {dates}", None)
        return _ESTIMATES[key]


def race_defaults(root: Path, pid: str, threshold_pace: float, refresh: bool = False) -> dict[str, tuple]:
    """{race: (s/m, where it comes from)}: the pace a race pace left unset takes. That is the time the capability
    estimate gives for the distance under the current run fit, over the fit's dates and surface (as Best efforts
    shows it for the fit's date range), divided by the distance; else Riegel's rule from threshold pace. The
    estimate is computed once per profile and fit, and again with ``refresh``."""
    _, paces, source, why = _estimate(root, pid, refresh)
    out = {}
    for k, d in RACE_M.items():
        if k in paces:
            out[k] = (paces[k], f"{k} pace from {source}")
        else:
            because = why or f"{source} does not reach {k}"
            out[k] = (riegel_pace(threshold_pace, d), f"{k} pace from threshold pace (Riegel {RIEGEL:g}); {because}")
    return out


def resolved_settings(root: Path, pid: str) -> Settings:
    """The settings with each race pace left unset filled in (``race_defaults``)."""
    s = get_settings(root, pid)
    d = race_defaults(root, pid, s.threshold_pace)
    return dataclasses.replace(s, **{f"pace_{k}": d[k][0] for k in RACE_M if getattr(s, f"pace_{k}") is None})
