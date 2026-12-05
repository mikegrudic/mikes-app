"""Profiles: one directory per athlete, ``profiles/<pid>/profile.json`` = {name, units, created}."""

import re
from pathlib import Path

from hrmodel.sessions import SPEEDS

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


# What a profile sets once for everything that uses it: lengths (m) and one choice.
SETTINGS = {
    "route_smooth_m": 30.0,  # route elevation smoothing: the planner and the route list's gain
    "search_smooth_m": 50.0,  # vertmaxxer's smooth_m
    "grade_half_m": 20.0,  # half-width of the window turning recorded altitude into grade for the running model
    "speed": "distance",  # the running model's speed: the watch's speed channel, or from distance (hrmodel SPEEDS)
}
SETTING_LIMITS = {"route_smooth_m": (0.0, 5000.0), "search_smooth_m": (0.0, 5000.0), "grade_half_m": (1.0, 1000.0)}
SETTING_CHOICES = {"speed": SPEEDS}


def get_settings(root: Path, pid: str) -> dict:
    saved = read_json(profile_dir(root, pid) / "profile.json").get("settings", {})
    return {k: saved.get(k, v) if k in SETTING_CHOICES else float(saved.get(k, v)) for k, v in SETTINGS.items()}


def update_settings(root: Path, pid: str, **values) -> dict:
    """Set some of SETTINGS; None leaves a value as it is."""
    d = profile_dir(root, pid)
    p = read_json(d / "profile.json")
    cur = {**SETTINGS, **p.get("settings", {})}
    for k, v in values.items():
        if k not in SETTINGS:
            raise ValueError(f"unknown setting {k!r}")
        if v is None:
            continue
        if k in SETTING_CHOICES:
            if v not in SETTING_CHOICES[k]:
                raise ValueError(f"{k} must be one of {', '.join(SETTING_CHOICES[k])}, not {v!r}")
            cur[k] = v
            continue
        lo, hi = SETTING_LIMITS[k]
        if not lo <= float(v) <= hi:
            raise ValueError(f"{k} must be between {lo:g} and {hi:g} m, not {v!r}")
        cur[k] = float(v)
    p["settings"] = cur
    write_json(d / "profile.json", p)
    return get_settings(root, pid)
