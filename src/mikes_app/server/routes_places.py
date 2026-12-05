"""Where activities start: the user's agreement to look places up, and starting the place_lookup job."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from mikes_app.store import activities as A
from mikes_app.store import places as P
from mikes_app.store.profiles import get_profile

router = APIRouter()

KIND = "place_lookup"
# The first-time confirmation; the README says the same.
CONFIRM = (
    "To name the place each activity starts in, Mike's App sends its start position, rounded to about 100 m and "
    "nothing else about it, to OpenStreetMap Nominatim (nominatim.openstreetmap.org), one request per second."
)
NOT_AGREED = "Looking up places needs your agreement first: Garmin > Look up places…"


class Consent(BaseModel):
    allow: bool


class Lookup(BaseModel):
    auto: bool = False  # after a sync or import: does nothing unless the user has agreed


def places_out(root, pid: str) -> dict:
    get_profile(root, pid)
    return {"consent": P.consent(root, pid), "confirm": CONFIRM}


def check_consent(root, pid: str) -> None:
    if not P.consent(root, pid):
        raise HTTPException(409, NOT_AGREED)


def start_lookup(root, runner, pid: str, auto: bool = False) -> dict | None:
    """The place_lookup job: the one already running, or a new one when a start has no answer yet; None when there
    is nothing to look up, or for ``auto`` when the user has not agreed."""
    if auto and not P.consent(root, pid):
        return None
    check_consent(root, pid)
    active = next((j for j in runner.list_jobs(pid, active=True) if j["kind"] == KIND), None)
    if active:
        return active  # it looks up activities added while it runs too
    if not P.pending(root, pid, A.list_activities(root, pid)):
        return None
    return runner.get(pid, runner.submit(pid, KIND))


@router.get("/api/p/{pid}/places")
def places(pid: str, request: Request):
    return places_out(request.app.state.root, pid)


@router.put("/api/p/{pid}/places/consent")
def consent(pid: str, body: Consent, request: Request):
    root = request.app.state.root
    get_profile(root, pid)
    P.set_consent(root, pid, body.allow)
    return places_out(root, pid)


@router.post("/api/p/{pid}/places/lookup")
def lookup(pid: str, body: Lookup, request: Request):
    root = request.app.state.root
    get_profile(root, pid)
    return {"job": start_lookup(root, request.app.state.runner, pid, auto=body.auto), **places_out(root, pid)}
