"""Label the stretches of trail runs and routes road or trail from OpenStreetMap (``store.surface_labels``).

Labels every trail run and every route (but those a search found) that has no labels yet, or whose labels the
classifier or the map data has since changed, from the map data on this machine. With ``fetch`` and the profile's
agreement (``surface_labels.consent``), it then downloads from Overpass the tiles their uncovered stretches need,
one at a time, and labels again what the new tiles cover. Without vertmaxxer there is no map data, and nothing is
done. Each record is saved as it is made, so a stopped or failed run loses nothing; runs and routes added while it
runs are labelled before it ends.

Params: ``fetch`` (bool). Result: {"runs", "routes", "tiles", "summary"}.
"""

import fcntl
import time

from mikes_app.jobs import JobError
from mikes_app.store import osm as O
from mikes_app.store import surface_labels as L
from mikes_app.store.fs import NotFound, profile_dir

PAUSE_S = 1.0  # between Overpass requests
AGAIN = "Labels so far are kept; run Garmin > Look up trail maps… again"


def summary(n: dict, stopped: bool) -> str:
    if not any(n.values()):
        return "Every trail run and route is labelled already."
    parts = [f"{n[k]} {w if n[k] == 1 else w + 's'}" for k, w in (("runs", "trail run"), ("routes", "route")) if n[k]]
    out = ("Labelled " + " and ".join(parts)) if parts else "Nothing to label"
    if n["tiles"]:
        out += f"; downloaded {n['tiles']} map {'tile' if n['tiles'] == 1 else 'tiles'}"
    return ("Stopped. " if stopped else "") + out + "."


def run(ctx):
    root, pid = ctx.data_root, ctx.pid
    n = {"runs": 0, "routes": 0, "tiles": 0}
    try:
        from vertmaxxer import core  # noqa: F401  (its cache directory, as vertmaxxer itself has it)
    except ImportError:
        text = "Labelling surfaces needs the route finder's map data: install the app with the finder extra."
        ctx.log(text)
        return {**n, "summary": text}
    maps = O.MapData.for_profile(root, pid)
    fetch = bool((ctx.params or {}).get("fetch")) and L.consent(root, pid) is True
    with open(profile_dir(root, pid) / ".surface-labels.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise JobError("Surfaces are already being labelled for this profile.") from None
        tried: set[str] = set()
        while not ctx.should_stop():
            runs, routes = L.pending_runs(root, pid, maps), L.pending_routes(root, pid, maps)
            total = len(runs) + len(routes)
            for k, (what, item) in enumerate([("runs", a) for a in runs] + [("routes", r) for r in routes]):
                if ctx.should_stop():
                    break
                ctx.emit({"type": "progress", "fraction": k / max(total, 1),
                          "message": f"Labelling surfaces: {k + 1} of {total}"})  # fmt: skip
                try:
                    (L.label_run if what == "runs" else L.label_route)(root, pid, item, maps)
                except NotFound:  # deleted meanwhile
                    continue
                n[what] += 1
            if not fetch or ctx.should_stop():
                break
            # routes' tiles first, then labelled again before the trail runs' tiles
            todo = [t for t in L.needed(root, pid, maps, routes_only=True) if t not in tried]
            what = " for routes" if todo else ""
            todo = todo or [t for t in L.needed(root, pid, maps) if t not in tried]
            if not todo:
                break
            for k, tile in enumerate(todo):
                if ctx.should_stop():
                    break
                if k:
                    time.sleep(PAUSE_S)
                ctx.emit({"type": "progress", "fraction": k / len(todo),
                          "message": f"Downloading map tiles{what} from Overpass: {k + 1} of {len(todo)}"})  # fmt: skip
                tried.add(tile)
                try:
                    maps.fetch(tile)
                except O.MapError as e:
                    raise JobError(f"{e} {AGAIN} later.") from None
                except OSError as e:
                    raise JobError(f"Could not save map data ({e}). {AGAIN}.") from None
                n["tiles"] += 1
    text = summary(n, ctx.should_stop())
    ctx.emit({"type": "progress", "fraction": 1.0, "message": text})
    ctx.log(text)
    return {**n, "summary": text}
