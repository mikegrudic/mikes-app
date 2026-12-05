"""Stretches flagged as bad data: storage, how a session drops them, and the Sessions API under a fit, including
the mark when a session's flags are not the ones a fit left out."""

import importlib.util
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from hrmodel.models import simulate
from hrmodel.sessions import make_session

from mikes_app.server.app import create_app
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)
_spec = importlib.util.spec_from_file_location("model_ui", TESTS / "ui" / "test_model_ui.py")
model_ui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(model_ui)


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    return tmp_path


@pytest.fixture
def client(root):
    with TestClient(create_app(root)) as c:
        yield c


def test_flags_round_trip_merged_and_kept_with_the_annotations(root):
    (aid,) = fx.seed_runs(root, "me", 1)
    bad = [{"from": 600, "to": 700, "reason": "strap"}, {"from": 650, "to": 800, "reason": "GPS"},
           {"from": 100, "to": 200}, {"from": 200, "to": 250, "reason": ""}]  # fmt: skip
    row = A.annotate(root, "me", aid, bad=bad)
    want = [{"from": 100.0, "to": 250.0, "reason": ""}, {"from": 600.0, "to": 800.0, "reason": "strap; GPS"}]
    assert row["bad"] == want
    text = (root / "profiles/me/activities/annotations.json").read_text()
    assert json.loads(text) == {aid: {"bad": want}} and "\n" in text  # plain, indented JSON
    assert A.bad_spans(root, "me") == {aid: [[100.0, 250.0], [600.0, 800.0]]}

    # other annotations leave them be, and they outlive the caches and a re-import of the file
    A.annotate(root, "me", aid, exclude=True, reason="test")
    A.annotate(root, "me", aid, exclude=False)
    shutil.rmtree(root / "profiles/me/cache")
    assert A.get_activity(root, "me", aid)["bad"] == want
    raw = root / f"profiles/me/activities/raw/{aid}_ACTIVITY.fit"
    data = raw.read_bytes()
    raw.unlink()
    assert A.add_files(root, "me", [(raw.name, data)])["added"][0]["bad"] == want

    # an empty list removes them, and with them an otherwise empty note
    A.annotate(root, "me", aid, bad=[])
    assert A.get_activity(root, "me", aid)["bad"] == [] and A.read_annotations(root, "me") == {}


@pytest.mark.parametrize(
    "bad, match",
    [
        ([{"from": 300, "to": 300}], "end after it starts"),
        ([{"from": 400, "to": 300}], "end after it starts"),
        ([{"from": -5, "to": 30}], "within the activity"),
        ([{"from": 1000, "to": 1300}], "within the activity"),  # the run is 1198 s long
        ([{"from": 5000, "to": 5100}], "within the activity"),
        ([{"from": 1198.5, "to": 1198.9}], "within the activity"),  # after the last record, though within the slack
        ([{"to": 30}], "needs numbers"),
        ([{"from": "soon", "to": 30}], "needs numbers"),
    ],
)
def test_flags_outside_the_activity_or_malformed_are_refused(root, bad, match):
    (aid,) = fx.seed_runs(root, "me", 1)
    with pytest.raises(ValueError, match=match):
        A.annotate(root, "me", aid, bad=bad)
    assert A.read_annotations(root, "me") == {}


def test_a_drag_to_the_last_record_is_clipped_to_it(root):
    (aid,) = fx.seed_runs(root, "me", 1)
    span = A.record_span(root, "me", aid)
    assert A.annotate(root, "me", aid, bad=[{"from": 1100, "to": span + 0.4}])["bad"][0]["to"] == span


def test_api_sets_and_refuses_flags(client, root):
    (aid,) = fx.seed_runs(root, "me", 1)
    r = client.patch(f"/api/p/me/activities/{aid}", json={"bad": [{"from": 60, "to": 125.5, "reason": "strap"}]})
    assert r.status_code == 200
    a = r.json()
    assert a["bad"] == [{"from": 60.0, "to": 125.5, "reason": "strap"}]
    assert a["bad_str"] == "1 stretch flagged as bad data: 1:00–2:06 (strap)"
    assert client.get("/api/p/me/activities").json()["activities"][0]["bad"] == a["bad"]
    assert client.patch(f"/api/p/me/activities/{aid}", json={"bad": [{"from": 9e9, "to": 9e9 + 1}]}).status_code == 400
    assert client.patch(f"/api/p/me/activities/{aid}", json={"exclude": True}).json()["bad"] == a["bad"]


