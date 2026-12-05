"""Download new activities from Garmin Connect's Personal API into the profile's library.

Params (all optional): ``sports`` (["run", "ride"]), ``days_back`` (int; default: from a week before the newest
activity of that sport in the library, else 365 days of runs and every ride), ``sleep`` (s between downloads,
default 1).

Runs are every "running" activity; rides only virtual rides, the ones with the power data the ride model needs.
The key is the profile's ``secrets/garmin_api_key`` and its bearer token is cached beside it; neither is ever
logged or emitted. New sessions get their forecast error recorded under the current fit (see
``store.fits.on_arrival``). Failures talking to Garmin end the job with a message saying what to do next.

Events besides ``progress``: ``{"type": "found", "sport", "found", "new"}`` per sport after its search, and
``{"type": "downloaded", "id", "sport"}`` per file. Result: {"downloaded": {sport: n}, "found": {sport: n}, "n_new",
"present": n, "skipped": n, "summary": str, "forecasts": [...], "refit": {sport: fit request} | null}.
"""

import fcntl
import io
import time
import zipfile
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from mikes_app.jobs import JobError
from mikes_app.store import activities as A
from mikes_app.store import fits as F

SEARCH = {"run": ("running", None), "ride": ("cycling", "virtual_ride")}  # (activity type, type key)
NOUN = {"run": ("run", "runs"), "ride": ("virtual ride", "virtual rides")}
DEFAULT_DAYS = {"run": 365, "ride": None}
OVERLAP_DAYS = 7
PAGE = 100
RATE_LIMIT_WAITS = (30, 120)  # s to wait after each HTTP 429 before trying again


def make_client(key, token_cache):
    """An open GarminPersonalApiClient, the key exchanged for a bearer token that is cached in ``token_cache``."""
    from garmin_personal_api import GarminPersonalApiClient, PersonalApiAuthenticator

    with PersonalApiAuthenticator(bearer_token_cache_file=token_cache) as auth:
        token = auth.obtain_token(key)
    return GarminPersonalApiClient(token.access_token)


def activity_ids(search, activity_type, type_key, start_date):
    """IDs of matching activities, paging until a page brings nothing new. The search rejects subtypes such as
    virtual_ride, so it filters on the parent type and type_key narrows the results here."""
    dates = {"start_date": start_date, "end_date": date.today()} if start_date else {}
    seen, ids = set(), []
    while True:
        page = search(start=len(seen), limit=PAGE, activity_type=activity_type, **dates)
        new = [a for a in page or [] if str(a["activityId"]) not in seen]
        if not new:
            return ids
        seen.update(str(a["activityId"]) for a in new)
        ids += [str(a["activityId"]) for a in new if type_key in (None, a["activityType"]["typeKey"])]


def fit_member(data: bytes) -> bytes | None:
    """The .fit file in a download: a zip as Garmin sends it, or a bare FIT file."""
    if data[8:12] == b".FIT":
        return data
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for name in zf.namelist():
                if name.lower().endswith(".fit"):
                    return zf.read(name)
    except zipfile.BadZipFile:
        pass
    return None


def start_date(root, pid, sport, days_back):
    if days_back is not None:
        return date.today() - timedelta(days=int(days_back)) if days_back else None
    rows = A.list_activities(root, pid, sport=sport)
    if rows and rows[0]["start"]:
        return datetime.fromisoformat(rows[0]["start"]).date() - timedelta(days=OVERLAP_DAYS)
    d = DEFAULT_DAYS[sport]
    return date.today() - timedelta(days=d) if d else None


def status_code(e) -> int | None:
    return getattr(e, "status_code", None)


def explain(e: Exception) -> JobError | None:
    """The user's message, saying what to do next, for a failure talking to Garmin; None for any other error."""
    import requests
    from garmin_personal_api import GarminPersonalApiError, HttpError

    if isinstance(e, HttpError):
        s = e.status_code
        if s in (401, 403):
            return JobError(
                f"Garmin rejected this profile's key (HTTP {s}); it may have expired or been revoked. Create a new "
                + f"one at {A.GARMIN_KEY_PAGE} and replace the stored key with Garmin > Sync…"
            )
        if s == 429:
            return JobError(
                "Garmin is limiting requests (HTTP 429). Wait a while and sync again; what was downloaded is kept."
            )
        if s >= 500:
            return JobError(f"Garmin Connect had a server error (HTTP {s}). Sync again later.")
        return JobError(f"Garmin Connect answered HTTP {s} to {e.method} {urlsplit(e.url).path}. Sync again later.")
    if isinstance(e, requests.Timeout):
        return JobError("Garmin Connect did not answer in time. Check the internet connection and sync again.")
    if isinstance(e, requests.ConnectionError):
        return JobError("Could not reach Garmin Connect. Check the internet connection and sync again.")
    if isinstance(e, requests.RequestException):
        return JobError(f"The connection to Garmin Connect failed ({type(e).__name__}). Sync again later.")
    if isinstance(e, GarminPersonalApiError):
        return JobError(f"Garmin sync failed: {e} Check the key at {A.GARMIN_KEY_PAGE}.")
    return None


