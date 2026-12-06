"""Help > About: what is installed, the update check, the update job and the restart."""

import threading

from fastapi import APIRouter, HTTPException, Request

from mikes_app import restart, updates
from mikes_app.store.profiles import list_profiles

router = APIRouter()

UPDATE_KIND = "app_update"
QUIT_DELAY_S = 0.5  # lets the answer reach the page before the server stops

HOWTO = {
    updates.EDITABLE: "This is a development checkout. To update it, run `git pull` in it, then `uv sync` (or "
    + "reinstall your editable hrmodel and vertmaxxer, as Development in the documentation says), and restart.",
    updates.OTHER: "This copy was not installed with `uv tool install`; update it the way it was installed.",
}


def busy_jobs(request: Request) -> list[str]:
    """The queued and running jobs of every profile, as "kind (profile)"."""
    names = {p["id"]: p["name"] for p in list_profiles(request.app.state.root)}
    return [
        f"{j['kind']} ({names.get(j['profile'], j['profile'])})" for j in request.app.state.runner.active_everywhere()
    ]


@router.get("/api/about")
def about(request: Request):
    """What this server runs (as it was when it started), and ``pending``: what is installed now, when an update
    has changed it since."""
    running = request.app.state.install
    now = updates.install_info()
    changed = (now["version"], now["commit"]) != (running["version"], running["commit"])
    return {
        **running,
        "pending": {"version": now["version"], "commit": now["commit"]} if changed else None,
        "can_update": running["kind"] == updates.UV_TOOL,
        "can_restart": request.app.state.relaunch is not None,
        "howto": HOWTO.get(running["kind"]),
    }


@router.post("/api/updates/check")
def check_updates(request: Request):
    """Contacts GitHub; only ever on the user's click."""
    info = updates.install_info()
    if not info["commit"]:
        raise HTTPException(409, "This copy does not record which commit it is, so it cannot be compared with GitHub.")
    try:
        out = updates.check(info["commit"], info["version"] or "unknown")
    except updates.CheckFailed as e:
        raise HTTPException(502, f"Could not check for updates: {e}.") from None
    return {**out, "commit": info["commit"]}


@router.post("/api/p/{pid}/update", status_code=202)
def update(pid: str, request: Request):
    """Start the update job (``uv tool upgrade``) in profile ``pid``, whose status bar then shows it."""
    info = updates.install_info()
    if info["kind"] != updates.UV_TOOL:
        raise HTTPException(409, HOWTO[info["kind"]])
    if not updates.find_uv():
        raise HTTPException(409, "uv was not found on PATH or in ~/.local/bin.")
    if busy := busy_jobs(request):  # an update replaces the code under them
        raise HTTPException(409, f"Jobs are running: {', '.join(busy)}. Update once they have finished.")
    runner = request.app.state.runner
    return runner.get(pid, runner.submit(pid, UPDATE_KIND, {}))


@router.post("/api/restart")
def restart_app(request: Request):
    """Close the window or stop the server, and start the app again on the same port. Refused while jobs run."""
    state = request.app.state
    relaunch: restart.Relaunch | None = state.relaunch
    if relaunch is None:
        raise HTTPException(409, "This server was not started by the mikes-app command, so it cannot restart itself.")
    if getattr(state, "restart_helper", None) is not None:
        raise HTTPException(409, "The app is already restarting.")
    if busy := busy_jobs(request):
        raise HTTPException(409, f"Jobs are running: {', '.join(busy)}. Restart once they have finished.")
    log = state.root / restart.LOG_FILE
    state.restart_helper = restart.spawn(relaunch.argv, relaunch.host, relaunch.port, log)
    print(f"restarting: the app carries on as process {state.restart_helper.pid}, its output in {log}", flush=True)
    threading.Timer(QUIT_DELAY_S, relaunch.quit).start()
    return {"restarting": True, "instance": state.instance}
