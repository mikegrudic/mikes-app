"""Road and trail stretches of trail runs and routes: the user's agreement to fetch map tiles, and starting the
surface_labels job."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from mikes_app.store import osm as O
from mikes_app.store import surface_labels as L
from mikes_app.store.profiles import get_profile

router = APIRouter()

KIND = "surface_labels"
# The first-time confirmation; docs/data-and-privacy.md says the same.
CONFIRM = (
    "To find where your trail runs and routes are on road and where on trail, Mike's App downloads OpenStreetMap's "
    "roads and trails from Overpass (overpass-api.de, or its mirror overpass.openstreetmap.fr), one map tile at a "
    "time, each about 4 km square. A request names the tile's corners and the kinds of way wanted, nothing about a "
    "run or route. Map data already on this computer, such as the route finder's, is used without asking."
)
NOT_AGREED = "Downloading map tiles needs your agreement first: Garmin > Look up trail maps…"


class Consent(BaseModel):
    allow: bool


class Label(BaseModel):
    fetch: bool = False  # also download missing tiles, when the user has agreed to that
    ask: bool = False  # a request from the menu: refuse without the agreement instead of labelling from cache only


def surfaces_out(root, pid: str) -> dict:
    get_profile(root, pid)
    return {"consent": L.consent(root, pid), "confirm": CONFIRM, "available": O.cache_dir() is not None}


def start_labels(root, runner, pid: str, fetch: bool = False) -> dict | None:
    """The surface_labels job: the one already running, or a new one when a trail run or route needs labels, or,
    with ``fetch`` and the user's agreement, a tile; None when there is nothing to do or no map data here."""
    maps = O.MapData.for_profile(root, pid)
    if maps is None:
        return None
    fetch = fetch and L.consent(root, pid) is True
    active = next((j for j in runner.list_jobs(pid, active=True) if j["kind"] == KIND), None)
    if active:
        return active  # it labels what arrives while it runs too
    rows = L.A.list_activities(root, pid, sport="run")
    todo = L.pending_runs(root, pid, maps, rows) or L.pending_routes(root, pid, maps)
    if not todo and not (fetch and L.needed(root, pid, maps, rows)):
        return None
    return runner.get(pid, runner.submit(pid, KIND, {"fetch": fetch}))


@router.get("/api/p/{pid}/surfaces")
def surfaces(pid: str, request: Request):
    return surfaces_out(request.app.state.root, pid)


@router.put("/api/p/{pid}/surfaces/consent")
def consent(pid: str, body: Consent, request: Request):
    root = request.app.state.root
    get_profile(root, pid)
    L.set_consent(root, pid, body.allow)
    return surfaces_out(root, pid)


@router.post("/api/p/{pid}/surfaces/label")
def label(pid: str, body: Label, request: Request):
    root = request.app.state.root
    get_profile(root, pid)
    if body.ask and not L.consent(root, pid):
        raise HTTPException(409, NOT_AGREED)
    job = start_labels(root, request.app.state.runner, pid, fetch=body.fetch)
    return {"job": job, **surfaces_out(root, pid)}
