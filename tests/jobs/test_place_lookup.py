"""The place_lookup job against a stub of Nominatim's reverse endpoint: no request leaves this machine."""

import fcntl
import importlib.util
from datetime import timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

from mikes_app.jobs import JobError
from mikes_app.jobs.kinds import place_lookup
from mikes_app.jobs.runner import LIGHT_KINDS
from mikes_app.server import routes_geocode as G
from mikes_app.store import activities as A
from mikes_app.store import places as P
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("places_tests", TESTS / "server" / "test_places_api.py")
pt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pt)
fx = pt.fx

# Made-up starts at public landmarks; the first two share a rounded cell.
STARTS = {
    "1": (44.59049, -104.71463),  # Devils Tower
    "2": (44.59012, -104.71487),  # 60 m away
    "3": (40.68925, -74.04451),  # Statue of Liberty
    "4": (48.85837, 2.29448),  # Eiffel Tower
    "5": None,  # no GPS
}
ANSWERS = {"44.590,-104.715": pt.HAMLET, "40.689,-74.045": pt.CITY_SUBURB, "48.858,2.294": pt.ABROAD}


class Ctx:
    def __init__(self, root, stop_after=None):
        self.data_root, self.pid, self.params = root, "me", {}
        self.events, self.lines = [], []
        self.stop_after = stop_after

    def emit(self, event):
        self.events.append(event)

    def should_stop(self):
        return self.stop_after is not None and len(self.nominatim.calls) >= self.stop_after

    def log(self, msg):
        self.lines.append(msg)


class Nominatim:
    """Answers reverse lookups by cell; ``fail`` maps a cell to an exception raised instead."""

    def __init__(self):
        self.calls, self.fail = [], {}

    def __call__(self, cell):
        self.calls.append(cell)
        if cell in self.fail:
            raise self.fail[cell]
        return ANSWERS.get(cell, pt.NOTHING)


@pytest.fixture
def lib(tmp_path, monkeypatch):
    create_profile(tmp_path, "Me", pid="me")
    files = [(f"{aid}_ACTIVITY.fit", pt.run(int(aid), int(aid), ll)) for aid, ll in STARTS.items()]
    assert not A.add_files(tmp_path, "me", files)["skipped"]
    nom = Nominatim()
    monkeypatch.setattr(G, "_fetch_reverse", nom)
    monkeypatch.setattr(G, "MIN_INTERVAL_S", 0.0)
    monkeypatch.setattr(G, "STAMP", tmp_path / "stamp")
    monkeypatch.setattr(G, "_last", 0.0)
    return tmp_path, nom


def job(root, nom, **kw):
    ctx = Ctx(root, **kw)
    ctx.nominatim = nom
    return ctx


def places(root):
    return {r["id"]: (r["place"], r["place_state"]) for r in A.list_activities(root, "me")}


def test_looks_up_each_cell_once_with_progress(lib):
    root, nom = lib
    ctx = job(root, nom)
    out = place_lookup.run(ctx)
    assert sorted(nom.calls) == sorted(ANSWERS)  # one request for the two starts in the same cell
    assert out == {"looked_up": 3, "found": 3, "empty": 0, "failed": 0, "summary": "Looked up 3 places: 3 named."}
    assert [e["message"] for e in ctx.events] == [f"Looking up places: {k} of 3" for k in (1, 2, 3)] + [out["summary"]]
    assert places(root) == {"1": ("Devils Tower, WY", "found"), "2": ("Devils Tower, WY", "found"),
                            "3": ("New York, NY", "found"), "4": ("Paris, France", "found"), "5": (None, "none")}  # fmt: skip
    # nothing left: no request
    assert place_lookup.run(job(root, nom))["summary"] == "Every activity's start has been looked up already."
    assert len(nom.calls) == 3


def test_light_kind():
    assert "place_lookup" in LIGHT_KINDS


def test_stop_keeps_what_arrived_and_a_rerun_carries_on(lib):
    root, nom = lib
    out = place_lookup.run(job(root, nom, stop_after=1))
    assert out["looked_up"] == 1 and out["summary"].startswith("Stopped. ") and len(nom.calls) == 1
    assert sum(s == "found" for _, s in places(root).values()) in (1, 2)  # the cell answered (one or two activities)
    out = place_lookup.run(job(root, nom))
    assert out["looked_up"] == 2 and sorted(nom.calls) == sorted(ANSWERS)


