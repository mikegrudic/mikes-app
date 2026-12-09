"""Download new activities from Garmin Connect's Personal API into the profile's library.

Params (all optional, checked by ``check_params``): ``sports`` (["run", "ride"]); how far back, as ``since``:
"latest" (the default: from a week before the newest activity of that sport in the library, else 365 days of runs
and every ride), "all", or a date as YYYY-MM-DD; or the older ``days_back`` (int, 0 = all); ``sleep`` (s between
downloads, default 1).

A long retrieval is safe to stop or to lose part-way: every file is kept as it arrives, and the next sync with the
same choice skips what the library has and carries on.

Runs are every "running" activity; rides only virtual rides, the ones with the power data the ride model needs.
The key is the profile's ``secrets/garmin_api_key`` and its bearer token is cached beside it; neither is ever
logged or emitted. New sessions after the current fit's data get their forecast error recorded (see
``store.fits.on_arrival``); older ones, as from a backfill, are only added. Failures talking to Garmin end the job
with a message saying what to do next.

Events besides ``progress``: ``{"type": "found", "sport", "found", "new"}`` per sport after its search, and
``{"type": "downloaded", "id", "sport"}`` per file. Result: {"downloaded": {sport: n}, "found": {sport: n}, "n_new",
"present": n, "skipped": n, "dates": [first, last] | null, "library_was_empty": bool (no activity, synced or
imported, before this sync), "recent": {sport: n new within RECENT_DAYS}, "fit_note": str | null (see ``fit_note``),
"summary": str, "ask_places": bool (``places.should_ask``), "ask_surfaces": bool (``surface_labels.should_ask``),
"forecasts": [...], "refit": {sport: fit request} | null, "grow": {sport: fit name} | null}.
"""

import fcntl
import io
import time
import zipfile
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlsplit

from mikes_app.jobs import JobError
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store import places as P
from mikes_app.store import surface_labels as L

SEARCH = {"run": ("running", None), "ride": ("cycling", "virtual_ride")}  # (activity type, type key)
NOUN = {"run": ("run", "runs"), "ride": ("virtual ride", "virtual rides")}
SHORT = {"run": "runs", "ride": "rides"}
DEFAULT_DAYS = {"run": 365, "ride": None}
OVERLAP_DAYS = 7
PAGE = 100
MAX_PAGES = 1000  # per search: 100,000 activities, far past any real history, so a search always ends
WINDOW_DAYS = 365  # longest search from start date to end date, the span known to work with Garmin
RATE_LIMIT_WAITS = (30, 120)  # s to wait after each HTTP 429 before trying again
# More new activities than this within RECENT_DAYS of now earn a note suggesting a refit.
MANY_RECENT = 10
RECENT_DAYS = 90


def make_client(key, token_cache):
    """An open GarminPersonalApiClient, the key exchanged for a bearer token that is cached in ``token_cache``."""
    from garmin_personal_api import GarminPersonalApiClient, PersonalApiAuthenticator

    with PersonalApiAuthenticator(bearer_token_cache_file=token_cache) as auth:
        token = auth.obtain_token(key)
    return GarminPersonalApiClient(token.access_token)


def check_params(p: dict) -> dict:
    """The params with ``since`` as "latest", "all" or a date; ValueError for anything the job cannot use."""
    sports = p.get("sports") or ["run", "ride"]
    if not isinstance(sports, list) or not set(sports) <= set(SEARCH):
        raise ValueError(f"sports must be among {list(SEARCH)}")
    since, days_back = p.get("since", "latest"), p.get("days_back")
    if days_back is not None and (not isinstance(days_back, int) or isinstance(days_back, bool) or days_back < 0):
        raise ValueError("days_back must be a whole number of days, 0 or more")
    if since not in ("latest", "all"):
        try:
            since = date.fromisoformat(since)
        except (TypeError, ValueError):
            raise ValueError(f"since must be 'latest', 'all' or a date as YYYY-MM-DD, not {since!r}") from None
        if since > date.today():
            raise ValueError(f"The start date {since} is in the future.")
    if since != "latest" and days_back is not None:
        raise ValueError("Give since or days_back, not both.")
    return {**p, "sports": sports, "since": since}


def windows(since: date, until: date) -> list[tuple[date, date]]:
    """[since, until] cut into (start, end) spans of at most WINDOW_DAYS from start to end, newest first."""
    out, end = [], until
    while end >= since:
        start = max(since, end - timedelta(days=WINDOW_DAYS))
        out.append((start, end))
        end = start - timedelta(days=1)
    return out


def activity_ids(search, activity_type, type_key, since, stop=lambda: False, note=lambda n: None):
    """IDs of matching activities since a date: one undated search for all of them (since None), else one search
    per window of dates. Each search is paged until a page brings nothing new, which also ends it if Garmin
    answers a page past the end with the last one again; a short page does not, in case Garmin caps the page size.
    The search rejects subtypes such as virtual_ride, so it filters on the parent type and type_key narrows the
    results here. ``note(n found)`` is called before each search."""
    seen, ids = set(), []
    for span in windows(since, date.today()) if since else [None]:
        if stop():
            break
        note(len(ids))
        dates = {"start_date": span[0], "end_date": span[1]} if span else {}
        offset = 0
        for _ in range(MAX_PAGES):
            page = search(start=offset, limit=PAGE, activity_type=activity_type, **dates) or []
            new = [a for a in page if str(a["activityId"]) not in seen]
            if not new:
                break
            offset += len(page)
            seen.update(str(a["activityId"]) for a in new)
            ids += [str(a["activityId"]) for a in new if type_key in (None, a["activityType"]["typeKey"])]
        else:
            raise JobError(
                f"Garmin's activity search went on past {MAX_PAGES * PAGE} activities without ending. Sync with a "
                + "start date instead of Everything."
            )
    return ids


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


