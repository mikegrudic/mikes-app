"""Where activities start: the start position, the reverse request and its label, the places cache and the API.
Nominatim is always a stub here; the made-up starts are at public landmarks."""

import importlib.util
import itertools
import json
import time
from datetime import timedelta
from pathlib import Path
from unittest import mock

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mikes_app.server import routes_geocode as G
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import places as P
from mikes_app.store.fs import read_json, write_json
from mikes_app.store.profiles import create_profile

_spec = importlib.util.spec_from_file_location("activity_fixtures", Path(__file__).with_name("test_activities_api.py"))
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

DEVILS_TOWER = (44.59049, -104.71463)
LIBERTY = (40.68925, -74.04451)

# Nominatim reverse answers (jsonv2, zoom 14), as its documentation describes them.
VILLAGE = {
    "display_name": "Cold Spring, Town of Philipstown, Putnam County, New York, 10516, United States",
    "address": {"village": "Cold Spring", "town": "Town of Philipstown", "county": "Putnam County",
                "state": "New York", "ISO3166-2-lvl4": "US-NY", "postcode": "10516", "country": "United States",
                "country_code": "us"},
}  # fmt: skip
CITY_SUBURB = {
    "display_name": "Manhattan Community Board 1, Manhattan, New York County, New York, United States",
    "address": {"neighbourhood": "Manhattan Community Board 1", "suburb": "Manhattan", "county": "New York County",
                "city": "New York", "state": "New York", "ISO3166-2-lvl4": "US-NY", "country": "United States",
                "country_code": "us"},
}  # fmt: skip
COUNTY_ONLY = {
    "display_name": "Ulster County, New York, United States",
    "address": {"county": "Ulster County", "state": "New York", "ISO3166-2-lvl4": "US-NY",
                "country": "United States", "country_code": "us"},
}  # fmt: skip
ABROAD = {
    "display_name": "Quartier du Gros-Caillou, 7th Arrondissement, Paris, Ile-de-France, Metropolitan France, 75007, "
    "France",
    "address": {"quarter": "Quartier du Gros-Caillou", "suburb": "7th Arrondissement", "city_district": "Paris",
                "city": "Paris", "state": "Ile-de-France", "ISO3166-2-lvl4": "FR-IDF", "country": "France",
                "country_code": "fr"},
}  # fmt: skip
HAMLET = {
    "display_name": "Devils Tower, Crook County, Wyoming, 82714, United States",
    "address": {"hamlet": "Devils Tower", "county": "Crook County", "state": "Wyoming", "ISO3166-2-lvl4": "US-WY",
                "postcode": "82714", "country": "United States", "country_code": "us"},
}  # fmt: skip
NOTHING = {"error": "Unable to geocode"}


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    return tmp_path


@pytest.fixture
def quick(monkeypatch, tmp_path):
    """No waiting between stub requests, and a turn stamp of the test's own."""
    monkeypatch.setattr(G, "MIN_INTERVAL_S", 0.0)
    monkeypatch.setattr(G, "STAMP", tmp_path / "stamp")
    monkeypatch.setattr(G, "_last", 0.0)


def run(seed, day, ll=None, **kw):
    return fx.synth_run(seed, fx.T0 + timedelta(days=day), minutes=16, start_ll=ll, **kw)


# --- start position ---------------------------------------------------------------------------------------------


def test_start_position_is_the_first_fix(root):
    files = [("1_ACTIVITY.fit", run(1, 0, DEVILS_TOWER, no_fix=5)), ("2_ACTIVITY.fit", run(2, 1))]
    A.add_files(root, "me", files)
    rows = {r["id"]: r for r in A.list_activities(root, "me")}
    # the sixth record's: 5 steps of 2 s at 2.2 to 3.6 m/s north of the made-up start
    assert DEVILS_TOWER[0] + 10 * 2.2 / 111_320 <= rows["1"]["start_lat"] <= DEVILS_TOWER[0] + 10 * 3.6 / 111_320
    assert rows["1"]["start_lon"] == pytest.approx(DEVILS_TOWER[1], abs=1e-6)
    assert rows["1"]["place_state"] == "pending" and rows["1"]["place"] is None
    # no GPS in the file: no start, no place
    assert rows["2"]["start_lat"] is None and rows["2"]["start_lon"] is None and rows["2"]["place_state"] == "none"