def test_empty_and_failed_answers_are_remembered(lib):
    root, nom = lib
    nom.fail = {"48.858,2.294": ValueError("Expecting value"), "40.689,-74.045": HTTPError("u", 400, "Bad", {}, None)}
    out = place_lookup.run(job(root, nom))
    assert out["failed"] == 2 and out["found"] == 1
    assert places(root)["3"] == (None, "failed") and places(root)["4"] == (None, "failed")
    cache = P.read(root, "me")
    assert cache["48.858,2.294"]["reason"].startswith("unreadable") and cache["40.689,-74.045"]["reason"] == "HTTP 400"
    # an empty answer (open sea, say) is remembered as such
    P.save(root, "me", "44.590,-104.715", None)
    assert places(root)["1"] == (None, "empty")
    n = len(nom.calls)
    assert place_lookup.run(job(root, nom))["looked_up"] == 0 and len(nom.calls) == n  # not retried at once


@pytest.mark.parametrize(
    "error, message",
    [(HTTPError("u", 429, "Too Many Requests", {}, None), "limiting requests (HTTP 429)"),
     (HTTPError("u", 403, "Forbidden", {}, None), "refused the request (HTTP 403)"),
     (HTTPError("u", 503, "Unavailable", {}, None), "answered HTTP 503"),
     (URLError("nodename nor servname provided"), "Could not reach OpenStreetMap Nominatim"),
     (TimeoutError("timed out"), "Could not reach OpenStreetMap Nominatim")],
)  # fmt: skip
def test_refusal_or_no_network_ends_the_job_at_once(lib, error, message):
    root, nom = lib
    nom.fail = {c: error for c in ANSWERS}
    with pytest.raises(JobError) as e:
        place_lookup.run(job(root, nom))
    assert len(nom.calls) == 1  # no further request after it
    assert message in str(e.value) and "kept" in str(e.value) and "Look up places" in str(e.value)
    assert P.read(root, "me") == {}  # the cell is not marked: it is tried on the next run


def test_answers_before_a_refusal_are_kept(lib):
    root, nom = lib
    nom.fail = {"44.590,-104.715": HTTPError("u", 429, "Too Many Requests", {}, None)}  # the oldest start: last
    with pytest.raises(JobError):
        place_lookup.run(job(root, nom))
    kept = P.read(root, "me")
    assert len(nom.calls) == 3 and len(kept) == 2 and all(e["label"] for e in kept.values())
    nom.fail = {}
    assert place_lookup.run(job(root, nom))["looked_up"] == 1


def test_activities_added_while_running_are_looked_up(lib, monkeypatch):
    root, nom = lib
    added = []

    def answer(cell):
        if not added:  # a sync or import lands during the first lookup
            added.append(A.add_files(root, "me", [("6_ACTIVITY.fit", pt.run(6, 6, (36.05440, -112.14010)))]))
        return Nominatim.__call__(nom, cell)

    monkeypatch.setattr(G, "_fetch_reverse", answer)
    out = place_lookup.run(job(root, nom))
    assert out["looked_up"] == 4 and "36.054,-112.140" in nom.calls


def test_one_run_at_a_time(lib):
    root, nom = lib
    with open(root / "profiles/me/.place-lookup.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(JobError, match="already being looked up"):
            place_lookup.run(job(root, nom))
    assert nom.calls == []


def test_dates(lib):
    """Answers carry the day they were looked up."""
    root, nom = lib
    place_lookup.run(job(root, nom))
    assert {e["looked_up"] for e in P.read(root, "me").values()} == {str(P.date.today())}
    assert P.pending(root, "me", A.list_activities(root, "me"), P.date.today() + timedelta(days=10_000)) == []


# --- the one-time question after a sync ---------------------------------------------------------------------------

_spec = importlib.util.spec_from_file_location("garmin_sync_tests", TESTS / "jobs" / "test_garmin_sync.py")
gs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gs)


def test_a_sync_asks_only_for_gps_starts_and_only_until_answered(tmp_path, monkeypatch):
    from mikes_app.jobs.kinds import garmin_sync

    create_profile(tmp_path, "Me", pid="me")
    A.set_garmin_key(tmp_path, "me", gs.KEY)
    library = []

    def sync(*new):
        library.extend(new)
        client = gs.StubClient(list(library))
        monkeypatch.setattr(garmin_sync, "make_client", lambda key, cache: client)
        return garmin_sync.run(gs.fj.FakeCtx(tmp_path, {"sleep": 0, "days_back": 0}))["ask_places"]

    virtual = ("201", "cycling", "virtual_ride", fx.synth_ride(1, fx.T0))
    assert sync(virtual) is False  # a virtual ride has no start
    assert sync(("101", "running", "running", pt.run(1, 1, STARTS["1"]))) is True
    assert sync() is False  # nothing new
    P.set_consent(tmp_path, "me", False)  # "Not now"
    assert sync(("102", "running", "running", pt.run(2, 2, STARTS["3"]))) is False
    P.set_consent(tmp_path, "me", True)  # agreed: looked up without asking
    assert sync(("103", "running", "running", pt.run(3, 3, STARTS["4"]))) is False
