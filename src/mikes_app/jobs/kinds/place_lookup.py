"""Name the place each activity starts in: one OpenStreetMap Nominatim reverse lookup per start cell with no answer
yet (``store.places``), at most one request per second, shared with the map's place search.

Each answer is saved as it arrives, so a stopped or failed run loses nothing and the next one carries on. Activities
added while it runs are looked up before it ends. A refusal (HTTP 429 or 403), a server error or no connection ends
the job at once with a message; an answer that cannot be used is remembered as failed for that cell only.

Result: {"looked_up", "found", "empty", "failed", "summary"}.
"""

import fcntl
from urllib.error import HTTPError

from mikes_app.jobs import JobError
from mikes_app.server import routes_geocode as G
from mikes_app.store import activities as A
from mikes_app.store import places as P
from mikes_app.store.fs import profile_dir

AGAIN = "Places found so far are kept; run Garmin > Look up places… again"


def explain(e: OSError) -> JobError:
    """The message, saying what to do next, for a request that ended the job."""
    if isinstance(e, HTTPError):
        if e.code == 429:
            return JobError(f"OpenStreetMap Nominatim is limiting requests (HTTP 429). {AGAIN} later.")
        if e.code == 403:
            return JobError(f"OpenStreetMap Nominatim refused the request (HTTP 403). {AGAIN} later.")
        return JobError(f"OpenStreetMap Nominatim answered HTTP {e.code}. {AGAIN} later.")
    reason = getattr(e, "reason", None) or e
    return JobError(f"Could not reach OpenStreetMap Nominatim ({reason}). {AGAIN} when online.")


def ends_job(e: HTTPError) -> bool:
    """A refusal or server trouble ends the job; any other HTTP error is about the one cell."""
    return e.code in (403, 429) or e.code >= 500


def summary(n: dict, stopped: bool) -> str:
    if not n["looked_up"]:
        return "Every activity's start has been looked up already."
    out = f"Looked up {n['looked_up']} {'place' if n['looked_up'] == 1 else 'places'}: {n['found']} named"
    out += "".join(f", {n[k]} {k}" for k in ("empty", "failed") if n[k])
    return ("Stopped. " if stopped else "") + out + "."


def run(ctx):
    root, pid = ctx.data_root, ctx.pid
    n = {"looked_up": 0, "found": 0, "empty": 0, "failed": 0}
    with open(profile_dir(root, pid) / ".place-lookup.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise JobError("Places are already being looked up for this profile.") from None
        tried: set[str] = set()
        while not ctx.should_stop():
            todo = [c for c in P.pending(root, pid, A.list_activities(root, pid)) if c not in tried]
            if not todo:
                break
            total = len(tried) + len(todo)
            for c in todo:
                if ctx.should_stop():
                    break
                k = len(tried)
                ctx.emit(
                    {"type": "progress", "fraction": k / total, "message": f"Looking up places: {k + 1} of {total}"}
                )
                tried.add(c)
                try:
                    answer = G.reverse(c)
                except HTTPError as e:
                    if ends_job(e):
                        raise explain(e) from None
                    P.save(root, pid, c, None, failed=f"HTTP {e.code}")
                    n["failed"] += 1
                except OSError as e:  # URLError, a timeout, a refused connection
                    raise explain(e) from None
                except (ValueError, KeyError, TypeError) as e:
                    P.save(root, pid, c, None, failed=f"unreadable answer ({type(e).__name__})")
                    n["failed"] += 1
                else:
                    P.save(root, pid, c, answer)
                    n["found" if answer else "empty"] += 1
                n["looked_up"] += 1
    text = summary(n, ctx.should_stop())
    ctx.emit({"type": "progress", "fraction": 1.0, "message": text})
    ctx.log(text)
    return {**n, "summary": text}
