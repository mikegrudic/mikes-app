"""Workout library and prediction settings of a profile.

``profiles/<pid>/workouts/<wid>.json`` = {name, sport, text, created, updated}; the text (core.workouts format)
is the stored form. ``profiles/<pid>/predict_settings.json`` holds core.workouts.Settings (SI units).
"""

import dataclasses
from pathlib import Path

from mikes_app.core.workouts import SPORTS, Settings, format_workout, parse_workout
from mikes_app.store.fs import NotFound, check_id, new_id, now_iso, profile_dir, read_json, write_json

SUMMARY_KEYS = ("id", "name", "sport", "created", "updated")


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
        raise ValueError("the workout has errors:\n" + "\n".join(f"line {n}: {m}" for n, m in errors))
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
    return Settings(**{k: float(v) for k, v in read_json(p).items() if k in known})


def set_settings(root: Path, pid: str, **changes) -> Settings:
    """Replace the given fields (SI units); each must be a positive number."""
    s = dataclasses.replace(get_settings(root, pid), **{k: float(v) for k, v in changes.items() if v is not None})
    for f in dataclasses.fields(s):
        if not getattr(s, f.name) > 0:
            raise ValueError(f"{f.name} must be more than zero")
    write_json(profile_dir(root, pid) / "predict_settings.json", dataclasses.asdict(s))
    return s
