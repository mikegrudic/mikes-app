"""Go to: the coordinate parser and /api/geocode, with Nominatim replaced by a fake unless marked network."""

import itertools
import time
from urllib.error import HTTPError, URLError

import pytest
from fastapi.testclient import TestClient

from mikes_app.server import routes_geocode as geo
from mikes_app.server.app import create_app
from mikes_app.server.routes_geocode import parse_coordinates

# Shandaken fire tower area, in each accepted form.
LAT, LON = 42.31273, -74.18982
DMS_LAT, DMS_LON = 42 + 18 / 60 + 45.8 / 3600, -(74 + 11 / 60 + 23.4 / 3600)


@pytest.mark.parametrize(
    "text, want",
    [
        ("42.31273, -74.18982", (LAT, LON)),
        ("42.31273 -74.18982", (LAT, LON)),
        ("  42.31273 ,  -74.18982  ", (LAT, LON)),
        ("+42.31273;-74.18982", (LAT, LON)),
        ("42.31273N, 74.18982W", (LAT, LON)),
        ("42.31273 n 74.18982 w", (LAT, LON)),
        ("42.31273N74.18982W", (LAT, LON)),
        ("N42.31273 W74.18982", (LAT, LON)),
        ("74.18982W, 42.31273N", (LAT, LON)),  # letters fix the axes in either order
        ("42.31273, 74.18982W", (LAT, LON)),
        ("-33.8688 151.2093", (-33.8688, 151.2093)),
        ("33.8688S 151.2093E", (-33.8688, 151.2093)),
        ("42°18'45.8\"N 74°11'23.4\"W", (DMS_LAT, DMS_LON)),
        ("42°18'45.8\"N, 74°11'23.4\"W", (DMS_LAT, DMS_LON)),
        ("42°18′45.8″N 74°11′23.4″W", (DMS_LAT, DMS_LON)),  # typographic primes
        ("42 18' 45.8'' N 74 11' 23.4'' W", (DMS_LAT, DMS_LON)),
        ("N 42° 18' 45.8\" W 74° 11' 23.4\"", (DMS_LAT, DMS_LON)),
        ("42°18.7633'N 74°11.39'W", (42 + 18.7633 / 60, -(74 + 11.39 / 60))),
        ("-42°30' 74°", (-42.5, 74.0)),
        ("42°N 74°W", (42.0, -74.0)),
        ("90, 180", (90.0, 180.0)),
        ("-90 -180", (-90.0, -180.0)),
    ],
)
def test_accepted_forms(text, want):
    lat, lon = parse_coordinates(text)
    assert lat == pytest.approx(want[0], abs=1e-12) and lon == pytest.approx(want[1], abs=1e-12)


@pytest.mark.parametrize(
    "text",
    ["Slide Mountain", "Route 28", "12345", "42.3", "42.3, abc", "42 74 12", "4274", "", "42.5'N 74W", "N42.3W74.1"],
)
def test_not_coordinates(text):
    assert parse_coordinates(text) is None


@pytest.mark.parametrize(
    "text, message",
    [
        ("95, 10", "Latitude 95 is out of range"),
        ("-90.5 0", "Latitude -90.5 is out of range"),
        ("42, 190", "Longitude 190 is out of range"),
        ("42, -180.01", "Longitude -180.01 is out of range"),
        ("74W 42W", "same kind of hemisphere letter"),
        ("42N 43S", "same kind of hemisphere letter"),
        ("-42S 74W", "a hemisphere letter or a sign, not both"),
        ("42°60'N 74W", "Minutes must be less than 60"),
        ("42°18'60\"N 74W", "Seconds must be less than 60"),
        ("42.5°30'N 74W", "fractional degrees or minutes and seconds"),
        ("42°30.5'15\"N 74W", "fractional minutes or seconds"),
    ],
)
def test_malformed_or_out_of_range(text, message):
    with pytest.raises(ValueError, match=message):
        parse_coordinates(text)


# ---- endpoint ----

