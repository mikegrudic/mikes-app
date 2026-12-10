"""Adding sessions to a fit made from ticked ones, and refitting any fit: the requests, the job that stores the
result in the fit's place, and the offer when new sessions arrive."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("fit_job_fixtures", TESTS / "jobs" / "test_fit_jobs.py")
fj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fj)
fx, FakeCtx = fj.fx, fj.FakeCtx

FAST = {**fj.FAST, "n_boot": 6, "window": {"kind": "single"}}


@pytest.fixture
def root(tmp_path):
    create_profile(tmp_path, "Me", pid="me")
    return tmp_path


def run(root, **params):
    return fit_kind.run(FakeCtx(root, {**FAST, **params}))


def later(root, n=1, first_id=2000, days=20):
    return fx.seed_runs(root, "me", n, first_id=first_id, start=fx.T0 + timedelta(days=days))


def test_added_sessions_are_fitted_in_the_fits_place(root):
    runs = fx.seed_runs(root, "me", 6)
    other = run(root)["fit_id"]  # the first fit of the sport, so the current one
    fid = run(root, ids=runs[:4], name="Autumn")["fit_id"]
    F.set_current(root, "me", "run", fid)
    before = F.read_meta(root, "me", fid)
    old = F.load_fit(root, "me", fid)
    (F.fit_dir(root, "me", fid) / "perf.json").write_text("{}")  # a cache of the stored fit

    p = F.grow_request(root, "me", before, [runs[4], runs[3], runs[5]])
    assert p["ids"] == [*runs[:4], runs[4], runs[5]] and p["replaces"] == p["start_from"] == fid
    assert (p["n_boot"], p["cv"], p["name"]) == (6, True, None)
    ctx = FakeCtx(root, p)
    res = fit_kind.run(ctx)
    assert res["fit_id"] == fid and res["n_sessions"] == 6 and ctx.of("fit") == [{"type": "fit", "fit_id": fid}]

    meta = F.read_meta(root, "me", fid)
    new = F.load_fit(root, "me", fid)
    assert meta["id"] == fid and meta["name"] == "Autumn" and meta["n_sessions"] == 6
    assert new.session_ids == runs and new.ensemble.draws.shape[0] == 6 and meta["heldout_rms"] is not None
    assert meta["params"]["ids"] == runs and "replaces" not in meta["params"]
    assert not np.array_equal(new.theta, old.theta)
    assert F.get_current(root, "me", "run") == fid
    assert [m["id"] for m in F.list_fits(root, "me")] == [fid, other]  # no second copy, in the place it had
    d = F.fits_dir(root, "me")
    assert not (d / fid / "perf.json").exists() and list((d / F.STAGING).iterdir()) == []


def test_a_fit_by_the_selection_rules_or_a_rolling_one_has_no_list_to_add_to(root):
    runs = fx.seed_runs(root, "me", 6)
    fid = run(root, n_boot=0, cv=False)["fit_id"]
    with pytest.raises(ValueError, match="selection rules"):
        F.grow_request(root, "me", F.read_meta(root, "me", fid), runs[:1])
    rolling = {**F.read_meta(root, "me", fid), "kind": "rolling"}
    assert "rolling fit" in F.no_grow(rolling)
    ticked = run(root, ids=runs[:3], n_boot=0, cv=False)["fit_id"]
    meta = F.read_meta(root, "me", ticked)
    assert F.no_grow(meta) is None
    with pytest.raises(ValueError, match="already has that session"):
        F.grow_request(root, "me", meta, runs[:1])
    with pytest.raises(ValueError, match="no activities"):
        F.grow_request(root, "me", meta, ["9999"])


def test_an_automatic_name_follows_the_new_window_and_a_rename_meanwhile_holds(root):
    runs = fx.seed_runs(root, "me", 5)
    fid = run(root, ids=runs[:3], n_boot=0, cv=False, window={"kind": "single", "until": fj.UNTIL})["fit_id"]
    meta = F.read_meta(root, "me", fid)
    assert meta["name"].endswith(f"to {fj.UNTIL}") and F.given_name(meta) is None
    p = F.grow_request(root, "me", meta, runs[3:4])
    assert p["window"]["until"] is None  # through today, so a session later than the old Through date counts
    fit_kind.run(FakeCtx(root, p))
    meta = F.read_meta(root, "me", fid)
    assert meta["n_sessions"] == 4 and not meta["name"].endswith(f"to {fj.UNTIL}")
    assert meta["name"] == F.auto_name(meta["params"], meta["window"]["until"])

    p = F.grow_request(root, "me", meta, runs[4:])
    F.rename_fit(root, "me", fid, "Named since")  # while the request waits to run
    fit_kind.run(FakeCtx(root, p))
    assert F.read_meta(root, "me", fid)["name"] == "Named since"


def test_a_stop_that_cuts_the_checks_short_keeps_the_stored_fit(root):
    runs = fx.seed_runs(root, "me", 6)
    fid = run(root, ids=runs[:5], n_boot=40)["fit_id"]
    before = F.read_meta(root, "me", fid)
    ctx = FakeCtx(root, F.grow_request(root, "me", before, runs[5:]))
    ctx.stop_after = 6  # during the bootstrap
    assert fit_kind.run(ctx) == {"stopped": True}
    assert [e["stage"] for e in ctx.of("stage")] == ["fit", "runs", "cv", "ensemble"]  # in the checks, not before
    assert F.read_meta(root, "me", fid) == before and F.load_fit(root, "me", fid).session_ids == runs[:5]


def test_only_a_fit_of_the_sport_can_be_replaced(root):
    runs = fx.seed_runs(root, "me", 3)
    files = [(f"{60 + i}_ACTIVITY.fit", fx.synth_ride(i, fx.T0 + timedelta(days=i))) for i in range(3)]
    fx.A.add_files(root, "me", files)
    ride = run(root, sport="ride", ids=["60", "61", "62"], n_boot=0, cv=False)["fit_id"]
    with pytest.raises(ValueError, match="not a run fit"):
        run(root, ids=runs, n_boot=0, cv=False, replaces=ride)
    with pytest.raises(LookupError):
        run(root, ids=runs, n_boot=0, cv=False, replaces="20200101-000000-000000")
    assert [m["id"] for m in F.list_fits(root, "me")] == [ride]


def test_arrival_offers_to_add_new_sessions_to_a_ticked_current_fit(root):
    runs = fx.seed_runs(root, "me", 6)
    fid = run(root, ids=runs[1:], name="Autumn", n_boot=0, cv=False)["fit_id"]
    new = later(root, 2)
    out = F.on_arrival(root, "me", [*new, runs[0]])  # runs[0] is older than the fit's newest: no forecast, no offer
    assert [r["id"] for r in out["forecasts"]] == new and out["grow"] == {"run": "Autumn"}
    p = out["refit"]["run"]
    assert p["ids"] == [*runs[1:], *new] and p["replaces"] == fid and p["cv"] is False
    assert fit_kind.run(FakeCtx(root, p))["fit_id"] == fid
    assert F.load_fit(root, "me", fid).session_ids == [*runs[1:], *new]

    rules = run(root, n_boot=0, cv=False)["fit_id"]  # by the selection rules: the refit as a new fit, as before
    F.set_current(root, "me", "run", rules)
    out = F.on_arrival(root, "me", later(root, 1, first_id=3000, days=40))
    assert out["grow"] is None and out["refit"]["run"]["start_from"] == rules and "replaces" not in out["refit"]["run"]


def test_refit_makes_a_ticked_fit_again_in_its_place_with_the_flags_of_the_day(root):
    runs = fx.seed_runs(root, "me", 6)
    fid = run(root, ids=runs[:5], name="Autumn", window={"kind": "single", "until": fj.UNTIL})["fit_id"]
    before = F.read_meta(root, "me", fid)
    A.annotate(root, "me", runs[1], bad=[{"from": 300, "to": 360, "reason": "strap"}])
    assert [x["id"] for x in F.performance(root, "me", fid) if x["bad_differs"]] == [runs[1]]

    p = F.remake_request(before)
    assert p["ids"] == runs[:5] and p["replaces"] == p["start_from"] == fid and p["name"] is None
    assert p["window"]["until"] == fj.UNTIL and (p["n_boot"], p["cv"]) == (6, True)  # as the fit was made
    assert fit_kind.run(FakeCtx(root, p))["fit_id"] == fid
    meta = F.read_meta(root, "me", fid)
    assert meta["name"] == "Autumn" and meta["n_sessions"] == 5 and meta["window"]["until"] == fj.UNTIL
    assert meta["bad"] == {runs[1]: [[300.0, 360.0]]} and meta["created"] >= before["created"]
    assert not any(x["bad_differs"] for x in F.performance(root, "me", fid))
    assert [m["id"] for m in F.list_fits(root, "me")] == [fid]


def test_refit_of_a_fit_by_the_selection_rules_takes_the_library_of_the_day(root):
    runs = fx.seed_runs(root, "me", 5)
    fid = run(root, n_boot=0, cv=False)["fit_id"]  # through today
    new = later(root, 2)
    assert F.no_remake(F.read_meta(root, "me", fid)) is None
    assert fit_kind.run(FakeCtx(root, F.remake_request(F.read_meta(root, "me", fid))))["fit_id"] == fid
    assert F.load_fit(root, "me", fid).session_ids == [*runs, *new]
    assert F.read_meta(root, "me", fid)["params"]["ids"] is None

    rolling = {**F.read_meta(root, "me", fid), "kind": "rolling"}
    assert "Rolling fit" in F.no_remake(rolling)
    with pytest.raises(ValueError, match="cannot be refitted in its place"):
        F.remake_request(rolling)
