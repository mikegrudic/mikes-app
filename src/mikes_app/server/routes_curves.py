"""Grade curves: built-in, imported and fitted; which ones are current for roads and trails."""

import tempfile
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile
from pydantic import BaseModel

from mikes_app.core.curves import GradeCurve
from mikes_app.store import curves as store
from mikes_app.store import routes as route_store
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


def used_str(n_searches: int, n_plans: int) -> str:
    """``2 searches, 1 plan``; empty when unused."""
    parts = [f"{n} {w}{'es' if w == 'search' and n != 1 else 's' if n != 1 else ''}"
             for n, w in ((n_searches, "search"), (n_plans, "plan")) if n]  # fmt: skip
    return ", ".join(parts)


@router.get("/api/p/{pid}/curves")
def list_curves(pid: str, request: Request):
    """Every curve, with how many searches and saved plans name each (``searches``, ``plans``, ``used_str``)."""
    root = request.app.state.root
    use = route_store.curve_use(root, pid)
    out = []
    for c in store.list_curves(root, pid):
        u = use.get(c["id"], {"searches": [], "plans": []})
        n_s, n_p = len(u["searches"]), len(u["plans"])
        out.append({**curve_out(c), "searches": n_s, "plans": n_p, "used_str": used_str(n_s, n_p)})
    return {"curves": out, "current": store.get_current(root, pid)}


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
    """Refused for a curve a search scored with, which planning that route as searched needs. Saved plans that
    chose it go back to the default, the model's curves."""
    root = request.app.state.root
    u = route_store.curve_use(root, pid).get(cid, {"searches": [], "plans": []})
    if u["searches"]:
        names = ", ".join(f"“{route_store.get_route(root, pid, r)['name']}”" for r in u["searches"])
        raise ValueError(f"A search scored routes with this grade adjustment, and planning them as searched needs it: "
                         f"{names}. Delete those routes first.")  # fmt: skip
    store.delete_curve(root, pid, cid)
    for rid, name in u["plans"]:
        plan = route_store.load_plan(root, pid, rid, name)
        route_store.save_plan(root, pid, rid, name, {**plan, "curve": None})
    return {"ok": True, "plans_reset": len(u["plans"])}