def run(ctx):
    root, pid, p = ctx.data_root, ctx.pid, ctx.params
    sports = p.get("sports") or ["run", "ride"]
    if not set(sports) <= set(SEARCH):
        raise ValueError(f"sports must be among {list(SEARCH)}")
    sleep = float(p.get("sleep", 1.0))
    try:
        key = A.garmin_key(root, pid)
    except ValueError as e:
        raise JobError(str(e)) from None

    def progress(fraction, message):
        ctx.emit({"type": "progress", "fraction": fraction, "message": message})

    def patiently(fn, *args, **kw):
        """fn(*args, **kw), waiting and trying again when Garmin answers HTTP 429."""
        for wait in (*RATE_LIMIT_WAITS, None):
            try:
                return fn(*args, **kw)
            except Exception as e:
                if wait is None or status_code(e) != 429:
                    raise
            ctx.emit({"type": "progress", "message": f"Garmin asked for fewer requests; trying again in {wait} s"})
            for _ in range(wait):
                if ctx.should_stop():
                    break
                time.sleep(1)

    def download(client, aid) -> bytes | None:
        """The activity's FIT file; None (logged) when Garmin has no file for it, as for a manual entry."""
        from garmin_personal_api import GarminPersonalApiError, HttpError

        try:
            data = fit_member(patiently(client.download_activity, aid))
        except HttpError as e:
            if e.status_code != 404:
                raise
            data = None
        except GarminPersonalApiError:  # an empty file
            data = None
        if data is None:
            ctx.log(f"{aid}: no FIT file to download; skipped")
        return data

    lock_path = A.activities_dir(root, pid) / ".garmin-sync.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise JobError("Another Garmin sync is running for this profile; wait for it to finish.") from None
        progress(0.0, "Signing in to Garmin Connect")
        present = A.present_ids(root, pid)
        n_present = len(present)
        downloaded, found, skipped, new_ids, failure = {s: 0 for s in sports}, {}, 0, [], None
        try:
            with make_client(key, A.garmin_token_cache(root, pid)) as client:
                for k, sport in enumerate(sports):
                    if ctx.should_stop():
                        break
                    many = NOUN[sport][1]
                    since = start_date(root, pid, sport, p.get("days_back"))
                    progress(
                        k / len(sports), f"Searching Garmin for {many} " + (f"since {since}" if since else "(all)")
                    )
                    hits = activity_ids(lambda **kw: patiently(client.search_activities, **kw), *SEARCH[sport], since)
                    ids = [a for a in hits if a not in present]
                    found[sport] = len(hits)
                    ctx.emit({"type": "found", "sport": sport, "found": len(hits), "new": len(ids)})
                    ctx.log(f"{sport}: {len(hits)} found since {since or 'the beginning'}, {len(ids)} new")
                    for j, aid in enumerate(ids):
                        if ctx.should_stop():
                            break
                        if j:
                            time.sleep(sleep)
                        msg = (
                            f"{many.capitalize()}: {len(hits)} found, {len(ids)} new; downloading {j + 1} of {len(ids)}"
                        )
                        progress((k + j / len(ids)) / len(sports), msg)
                        data = download(client, aid)
                        if data is None:
                            skipped += 1
                            continue
                        A.add_raw(root, pid, aid, data)
                        present.add(aid)
                        new_ids.append(aid)
                        downloaded[sport] += 1
                        ctx.emit({"type": "downloaded", "id": aid, "sport": sport})
        except Exception as e:
            failure = explain(e)
            if failure is None:
                raise
            if status_code(e) in (401, 403):
                A.garmin_token_cache(root, pid).unlink(missing_ok=True)  # exchange the key afresh next time
            ctx.log(f"{type(e).__name__}: {str(e).replace(key, '***')}")
    if new_ids:  # what did arrive is kept and forecast even when the sync failed partway
        progress(0.97, "Forecasting the new sessions")
    arrival = F.on_arrival(root, pid, new_ids, log=ctx.log) if new_ids else {"forecasts": [], "refit": None}
    if failure is not None:
        raise failure
    text = summary(downloaded, skipped, n_present, ctx.should_stop())
    progress(1.0, text)
    ctx.log(text)
    return {
        "downloaded": downloaded,
        "found": found,
        "n_new": len(new_ids),
        "present": n_present,
        "skipped": skipped,
        "summary": text,
        **arrival,
    }


def summary(downloaded: dict, skipped: int, n_present: int, stopped: bool) -> str:
    parts = [f"{n} {NOUN[s][n != 1]}" for s, n in downloaded.items() if n]
    out = ("Stopped. " if stopped else "") + (
        f"Downloaded {' and '.join(parts)}" if parts else "No new activities on Garmin Connect"
    )
    out += f"; {n_present} already in the library."
    if skipped:
        out += f" Skipped {skipped} without a FIT file."
    return out