SLIDE = {
    "lat": "41.9987",
    "lon": "-74.3860",
    "display_name": "Slide Mountain, Ulster County, New York, United States",
    "boundingbox": ["41.9937", "42.0037", "-74.3910", "-74.3810"],
}
SLIDE_NV = {"lat": "39.31", "lon": "-119.87", "display_name": "Slide Mountain, Washoe County, Nevada, United States"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        yield c


@pytest.fixture
def nominatim(monkeypatch):
    """Replace the outbound request. Set .answer to a list or an exception; .calls records (query, time)."""

    class Fake:
        def __init__(self):
            self.answer, self.calls = [], []

        def __call__(self, query):
            self.calls.append((query, time.monotonic()))
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

    fake = Fake()
    monkeypatch.setattr(geo, "_fetch", fake)
    monkeypatch.setattr(geo, "_last", 0.0)
    monkeypatch.setattr(geo, "STAMP", None)  # keep the turn within the test, away from a running app's
    monkeypatch.setattr(geo, "_cache", type(geo._cache)())
    return fake


def test_coordinates_need_no_lookup(client, nominatim):
    r = client.get("/api/geocode", params={"q": "42°18'45.8\"N 74°11'23.4\"W"})
    assert r.status_code == 200
    (res,) = r.json()["results"]
    assert res["kind"] == "coordinates" and res["bbox"] is None and res["name"] == "42.31272, -74.18983"
    assert res["lat"] == pytest.approx(DMS_LAT) and res["lon"] == pytest.approx(DMS_LON)
    assert nominatim.calls == []


def test_bad_coordinates_and_empty_query(client, nominatim):
    r = client.get("/api/geocode", params={"q": "95, 10"})
    assert r.status_code == 400 and "Latitude 95 is out of range" in r.json()["error"]
    r = client.get("/api/geocode", params={"q": "   "})
    assert r.status_code == 400 and r.json()["error"] == "Type coordinates or a place name."
    assert nominatim.calls == []


def test_one_place(client, nominatim):
    nominatim.answer = [SLIDE]
    r = client.get("/api/geocode", params={"q": "  Slide Mountain "})
    assert r.json() == {
        "results": [
            {
                "name": SLIDE["display_name"],
                "lat": 41.9987,
                "lon": -74.386,
                "bbox": [41.9937, -74.391, 42.0037, -74.381],
                "kind": "place",
            }
        ]
    }
    assert nominatim.calls[0][0] == "Slide Mountain"


def test_several_and_none(client, nominatim):
    nominatim.answer = [SLIDE, SLIDE_NV]
    rs = client.get("/api/geocode", params={"q": "Slide Mountain"}).json()["results"]
    assert [r["name"] for r in rs] == [SLIDE["display_name"], SLIDE_NV["display_name"]]
    assert rs[1]["bbox"] is None
    nominatim.answer = []
    assert client.get("/api/geocode", params={"q": "Nowhere at all"}).json() == {"results": []}


@pytest.mark.parametrize(
    "error, message",
    [
        (URLError("nodename nor servname provided"), "could not reach OpenStreetMap Nominatim"),
        (TimeoutError("timed out"), "could not reach OpenStreetMap Nominatim"),
        (HTTPError(geo.NOMINATIM, 429, "Too Many Requests", {}, None), "limiting requests"),
        (HTTPError(geo.NOMINATIM, 503, "Unavailable", {}, None), "answered HTTP 503"),
        (ValueError("Expecting value"), "could not read"),
    ],
)
def test_failure_is_a_message(client, nominatim, error, message):
    nominatim.answer = error
    r = client.get("/api/geocode", params={"q": "Slide Mountain"})
    assert r.status_code == 502
    assert r.json()["error"].startswith("Place search failed") and message in r.json()["error"]
    # a failure is not cached: the next try asks again
    nominatim.answer = [SLIDE]
    geo._last = 0.0  # skip the throttle's wait; the fixture restores the module state
    assert client.get("/api/geocode", params={"q": "Slide Mountain"}).json()["results"][0]["lat"] == 41.9987
    assert len(nominatim.calls) == 2


def test_cache(client, nominatim, monkeypatch):
    nominatim.answer = [SLIDE]
    for q in ("Slide Mountain", "slide  mountain", "SLIDE MOUNTAIN "):
        assert client.get("/api/geocode", params={"q": q}).json()["results"][0]["lat"] == 41.9987
    assert len(nominatim.calls) == 1
    monkeypatch.setattr(geo, "_last", 0.0)
    monkeypatch.setattr(geo, "CACHE_SIZE", 2)
    for q in ("a place", "b place", "c place"):
        client.get("/api/geocode", params={"q": q})
        monkeypatch.setattr(geo, "_last", 0.0)
    client.get("/api/geocode", params={"q": "Slide Mountain"})  # evicted, so asked again
    assert len(nominatim.calls) == 5


def test_throttle(client, nominatim):
    nominatim.answer = []
    for q in ("first place", "second place", "third place"):
        client.get("/api/geocode", params={"q": q})
    times = [t for _, t in nominatim.calls]
    assert len(times) == 3
    # Only a lower bound on the spacing, so a loaded machine cannot fail it.
    assert all(b - a >= geo.MIN_INTERVAL_S - 0.01 for a, b in itertools.pairwise(times)), times


def test_request_identifies_the_app_and_nothing_else(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            return b"[]"

    def fake_urlopen(req, timeout, context):
        seen["url"], seen["headers"], seen["timeout"] = req.full_url, dict(req.header_items()), timeout
        return Response()

    monkeypatch.setattr(geo, "urlopen", fake_urlopen)
    assert geo._fetch("Slide Mountain") == []
    assert seen["url"].startswith("https://nominatim.openstreetmap.org/search?")
    assert "q=Slide+Mountain" in seen["url"] and "format=jsonv2" in seen["url"] and f"limit={geo.LIMIT}" in seen["url"]
    assert list(seen["headers"]) == ["User-agent"] and seen["headers"]["User-agent"].startswith("mikes-app/")
    assert seen["timeout"] == geo.TIMEOUT_S


@pytest.mark.network
def test_real_lookup(client, monkeypatch):
    monkeypatch.setattr(geo, "_cache", type(geo._cache)())
    rs = client.get("/api/geocode", params={"q": "Slide Mountain, Ulster County, New York"}).json()["results"]
    print(rs)
    assert rs and all(r["kind"] == "place" for r in rs)
    assert any(abs(r["lat"] - 42.0) < 0.1 and abs(r["lon"] + 74.39) < 0.1 for r in rs)