def test_indoor_and_virtual_activities_have_no_start(tmp_path):
    lat, lon = np.array([np.nan, -11.64, -11.65]), np.array([np.nan, 166.95, 166.95])  # a virtual world's map
    cols = {"position_lat": lat * fx.SEMICIRCLES, "position_long": lon * fx.SEMICIRCLES}
    assert A.start_position({"sub_sport": "generic"}, cols) == pytest.approx((-11.64, 166.95))
    for sub in ("virtual_activity", "treadmill", "indoor_cycling", "indoor_running"):
        assert A.start_position({"sub_sport": sub}, cols) is None
    assert A.start_position({}, {"position_lat": np.zeros(3), "position_long": np.zeros(3)}) is None  # 0, 0: no fix
    # a virtual ride whose file records positions
    t = np.arange(0, 600, 2.0)
    pos = (np.full(len(t), -11.64), np.full(len(t), 166.95))
    data = fx.activity_fit(t, np.full(len(t), 120.0), start=fx.T0, sport="cycling", sub_sport="virtual_activity",
                           power=np.full(len(t), 200.0), cadence=np.full(len(t), 85.0), position=pos)  # fmt: skip
    (tmp_path / "7_ACTIVITY.fit").write_bytes(data)
    (row,) = A.summarize([tmp_path / "7_ACTIVITY.fit"], tmp_path / "cache")
    assert row["sub_sport"] == "virtual_activity" and row["start_lat"] is None and row["start_lon"] is None


def test_old_rows_gain_the_start_from_the_decode_cache(root):
    """Rows indexed before the start existed are rebuilt from the decode caches, without reading a FIT file."""
    A.add_files(root, "me", [("1_ACTIVITY.fit", run(1, 0, LIBERTY)), ("2_ACTIVITY.fit", run(2, 1))])
    ip = A.cache_dir(root, "me") / "activities.json"
    index = read_json(ip)
    for e in index["files"].values():
        e["row"].pop("start_lat"), e["row"].pop("start_lon")
    write_json(ip, {**index, "version": 2})
    with mock.patch("hrmodel.sessions.decode", side_effect=AssertionError("decoded a FIT file")):
        rows = {r["id"]: r for r in A.list_activities(root, "me")}
    assert rows["1"]["start_lat"] == pytest.approx(LIBERTY[0], abs=1e-6) and rows["2"]["start_lat"] is None
    assert read_json(ip)["version"] == A.INDEX_VERSION == 3


# --- the request and the label ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "lat, lon, want",
    [(44.59049, -104.71463, "44.590,-104.715"), (40.68951, -74.0445, "40.690,-74.044"),
     (-0.0004, 0.0004, "0.000,0.000"), (-33.85678, 151.21529, "-33.857,151.215"), (None, 1.0, None)],
)  # fmt: skip
def test_cells_round_to_three_decimals(lat, lon, want):
    assert P.cell(lat, lon) == want


def test_the_request_carries_the_rounded_pair_and_nothing_else(monkeypatch, quick):
    seen = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            return json.dumps(HAMLET).encode()

    def fake_urlopen(req, timeout, context):
        seen.append((req.full_url, dict(req.header_items()), req.data, req.get_method()))
        return Response()

    monkeypatch.setattr(G, "urlopen", fake_urlopen)
    assert G.reverse(P.cell(*DEVILS_TOWER)) == {"label": "Devils Tower, WY", "name": HAMLET["display_name"]}
    ((url, headers, data, method),) = seen
    assert url == (
        "https://nominatim.openstreetmap.org/reverse?lat=44.590&lon=-104.715&format=jsonv2&zoom=14&accept-language=en"
    )
    assert method == "GET" and data is None
    assert list(headers) == ["User-agent"] and headers["User-agent"].startswith("mikes-app/")


@pytest.mark.parametrize(
    "answer, label",
    [(VILLAGE, "Cold Spring, NY"), (CITY_SUBURB, "New York, NY"), (COUNTY_ONLY, "Ulster County, NY"),
     (ABROAD, "Paris, France"), (HAMLET, "Devils Tower, WY")],
)  # fmt: skip
def test_label(answer, label):
    assert G.place_label(answer["address"]) == label


def test_label_edges():
    us = {"state": "New York", "ISO3166-2-lvl4": "US-NY", "country": "United States", "country_code": "us"}
    assert G.place_label({**us, "town": "Town of Shandaken", "county": "Ulster County"}) == "Shandaken, NY"
    assert G.place_label({**us, "suburb": "Kingston Plains", "county": "Ulster County"}) == "Kingston Plains, NY"
    assert G.place_label({"city": "Singapore", "country": "Singapore", "country_code": "sg"}) == "Singapore"
    assert G.place_label({"state": "Wyoming", "country": "United States", "country_code": "us"}) is None
    assert G.place_label({}) is None


