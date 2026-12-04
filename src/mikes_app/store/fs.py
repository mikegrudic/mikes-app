"""Data-root layout, id validation, ids and atomic file writes.

Layout under the data root (``MIKES_APP_HOME``, default ``~/mikes-app-data``)::

    profiles/<pid>/profile.json
    profiles/<pid>/routes/<rid>/{route.gpx, meta.json, track.npz, plans/<name>.json}
    profiles/<pid>/jobs/<jid>/{request.json, job.json, events.jsonl, log.txt, result.json, STOP}
"""

import json
import os
import re
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from mikes_app.server.jsonutil import dumps

DEFAULT_ROOT = "~/mikes-app-data"

_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}")


class NotFound(LookupError):
    pass


class InvalidId(ValueError):
    pass


def data_root(path=None) -> Path:
    """Explicit path, else ``MIKES_APP_HOME``, else ``~/mikes-app-data``. Created if missing."""
    root = Path(path or os.environ.get("MIKES_APP_HOME") or DEFAULT_ROOT).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def check_id(value: str, what: str = "id") -> str:
    """Return ``value`` if it is a safe single path component (lowercase slug), else raise InvalidId."""
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise InvalidId(f"invalid {what}: {value!r}")
    return value


def check_name(value: str, what: str = "name") -> str:
    """Looser than check_id for user-chosen file names (plans): letters, digits, space, _ . -"""
    if not isinstance(value, str) or not _NAME_RE.fullmatch(value) or ".." in value:
        raise InvalidId(f"invalid {what}: {value!r}")
    return value


def profiles_dir(root: Path) -> Path:
    return Path(root) / "profiles"


def profile_dir(root: Path, pid: str) -> Path:
    """Directory of an existing profile; NotFound if there is none."""
    d = profiles_dir(root) / check_id(pid, "profile id")
    if not (d / "profile.json").is_file():
        raise NotFound(f"no profile {pid!r}")
    return d


def jobs_dir(root: Path, pid: str) -> Path:
    return profile_dir(root, pid) / "jobs"


def routes_dir(root: Path, pid: str) -> Path:
    return profile_dir(root, pid) / "routes"


_id_lock = threading.Lock()
_last_us = 0


def new_id() -> str:
    """UTC timestamp to the microsecond, e.g. ``20261204-225612-123456``; sorts in creation order."""
    global _last_us
    with _id_lock:
        # strictly increasing within the process, even if the clock repeats or steps back
        us = max(time.time_ns() // 1000, _last_us + 1)
        _last_us = us
    t = datetime.fromtimestamp(us // 1_000_000, UTC)
    return f"{t:%Y%m%d-%H%M%S}-{us % 1_000_000:06d}"


def make_unique_dir(parent: Path) -> tuple[str, Path]:
    """Create ``parent/<new_id()>``; mkdir without exist_ok makes concurrent writers (other processes) safe."""
    parent.mkdir(parents=True, exist_ok=True)
    while True:
        i = new_id()
        try:
            (parent / i).mkdir()
            return i, parent / i
        except FileExistsError:
            continue


def now_iso() -> str:
    """Local time with UTC offset, to the second."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def write_bytes(path: Path, data: bytes) -> None:
    """Atomic: readers see the old file or the new one, never a partial write."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def write_json(path: Path, obj) -> None:
    """Atomic JSON write; numpy values are converted and NaN becomes null."""
    write_bytes(path, (dumps(obj, indent=1) + "\n").encode())


def read_json(path: Path):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        raise NotFound(f"missing {Path(path).name}") from None
