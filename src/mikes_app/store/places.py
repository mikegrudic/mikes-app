"""Place names of activity start points: ``profiles/<pid>/places.json``, written by the place_lookup job.

One entry per start cell, the start rounded to CELL_DIGITS decimals (about 100 m), so activities that start in the
same cell share one lookup::

    "41.420,-73.955": {"label": "Cold Spring, NY", "name": "<the service's full name>", "looked_up": "2026-12-05"}

A cell with no place there has ``"label": null, "result": "empty"``; one whose answer could not be used,
``"result": "failed"``. Those are tried again after EMPTY_RETRY_DAYS or FAILED_RETRY_DAYS; a found place never is.
The profile's ``profile.json`` records ``place_lookup``: true once the user has agreed to lookups, false if turned off.
"""

from datetime import date
from pathlib import Path

from mikes_app.store.fs import NotFound, profile_dir, read_json, write_json

CELL_DIGITS = 3
EMPTY_RETRY_DAYS = 90
FAILED_RETRY_DAYS = 7


def cache_path(root: Path, pid: str) -> Path:
    return profile_dir(root, pid) / "places.json"


def cell(lat, lon) -> str | None:
    """The rounded start, ``"41.420,-73.955"``; None without a position."""
    if lat is None or lon is None:
        return None
    parts = (f"{v:.{CELL_DIGITS}f}" for v in (lat, lon))
    return ",".join(x if float(x) else x.lstrip("-") for x in parts)  # no "-0.000"


def row_cell(row: dict) -> str | None:
    return cell(row.get("start_lat"), row.get("start_lon"))


def read(root: Path, pid: str) -> dict:
    try:
        out = read_json(cache_path(root, pid))
    except (NotFound, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def save(root: Path, pid: str, key: str, answer: dict | None, failed: str | None = None) -> dict:
    """Record the answer for a cell: {"label", "name"} for a place, None for none there, or a failure's reason."""
    entry = {"label": None, "name": None, "looked_up": date.today().isoformat()}
    if failed:
        entry.update(result="failed", reason=failed)
    elif answer:
        entry.update(label=answer["label"], name=answer.get("name") or answer["label"])
    else:
        entry["result"] = "empty"
    cache = read(root, pid)
    cache[key] = entry
    write_json(cache_path(root, pid), cache)
    return entry


def _due(entry: dict | None, today: date) -> bool:
    if entry is None:
        return True
    if entry.get("label"):
        return False
    days = FAILED_RETRY_DAYS if entry.get("result") == "failed" else EMPTY_RETRY_DAYS
    try:
        return (today - date.fromisoformat(entry["looked_up"])).days >= days
    except (KeyError, TypeError, ValueError):
        return True


def pending(root: Path, pid: str, rows: list[dict], today: date | None = None) -> list[str]:
    """Start cells of the rows with no answer yet, or a remembered failure or empty answer due again; in the
    rows' order."""
    today, cache, out = today or date.today(), read(root, pid), {}
    for r in rows:
        c = row_cell(r)
        if c and _due(cache.get(c), today):
            out[c] = None
    return list(out)


def fields(row: dict, cache: dict) -> dict:
    """What a listing shows of a row's place: ``place`` (short label), ``place_name`` (full name) and
    ``place_state``: "found", "none" (no GPS start), "pending" (not looked up), "empty" or "failed"."""
    c = row_cell(row)
    e = cache.get(c) if c else None
    if c is None:
        state = "none"
    elif e is None:
        state = "pending"
    else:
        state = "found" if e.get("label") else e.get("result", "empty")
    return {"place": (e or {}).get("label"), "place_name": (e or {}).get("name"), "place_state": state}


def consent(root: Path, pid: str) -> bool | None:
    """True once the user agreed to look up places, False if turned off, None if never asked."""
    v = read_json(profile_dir(root, pid) / "profile.json").get("place_lookup")
    return v if isinstance(v, bool) else None


def should_ask(root: Path, pid: str, new_rows: list[dict]) -> bool:
    """Whether the message reporting these new activities should ask to look up places: the profile has never
    answered, and at least one of them has a GPS start."""
    return consent(root, pid) is None and any(row_cell(r) for r in new_rows)


def set_consent(root: Path, pid: str, allow: bool) -> None:
    p = profile_dir(root, pid) / "profile.json"
    d = read_json(p)
    d["place_lookup"] = bool(allow)
    write_json(p, d)