def test_answers(monkeypatch, quick):
    for raw, want in ((CITY_SUBURB, {"label": "New York, NY", "name": CITY_SUBURB["display_name"]}),
                      (NOTHING, None), ({"display_name": "Ocean", "address": {"country": "Nowhere"}}, None)):  # fmt: skip
        monkeypatch.setattr(G, "_fetch_reverse", lambda cell, raw=raw: raw)
        assert G.reverse("40.689,-74.045") == want
    monkeypatch.setattr(G, "_fetch_reverse", lambda cell: ["not", "an", "object"])
    with pytest.raises(TypeError):
        G.reverse("40.689,-74.045")


def test_search_and_reverse_share_one_request_a_second(monkeypatch, tmp_path):
    times = []
    monkeypatch.setattr(G, "_fetch", lambda q: times.append(time.monotonic()) or [])
    monkeypatch.setattr(G, "_fetch_reverse", lambda c: times.append(time.monotonic()) or NOTHING)
    monkeypatch.setattr(G, "_cache", type(G._cache)())
    monkeypatch.setattr(G, "STAMP", tmp_path / "stamp")
    monkeypatch.setattr(G, "_last", 0.0)
    G.search_places("Slide Mountain")
    G.reverse("42.000,-74.386")
    G.search_places("Devils Tower")
    # Only a lower bound on the spacing, so a loaded machine cannot fail it.
    assert all(b - a >= G.MIN_INTERVAL_S - 0.01 for a, b in itertools.pairwise(times)), times
    # another process's request, known only through the stamp, also makes this one wait
    monkeypatch.setattr(G, "_last", 0.0)
    (tmp_path / "stamp").write_text(repr(time.monotonic()))
    t0 = time.monotonic()
    G.reverse("42.000,-74.386")
    assert times[-1] - t0 >= G.MIN_INTERVAL_S - 0.01
    # a stamp ahead of the clock (from before a reboot) costs at most one interval
    monkeypatch.setattr(G, "_last", 0.0)
    (tmp_path / "stamp").write_text(repr(time.monotonic() + 1e6))
    t0 = time.monotonic()
    G.reverse("42.000,-74.386")
    assert times[-1] - t0 < G.MIN_INTERVAL_S + 2


# --- the cache --------------------------------------------------------------------------------------------------


def test_cache_file_is_plain_and_listing_reads_it(root):
    A.add_files(root, "me", [("1_ACTIVITY.fit", run(1, 0, DEVILS_TOWER)), ("2_ACTIVITY.fit", run(2, 1, LIBERTY))])
    assert P.pending(root, "me", A.list_activities(root, "me")) == [P.cell(*LIBERTY), P.cell(*DEVILS_TOWER)]
    P.save(root, "me", P.cell(*DEVILS_TOWER), {"label": "Devils Tower, WY", "name": HAMLET["display_name"]})
    P.save(root, "me", P.cell(*LIBERTY), None)
    text = (root / "profiles/me/places.json").read_text()
    assert json.loads(text) == {
        "44.590,-104.715": {
            "label": "Devils Tower, WY",
            "name": HAMLET["display_name"],
            "looked_up": str(P.date.today()),
        },
        "40.689,-74.045": {"label": None, "name": None, "looked_up": str(P.date.today()), "result": "empty"},
    }
    assert "\n" in text  # one field per line, for reading by eye
    rows = {r["id"]: r for r in A.list_activities(root, "me")}
    assert (rows["1"]["place"], rows["1"]["place_name"], rows["1"]["place_state"]) == (
        "Devils Tower, WY", HAMLET["display_name"], "found")  # fmt: skip
    assert (rows["2"]["place"], rows["2"]["place_state"]) == (None, "empty")


def test_empty_and_failed_answers_are_tried_again_only_later(root):
    A.add_files(root, "me", [("1_ACTIVITY.fit", run(1, 0, DEVILS_TOWER)), ("2_ACTIVITY.fit", run(2, 1, LIBERTY))])
    rows = A.list_activities(root, "me")
    P.save(root, "me", P.cell(*DEVILS_TOWER), None)
    P.save(root, "me", P.cell(*LIBERTY), None, failed="HTTP 400")
    today = P.date.today()
    assert P.pending(root, "me", rows) == []
    assert P.pending(root, "me", rows, today + timedelta(days=P.FAILED_RETRY_DAYS)) == [P.cell(*LIBERTY)]
    later = today + timedelta(days=P.EMPTY_RETRY_DAYS)
    assert P.pending(root, "me", rows, later) == [P.cell(*LIBERTY), P.cell(*DEVILS_TOWER)]
    # a place found is never looked up again
    P.save(root, "me", P.cell(*DEVILS_TOWER), {"label": "Devils Tower, WY", "name": "x"})
    assert P.pending(root, "me", rows, today + timedelta(days=10_000)) == [P.cell(*LIBERTY)]


# --- the API: nothing before agreement, then after each import ------------------------------------------------------


