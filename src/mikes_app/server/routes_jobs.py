"""Background jobs: start, list, poll events, result, stop, kill."""

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel

from mikes_app.jobs.kinds import garmin_sync
from mikes_app.server import routes_places
from mikes_app.server.routes_activities import sync_blocker
from mikes_app.store import fits as F

router = APIRouter()


class JobCreate(BaseModel):
    kind: str
    params: dict = {}


@router.post("/api/p/{pid}/jobs", status_code=202)
def submit(pid: str, body: JobCreate, request: Request):
    runner = request.app.state.runner
    if body.kind in ("fit", "rolling_fit"):
        F.normalize_for(request.app.state.root, pid, body.params)  # ValueError: 400, before any work
    if body.kind == "garmin_sync":
        garmin_sync.check_params(body.params)  # ValueError: 400
        if why := sync_blocker(request.app.state.root, pid):
            raise HTTPException(409, why)  # never start a job that can only fail
    if body.kind == routes_places.KIND:
        routes_places.check_consent(request.app.state.root, pid)  # nothing is sent before the user agrees
    return runner.get(pid, runner.submit(pid, body.kind, body.params))


@router.get("/api/p/{pid}/jobs")
def list_jobs(pid: str, request: Request, active: bool = False):
    return {"jobs": request.app.state.runner.list_jobs(pid, active=active)}


@router.get("/api/p/{pid}/jobs/{jid}")
def get_job(pid: str, jid: str, request: Request):
    return request.app.state.runner.get(pid, jid)


@router.get("/api/p/{pid}/jobs/{jid}/events")
def job_events(pid: str, jid: str, request: Request, after: int = Query(0, ge=0)):
    events, nxt, status = request.app.state.runner.events(pid, jid, after)
    return {"events": events, "next": nxt, "status": status}


@router.get("/api/p/{pid}/jobs/{jid}/result")
def job_result(pid: str, jid: str, request: Request):
    path = request.app.state.runner.result_path(pid, jid)
    return Response(path.read_bytes(), media_type="application/json")


@router.post("/api/p/{pid}/jobs/{jid}/stop")
def stop_job(pid: str, jid: str, request: Request):
    return request.app.state.runner.stop(pid, jid)


@router.post("/api/p/{pid}/jobs/{jid}/kill")
def kill_job(pid: str, jid: str, request: Request):
    return request.app.state.runner.kill(pid, jid)