def test_dropping_a_stretch_cuts_the_recurrence():
    """Across a dropped stretch the HR restarts at the measured value and the slow stage carries over unchanged,
    decaying only over a real pause inside the stretch."""
    t = np.arange(0, 1200, 2.0)
    t[t >= 450] += 60  # a pause of 62 s (448 to 510) inside the second stretch dropped below
    rng = np.random.default_rng(0)
    v = rng.uniform(2.5, 3.8, len(t))
    s = make_session(t, 100 + rng.normal(0, 3, len(t)), {"v": v, "g": np.zeros(len(t))})
    k, tau, d, p_d, tau_w = 12.0, 45.0, 0.05, 2.0, 600.0

    def run(x):
        P = x.channels["v"]
        return simulate(x.dt, x.gap, x.reset, x.hr, P, np.full(len(x.t), 60.0), k, tau, d, p_d, tau_w)

    for lo, hi, pause in ((300, 420, 0.0), (400, 560, 62.0)):
        c = A.drop_bad(s, [[lo, hi]])
        out = (s.t >= lo) & (s.t <= hi)
        assert len(c.t) == (~out).sum() and np.array_equal(c.t, s.t[~out])  # times keep their place
        j = np.searchsorted(c.t, hi)  # first sample after the stretch
        assert c.reset[j] and c.dt[j] == 0 and c.gap[j] == pytest.approx(pause)
        hr, W = run(c)
        assert hr[j] == c.hr[j]  # restarted at the measured HR
        assert W[j] == pytest.approx(W[j - 1] * np.exp(-pause / tau_w))
        # the inputs inside the stretch never reach the model
        s2 = make_session(t, s.hr, {"v": np.where(out, 25.0, v), "g": np.zeros(len(t))})
        assert np.array_equal(run(A.drop_bad(s2, [[lo, hi]]))[0], hr)
    assert A.drop_bad(s, [[5000, 6000]]) is s
    with pytest.raises(ValueError, match="every sample"):
        A.drop_bad(s, [[0, 2000]])


def test_sessions_api_marks_flags_a_fit_did_not_use(client, root):
    ids, fid = model_ui.seed(root, n=6)  # a fit of ids[:4]
    inside, outside = ids[1], ids[5]
    lo, hi = 480.0, 700.0

    def session(f, aid):
        return client.get(f"/api/p/me/fits/{f}/sessions/{aid}").json()

    def perf(f):
        return {r["id"]: r for r in client.get(f"/api/p/me/fits/{f}/sessions").json()["sessions"]}

    before = perf(fid)
    assert all(r["n_bad"] == 0 and not r["bad_differs"] and r["bad_mark"] == "" for r in before.values())
    for aid in (inside, outside):
        assert client.patch(f"/api/p/me/activities/{aid}", json={"bad": [{"from": lo, "to": hi}]}).status_code == 200

    # in the fit: still modeled as the fit did, every sample, and said to differ
    s = session(fid, inside)
    assert len(s["model"]) == len(s["hr"]) == len(s["t_min"]) and all(m is not None for m in s["model"])
    assert s["bad"][0]["range_str"] == "8:00–11:40" and s["bad"][0]["from_min"] == 8.0
    assert s["bad_note"].startswith("Flags differ from the fit's: it left out nothing; flagged now: 8:00–11:40.")
    # not in it: modeled now without the stretch
    s = session(fid, outside)
    t = np.array(s["t_min"]) * 60
    flagged = (t >= lo) & (t <= hi)
    assert all(m is None for m, f in zip(s["model"], flagged) if f) and all(
        m is not None for m, f in zip(s["model"], flagged) if not f
    )
    assert s["bad_note"] is None and any("without 8:00–11:40" in n["value"] for n in s["numbers"])
    after = perf(fid)
    assert after[inside]["bad_differs"] and after[inside]["bad_mark"] == "flags differ" and after[inside]["n_bad"] == 1
    assert after[inside]["rms"] == before[inside]["rms"]  # what the fit did, from the cache
    assert not after[outside]["bad_differs"] and after[outside]["n_bad"] == 1
    assert after[outside]["rms"] != before[outside]["rms"]  # its cache entry was keyed on its flags
    fp = read_json(F.fit_dir(root, "me", fid) / "perf.json")[outside]["fp"]
    assert fp[-1] == [[lo, hi]]

    # a new fit leaves the stretch out and records that it did
    from mikes_app.jobs.kinds import fit as fit_kind

    params = {"ids": ids[:4], "slow": False, "n_boot": 0, "compare": False, "window": {"kind": "single"}}
    fid2 = fit_kind.run(model_ui.Ctx(root, params))["fit_id"]
    assert F.read_meta(root, "me", fid2)["bad"] == {inside: [[lo, hi]]}
    s = session(fid2, inside)
    t = np.array(s["t_min"]) * 60
    flagged = (t >= lo) & (t <= hi)
    for k in ("model", "heldout", "residual", "residual_heldout"):
        assert all((v is None) == f for v, f in zip(s[k], flagged)), k
    assert s["bad_note"] is None and not perf(fid2)[inside]["bad_differs"]
    # and when the flag goes, the new fit is the one that differs
    client.patch(f"/api/p/me/activities/{inside}", json={"bad": []})
    assert session(fid2, inside)["bad_note"].startswith(
        "Flags differ from the fit's: it left out 8:00–11:40; flagged now: nothing."
    )
    assert perf(fid2)[inside]["bad_differs"] and not perf(fid)[inside]["bad_differs"]