class StubRunner:
    """Records what would start; never spawns a worker, so no request can leave."""

    def __init__(self):
        self.submitted, self.active = [], []

    def submit(self, pid, kind, params=None):
        self.submitted.append(kind)
        self.active.append({"id": f"j{len(self.submitted)}", "kind": kind, "status": "queued"})
        return self.active[-1]["id"]

    def get(self, pid, jid):
        return next(j for j in self.active if j["id"] == jid)

    def list_jobs(self, pid, active=False):
        return list(self.active)


@pytest.fixture
def client(root):
    with TestClient(create_app(root)) as c:
        c.app.state.runner = StubRunner()
        yield c


def upload(c, *files):
    return c.post("/api/p/me/activities", files=[("files", f) for f in files]).json()


def test_nothing_is_looked_up_before_agreement(client, root):
    stub = client.app.state.runner
    assert client.get("/api/p/me/places").json()["consent"] is None
    assert "nominatim.openstreetmap.org" in client.get("/api/p/me/places").json()["confirm"]
    assert upload(client, ("1_ACTIVITY.fit", run(1, 0, DEVILS_TOWER)))["places_job"] is None
    assert client.post("/api/p/me/places/lookup", json={"auto": True}).json()["job"] is None
    r = client.post("/api/p/me/places/lookup", json={})
    assert r.status_code == 409 and "agreement" in r.json()["error"]
    r = client.post("/api/p/me/jobs", json={"kind": "place_lookup"})
    assert r.status_code == 409
    # turned off after agreeing: the same
    client.put("/api/p/me/places/consent", json={"allow": True})
    client.put("/api/p/me/places/consent", json={"allow": False})
    assert client.get("/api/p/me/places").json()["consent"] is False
    assert upload(client, ("2_ACTIVITY.fit", run(2, 1, LIBERTY)))["places_job"] is None
    assert stub.submitted == []


def test_an_import_looks_up_places_once_agreed(client, root):
    stub = client.app.state.runner
    assert client.put("/api/p/me/places/consent", json={"allow": True}).json()["consent"] is True
    assert read_json(root / "profiles/me/profile.json")["place_lookup"] is True
    out = upload(client, ("1_ACTIVITY.fit", run(1, 0, DEVILS_TOWER)))
    assert out["places_job"]["kind"] == "place_lookup" and stub.submitted == ["place_lookup"]
    # a second import while it runs joins it; a manual lookup shows it
    assert upload(client, ("2_ACTIVITY.fit", run(2, 1, LIBERTY)))["places_job"]["id"] == "j1"
    assert client.post("/api/p/me/places/lookup", json={}).json()["job"]["id"] == "j1"
    stub.active.clear()
    # every start answered: nothing to start; an import without a GPS start neither
    for c in (DEVILS_TOWER, LIBERTY):
        P.save(root, "me", P.cell(*c), None)
    assert client.post("/api/p/me/places/lookup", json={}).json()["job"] is None
    assert upload(client, ("3_ACTIVITY.fit", run(3, 2)))["places_job"] is None
    assert stub.submitted == ["place_lookup"]


def test_listing_never_looks_up(client, root, monkeypatch):
    monkeypatch.setattr(G, "_fetch_reverse", mock.Mock(side_effect=AssertionError("looked up while listing")))
    client.put("/api/p/me/places/consent", json={"allow": True})
    A.add_files(root, "me", [("1_ACTIVITY.fit", run(1, 0, DEVILS_TOWER)), ("2_ACTIVITY.fit", run(2, 1))])
    rows = {a["id"]: a for a in client.get("/api/p/me/activities").json()["activities"]}
    assert rows["1"]["place_str"] == "" and "not looked up yet" in rows["1"]["place_tip"]
    assert rows["2"]["place_str"] == "" and "no GPS position" in rows["2"]["place_tip"]
    P.save(root, "me", P.cell(*DEVILS_TOWER), {"label": "Devils Tower, WY", "name": HAMLET["display_name"]})
    a = next(a for a in client.get("/api/p/me/activities").json()["activities"] if a["id"] == "1")
    assert a["place_str"] == "Devils Tower, WY" and a["place_tip"] == HAMLET["display_name"]


def test_an_import_asks_only_for_gps_starts_and_only_until_answered(client, root):
    ride = fx.synth_ride(0, fx.T0)  # virtual, no start
    assert upload(client, ("1_ACTIVITY.fit", ride), ("2_ACTIVITY.fit", run(2, 1)))["ask_places"] is False
    assert upload(client, ("3_ACTIVITY.fit", run(3, 2, LIBERTY)))["ask_places"] is True
    client.put("/api/p/me/places/consent", json={"allow": False})
    assert upload(client, ("4_ACTIVITY.fit", run(4, 3, DEVILS_TOWER)))["ask_places"] is False
    assert client.app.state.runner.submitted == []
