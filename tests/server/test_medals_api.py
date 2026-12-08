"""The records a session set (its medals): at Strava's Best Efforts lengths, a session's best beat every earlier
session's. Checked against the Best efforts view over the sessions up to the day before and up to its own day."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mikes_app.core import efforts as E
from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import efforts as SE
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]


def _module(name, path):
    spec = importlib.util.spec_from_file_location(name, TESTS / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


model_ui = _module("model_ui", "ui/test_model_ui.py")
efforts_api = _module("efforts_api", "server/test_efforts_api.py")


@pytest.fixture
def client(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    with TestClient(create_app(tmp_path)) as c:
        c.root = tmp_path
        yield c


def medals(client, fid, aid):
    r = client.get(f"/api/p/me/fits/{fid}/sessions/{aid}/medals")
    assert r.status_code == 200, r.text
    return r.json()


def expected(client, fid, aid, lo):
    """The medal lengths by Best efforts: where the session's own day holds a best, set by it, that the days before
    do not match."""
    day = SE.local_date(A.get_activity(client.root, "me", aid))

    def line(through):  # {duration: (value, aid)}
        q = {"through": through.isoformat(), "monotone": "false", "capability": "false", "sessions": "custom"}
        r = client.get(f"/api/p/me/fits/{fid}/efforts", params=q)
        if r.status_code != 200:  # no sessions yet
            return {}, None
        out = r.json()
        ln = out["lines"][0]
        return {d: (y, a) for d, y, a in zip(out["x"], ln["y"], ln["aid"], strict=True) if y is not None}, out["sport"]

    now, sport = line(day)
    before, _ = line(day - timedelta(days=1))
    out = set()
    for d in E.MEDAL_DURATIONS:
        if d < lo or d not in now or now[d][1] != aid:
            continue
        prev = before.get(d)
        if prev is None or (now[d][0] < prev[0] if sport == "run" else now[d][0] > prev[0]):
            out.add(d)
    return out


def test_runs_medals_match_best_efforts_from_a_minute(client):
    ids, fid = model_ui.seed(client.root)
    seen = 0
    for aid in ids:
        m = medals(client, fid, aid)
        got = {x["duration_s"] for x in m["medals"]}
        assert got == expected(client, fid, aid, E.MEDAL_RUN_MIN_S), aid
        assert all(d >= 60 for d in got)  # GAP over shorter windows is not trusted
        seen += len(got)
    first = medals(client, fid, ids[0])["medals"]
    assert first and all("the first effort this long" in x["tip"] for x in first)
    assert seen > len(first)  # later runs set some too
    assert "fit" in medals(client, fid, ids[0])["tip"]


def test_an_excluded_run_has_none(client):
    ids, fid = model_ui.seed(client.root)
    assert medals(client, fid, ids[0])["medals"]
    client.patch(f"/api/p/me/activities/{ids[0]}", json={"exclude": True, "reason": "test"})
    assert medals(client, fid, ids[0])["medals"] == []


def test_rides_medals_go_down_to_five_seconds(client):
    ids, fid = efforts_api.seed_rides(client.root)
    first = medals(client, fid, ids[0])["medals"]
    assert first[0]["duration_s"] == 5 and first[0]["value_str"].endswith(" W")
    for aid in ids:
        got = {x["duration_s"] for x in medals(client, fid, aid)["medals"]}
        assert got == expected(client, fid, aid, 0), aid


def test_a_run_under_a_ride_fit_has_none(client):
    ids, _ = model_ui.seed(client.root)
    _, ride_fid = efforts_api.seed_rides(client.root)
    assert medals(client, ride_fid, ids[0])["medals"] == []


def test_the_share_image_lists_them(client):
    ids, fid = model_ui.seed(client.root)
    names = [x["name"] for x in medals(client, fid, ids[0])["medals"]]
    r = client.get(f"/api/p/me/fits/{fid}/sessions/{ids[0]}/share")
    assert r.status_code == 200, r.text
    assert r.json()["medals"] == names and names


def test_medal_lengths_are_on_the_duration_grid():
    assert set(E.MEDAL_DURATIONS) <= set(E.DURATIONS.tolist())
