"""Grade curves: built-in, imported and fitted; which ones are current for roads and trails."""

import tempfile
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile
from pydantic import BaseModel

from mikes_app.core.curves import GradeCurve
from mikes_app.store import curves as store
from mikes_app.store.fs import profile_dir

router = APIRouter()


class CurrentPatch(BaseModel):
    road: str | None = None
    trail: str | None = None


def support_str(lo: float, hi: float) -> str:
    """``-12% to +16%``"""
    return f"{lo:+.0f}% to {hi:+.0f}%".replace("+0%", "0%").replace("-0%", "0%")


def curve_out(c: dict) -> dict:
    return {**c, "support_str": support_str(*c["support"])}


@router.get("/api/p/{pid}/curves")
def list_curves(pid: str, request: Request):
    root = request.app.state.root
    return {"curves": [curve_out(c) for c in store.list_curves(root, pid)], "current": store.get_current(root, pid)}


@router.post("/api/p/{pid}/curves")
def import_curve(
    pid: str,
    request: Request,
    file: UploadFile = File(...),
    name: str | None = Form(None),
    surface: str | None = Form(None),
):
    root = request.app.state.root
    profile_dir(root, pid)
    stem = Path(file.filename or "curve").stem or "curve"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"{stem}.dat"
        path.write_bytes(file.file.read())
        try:
            curve = GradeCurve.load(path)
        except ValueError as e:
            msg = str(e).replace(f"{path}: ", "").replace(str(path), "the file")
            raise ValueError(f"Could not read the grade table {file.filename!r}: {msg}") from e
    name = (name or "").strip() or curve.meta.get("name") or stem
    surface = (surface or "").strip() or curve.meta.get("surface") or None
    return curve_out(store.add_curve(root, pid, curve, name, "imported", surface))


# Registered before the {cid} routes so "current" is not taken for an id.
@router.put("/api/p/{pid}/curves/current")
def set_current(pid: str, body: CurrentPatch, request: Request):
    return store.set_current(request.app.state.root, pid, road=body.road, trail=body.trail)


@router.delete("/api/p/{pid}/curves/{cid}")
def delete_curve(pid: str, cid: str, request: Request):
    store.delete_curve(request.app.state.root, pid, cid)
    return {"ok": True}
