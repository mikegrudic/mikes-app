"""Download new activities from Garmin Connect's Personal API into the profile's library.

Params (all optional): ``sports`` (["run", "ride"]), ``days_back`` (int; default: from a week before the newest
activity of that sport in the library, else 365 days of runs and every ride), ``sleep`` (s between downloads,
default 1).

Runs are every "running" activity; rides only virtual rides, the ones with the power data the ride model needs.
The key is the profile's ``secrets/garmin_api_key``, or the client library's own discovery when the profile is
set to use it. It is never logged or emitted. New sessions get their forecast error recorded under the current
fit (see ``store.fits.on_arrival``).

Events besides ``progress``: ``{"type": "downloaded", "id", "sport"}`` per file. Result: {"downloaded": {sport:
n}, "n_new", "present": n, "forecasts": [...], "refit": {sport: fit request} | null}.
"""

import fcntl
import io
import time
import zipfile
from datetime import date, datetime, timedelta

from mikes_app.store import activities as A
from mikes_app.store import fits as F

SEARCH = {"run": ("running", None), "ride": ("cycling", "virtual_ride")}  # (activity type, type key)
DEFAULT_DAYS = {"run": 365, "ride": None}
OVERLAP_DAYS = 7


def make_client(key):
    """An open GarminPersonalApiClient. key None: the library finds the key itself."""
    from garmin_personal_api import GarminPersonalApiClient, PersonalApiAuthenticator, resolve_api_key

    with PersonalApiAuthenticator() as auth:
        token = auth.obtain_token(key if key is not None else resolve_api_key())
    return GarminPersonalApiClient(token.access_token)


def activity_ids(client, activity_type, type_key, start_date):
    """IDs of matching activities, paging until a page brings nothing new. The search rejects subtypes such as
    virtual_ride, so it filters on the parent type and type_key narrows the results here."""
    dates = {"start_date": start_date, "end_date": date.today()} if start_date else {}
    seen, ids = set(), []
    while True:
        page = client.search_activities(start=len(seen), limit=100, activity_type=activity_type, **dates)
        new = [a for a in page or [] if str(a["activityId"]) not in seen]
        if not new:
            return ids
        seen.update(str(a["activityId"]) for a in new)
        ids += [str(a["activityId"]) for a in new if type_key in (None, a["activityType"]["typeKey"])]


def fit_member(data: bytes) -> bytes | None:
    """The .fit file inside a downloaded zip."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for name in zf.namelist():
            if name.lower().endswith(".fit"):
                return zf.read(name)
    return None


def start_date(root, pid, sport, days_back):
    if days_back is not None:
        return date.today() - timedelta(days=int(days_back)) if days_back else None
    rows = A.list_activities(root, pid, sport=sport)
    if rows and rows[0]["start"]:
        return datetime.fromisoformat(rows[0]["start"]).date() - timedelta(days=OVERLAP_DAYS)
    d = DEFAULT_DAYS[sport]
    return date.today() - timedelta(days=d) if d else None


def run(ctx):
    root, pid, p = ctx.data_root, ctx.pid, ctx.params
    sports = p.get("sports") or ["run", "ride"]
    if not set(sports) <= set(SEARCH):
        raise ValueError(f"sports must be among {list(SEARCH)}")
    sleep = float(p.get("sleep", 1.0))
    key = A.garmin_key(root, pid)
    lock_path = A.activities_dir(root, pid) / ".garmin-sync.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("another Garmin sync is running for this profile") from None
        ctx.emit({"type": "progress", "fraction": 0.0, "message": "signing in to Garmin"})
        present = A.present_ids(root, pid)
        downloaded, new_ids = {s: 0 for s in sports}, []
        with make_client(key) as client:
            for k, sport in enumerate(sports):
                since = start_date(root, pid, sport, p.get("days_back"))
                ctx.log(f"{sport}: searching since {since or 'the beginning'}")
                ids = [a for a in activity_ids(client, *SEARCH[sport], since) if a not in present]
                for j, aid in enumerate(ids):
                    if ctx.should_stop():
                        break
                    msg = f"{sport}s: {j + 1} of {len(ids)}"
                    ctx.emit({"type": "progress", "fraction": (k + j / max(1, len(ids))) / len(sports), "message": msg})
                    data = fit_member(client.download_activity(aid))
                    if data is None:
                        ctx.log(f"{aid}: no .fit in the download")
                        continue
                    A.add_raw(root, pid, aid, data)
                    present.add(aid)
                    new_ids.append(aid)
                    downloaded[sport] += 1
                    ctx.emit({"type": "downloaded", "id": aid, "sport": sport})
                    time.sleep(sleep)
    ctx.emit({"type": "progress", "fraction": 0.97, "message": "forecasting the new sessions"})
    arrival = F.on_arrival(root, pid, new_ids, log=ctx.log) if new_ids else {"forecasts": [], "refit": None}
    ctx.log(f"downloaded {downloaded}; {len(present) - len(new_ids)} already present")
    return {"downloaded": downloaded, "n_new": len(new_ids), "present": len(present) - len(new_ids), **arrival}
