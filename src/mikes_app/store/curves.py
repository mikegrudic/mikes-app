"""Grade-curve library: ``profiles/<pid>/curves/<cid>.dat`` plus the built-ins, and which curve is current for
roads and for trails (``curves/current.json``).

A stored curve is a ``GradeCurve`` file whose meta carries name, kind ("imported" | "fitted"), surface and
created; its first two columns are what vertmaxxer reads. A fitted curve published before curves stored their fit's
formula (meta ``form``) takes it from the fit while that exists.
"""

import os
import tempfile
from pathlib import Path

import numpy as np

from mikes_app.core.curves import BUILTINS, GradeCurve, for_search, form_values
from mikes_app.store.fs import NotFound, check_id, new_id, now_iso, profile_dir, read_json, write_json

BUILTIN = BUILTINS
KINDS = ("imported", "fitted")
SURFACES = ("road", "trail")
DEFAULT_CURRENT = {"road": "strava", "trail": "strava"}


def curves_dir(root: Path, pid: str) -> Path:
    return profile_dir(root, pid) / "curves"


def _path(root: Path, pid: str, cid: str) -> Path:
    p = curves_dir(root, pid) / f"{check_id(cid, 'curve id')}.dat"
    if not p.is_file():
        raise NotFound(f"no grade adjustment {cid!r}")
    return p


def _check_surface(surface):
    if surface not in (None, *SURFACES):
        raise ValueError(f"surface must be one of {SURFACES} or empty, not {surface!r}")
    return surface


def describe(cid: str, curve: GradeCurve) -> dict:
    """Curve summary: id, name, kind, surface, n_draws, support, created."""
    meta = curve.meta
    builtin = cid in BUILTIN
    return {
        "id": cid,
        "name": {"strava": "Strava", "minetti": "Minetti 2002", "garmin": "Garmin"}[cid] if builtin else curve.name,
        "kind": "builtin" if builtin else meta.get("kind", "imported"),
        "surface": None if builtin else meta.get("surface"),
        "n_draws": 0 if curve.draws is None else len(curve.draws),
        "support": list(curve.support),
        "created": None if builtin else meta.get("created"),
    }


def list_curves(root: Path, pid: str) -> list[dict]:
    """Built-ins first, then stored curves, newest first."""
    out = [describe(c, GradeCurve.load(c)) for c in BUILTIN]
    d = curves_dir(root, pid)
    if d.is_dir():
        # ids are creation timestamps, so name order is creation order
        for p in sorted(d.glob("*.dat"), reverse=True):
            try:
                out.append(describe(p.stem, GradeCurve.load(p)))
            except ValueError:
                continue  # an unreadable file someone dropped in by hand is not listed
    return out


def load_curve(root: Path, pid: str, cid: str) -> GradeCurve:
    """A built-in by name, or a stored curve by id."""
    if cid in BUILTIN:
        return GradeCurve.load(cid)
    curve = GradeCurve.load(_path(root, pid, cid))
    if curve.meta.get("kind") == "fitted" and "form" not in curve.meta:
        form = _form_from_fit(root, pid, curve)
        if form is not None:
            curve.meta["form"] = form
    return curve


def _form_from_fit(root: Path, pid: str, curve: GradeCurve) -> dict | None:
    """The formula of the fit a curve was published from, when the fit still exists and gives the curve's table."""
    from mikes_app.store import fits as F

    try:
        fit = F.load_fit(root, pid, curve.meta["fit_id"])
    except (KeyError, LookupError, ValueError, OSError):
        return None
    form = F.curve_form(fit, curve.meta.get("fit_curve", "road"))
    if form is None:
        return None
    own = form_values([form["a"], form["b"], form["c"]], curve.grade, form["floor"], form["type"])
    return form if np.allclose(own, curve.f, rtol=1e-9, atol=0) else None


def _save_atomic(curve: GradeCurve, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)
    try:
        curve.save(tmp)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def add_curve(root: Path, pid: str, curve: GradeCurve, name: str, kind: str, surface: str | None = None) -> dict:
    """Store ``curve`` under a new id and return its summary."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, not {kind!r}")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("a grade adjustment needs a name")
    _check_surface(surface)
    meta = {**curve.meta, "name": name.strip(), "kind": kind, "surface": surface, "created": now_iso()}
    stored = GradeCurve(grade=curve.grade, f=curve.f, sd=curve.sd, minutes=curve.minutes, draws=curve.draws, meta=meta)
    d = curves_dir(root, pid)
    while True:
        cid = new_id()
        if not (d / f"{cid}.dat").exists():
            break
    _save_atomic(stored, d / f"{cid}.dat")
    return describe(cid, GradeCurve.load(d / f"{cid}.dat"))


def delete_curve(root: Path, pid: str, cid: str) -> None:
    """Built-ins cannot be deleted. A deleted curve that was current is replaced by Strava's."""
    if cid in BUILTIN:
        raise ValueError(f"{cid!r} is built in and cannot be deleted")
    _path(root, pid, cid).unlink()
    cur = get_current(root, pid)
    if cid in cur.values():
        write_json(curves_dir(root, pid) / "current.json", {k: "strava" if v == cid else v for k, v in cur.items()})


def write_table(root: Path, pid: str, cid: str, path) -> None:
    """Any curve as a table file whose first two columns are (grade %, factor), for vertmaxxer (``for_search``)."""
    write_search_table(load_curve(root, pid, cid), path)


def write_search_table(curve: GradeCurve, path, scale: float = 1.0) -> None:
    """``curve`` as vertmaxxer reads it (``for_search``) in a table file, its factors times ``scale``."""
    table = for_search(curve)
    if scale != 1.0:
        table = GradeCurve(grade=table.grade, f=table.f * scale, meta=table.meta, name=table.name)
    _save_atomic(table, Path(path))


def get_current(root: Path, pid: str) -> dict:
    """{"road": cid, "trail": cid}; a slot whose curve has gone falls back to Strava's."""
    d = curves_dir(root, pid)
    try:
        saved = read_json(d / "current.json")
    except NotFound:
        saved = {}
    out = dict(DEFAULT_CURRENT)
    for k in SURFACES:
        cid = saved.get(k)
        if cid in BUILTIN or (isinstance(cid, str) and (d / f"{cid}.dat").is_file()):
            out[k] = cid
    return out


def set_current(root: Path, pid: str, road: str | None = None, trail: str | None = None) -> dict:
    cur = get_current(root, pid)
    for k, cid in (("road", road), ("trail", trail)):
        if cid is not None:
            if cid not in BUILTIN:
                _path(root, pid, cid)  # must exist
            cur[k] = cid
    write_json(curves_dir(root, pid) / "current.json", cur)
    return cur