def start_date(root, pid, sport, since, days_back):
    """The first day to search, or None for every activity."""
    if since == "all":
        return None
    if isinstance(since, date):
        return since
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
    root, pid = ctx.data_root, ctx.pid
    p = check_params(ctx.params)
    sports = p["sports"]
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
        new_sports = {}  # id -> sport of each file that arrived
        try:
            with make_client(key, A.garmin_token_cache(root, pid)) as client:
                for k, sport in enumerate(sports):
                    if ctx.should_stop():
                        break
                    many = NOUN[sport][1]
                    since = start_date(root, pid, sport, p["since"], p.get("days_back"))
                    what = f"Searching Garmin for {many} " + (f"since {since}" if since else "(all)")
                    hits = activity_ids(
                        lambda **kw: patiently(client.search_activities, **kw),
                        *SEARCH[sport],
                        since,
                        stop=ctx.should_stop,
                        note=lambda n, what=what, k=k: progress(k / len(sports), f"{what}: {n} found so far"),
                    )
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
                        new_sports[aid] = sport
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
        progress(0.97, f"Reading {len(new_ids)} new {'file' if len(new_ids) == 1 else 'files'} into the library")
    arrival = F.on_arrival(root, pid, new_ids, log=ctx.log) if new_ids else F.NO_ARRIVAL
    if failure is not None:
        raise failure
    rows = {r["id"]: r for r in A.list_activities(root, pid)}
    span = date_span(rows, new_ids)
    recent = recent_counts(rows, new_sports, sports)
    text = summary(downloaded, skipped, n_present, ctx.should_stop(), span)
    progress(1.0, text)
    ctx.log(text)
    return {
        "downloaded": downloaded,
        "found": found,
        "n_new": len(new_ids),
        "present": n_present,
        "skipped": skipped,
        "dates": span,
        "library_was_empty": n_present == 0,
        "recent": recent,
        "fit_note": fit_note(n_present == 0, downloaded, recent),
        "summary": text,
        "ask_places": P.should_ask(root, pid, [rows[a] for a in new_ids if a in rows]),
        "ask_surfaces": L.should_ask(root, pid, [rows[a] for a in new_ids if a in rows]),
        **arrival,
    }


def date_span(rows: dict, aids) -> list[str] | None:
    """[first, last] local date of the activities (``rows``: id -> library row), as YYYY-MM-DD."""
    days = sorted(
        datetime.fromisoformat(rows[a]["start"]).astimezone().date() for a in aids if rows.get(a, {}).get("start")
    )
    return [str(days[0]), str(days[-1])] if days else None


def recent_counts(rows: dict, new_sports: dict, sports) -> dict:
    """{sport: n} of the new activities (``new_sports``: id -> sport) that started within RECENT_DAYS of now."""
    since = datetime.now(UTC) - timedelta(days=RECENT_DAYS)
    out = dict.fromkeys(sports, 0)
    for aid, sport in new_sports.items():
        start = rows.get(aid, {}).get("start")
        if start and datetime.fromisoformat(start) >= since:
            out[sport] += 1
    return out


def fit_note(library_was_empty: bool, downloaded: dict, recent: dict) -> str | None:
    """A suggestion to fit, or refit, the heart-rate model: after the first sync that brought anything, or one that
    brought more than MANY_RECENT activities from the last RECENT_DAYS. Names the sport when only one is involved."""

    def what(counts, many="activities"):
        sports = [s for s, n in counts.items() if n]
        return SHORT[sports[0]] if len(sports) == 1 else many

    if library_was_empty and any(downloaded.values()):
        return (
            f"Your {what(downloaded)} are in. Fit the heart-rate model in Data and Modeling to get your own grade "
            + "adjustment and fitness metrics."
        )
    n = sum(recent.values())
    if n > MANY_RECENT:
        return (
            f"{n} new {what(recent)} in the last {RECENT_DAYS} days: refit your model in Data and Modeling to bring "
            + "your grade adjustment and metrics up to date."
        )
    return None


def summary(downloaded: dict, skipped: int, n_present: int, stopped: bool, span: list | None = None) -> str:
    parts = [f"{n} {NOUN[s][n != 1]}" for s, n in downloaded.items() if n]
    out = ("Stopped. " if stopped else "") + (
        f"Downloaded {' and '.join(parts)}" if parts else "No new activities on Garmin Connect"
    )
    if parts and span:
        out += f", dated {span[0]}" + (f" to {span[1]}" if span[1] != span[0] else "")
    out += f"; {n_present} already in the library."
    if skipped:
        out += f" Skipped {skipped} without a FIT file."
    return out
