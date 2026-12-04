"""Profiles: one directory per athlete, ``profiles/<pid>/profile.json`` = {name, units, created}."""

import re
from pathlib import Path

from mikes_app.store.fs import (
    check_id,
    now_iso,
    profile_dir,
    profiles_dir,
    read_json,
    write_json,
)

UNITS = ("imperial", "metric")


def _check_units(units: str) -> str:
    if units not in UNITS:
        raise ValueError(f"units must be one of {UNITS}, not {units!r}")
    return units


def _check_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name must be a non-empty string")
    return name.strip()


def _load(d: Path) -> dict:
    p = read_json(d / "profile.json")
    return {"id": d.name, "name": p["name"], "units": p["units"], "created": p["created"]}


def create_profile(root: Path, name: str, pid: str | None = None, units: str = "imperial") -> dict:
    """New profile; the id is ``pid`` if given, else a slug of ``name`` made unique with a numeric suffix."""
    name, units = _check_name(name), _check_units(units)
    parent = profiles_dir(root)
    parent.mkdir(parents=True, exist_ok=True)
    if pid is not None:
        candidates = [check_id(pid, "profile id")]
    else:
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:56] or "profile"
        candidates = [base] + [f"{base}-{k}" for k in range(2, 1000)]
    for c in candidates:
        try:
            (parent / c).mkdir()
        except FileExistsError:
            continue
        write_json(parent / c / "profile.json", {"name": name, "units": units, "created": now_iso()})
        return _load(parent / c)
    raise ValueError(f"profile id {candidates[0]!r} is taken")


def list_profiles(root: Path) -> list[dict]:
    parent = profiles_dir(root)
    if not parent.is_dir():
        return []
    return [_load(d) for d in sorted(parent.iterdir()) if (d / "profile.json").is_file()]


def get_profile(root: Path, pid: str) -> dict:
    return _load(profile_dir(root, pid))


def update_profile(root: Path, pid: str, name: str | None = None, units: str | None = None) -> dict:
    d = profile_dir(root, pid)
    p = read_json(d / "profile.json")
    if name is not None:
        p["name"] = _check_name(name)
    if units is not None:
        p["units"] = _check_units(units)
    write_json(d / "profile.json", p)
    return _load(d)
