"""Stretches flagged as bad data in the fit jobs: a corrupted stretch spoils a fit until it is flagged, flagged
samples reach neither the fit nor cross-validation nor the baselines, and the rolling cache keys on the flags."""

import importlib.util
import json
import time
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json
from mikes_app.store.profiles import create_profile

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("activity_fixtures", TESTS / "server" / "test_activities_api.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)


class Ctx:
    def __init__(self, root, params):
        self.data_root, self.pid, self.params = root, "me", params
        self.job_dir = root / "profiles" / "me" / "jobs" / f"j{time.monotonic_ns()}"
        self.job_dir.mkdir(parents=True)
        self.events = []

    def emit(self, event):
        self.events.append(json.loads(json.dumps(event, default=lambda x: x.tolist())))

    def should_stop(self):
        return False

    def log(self, msg):
        pass


def strap(t, hr, v):
    """The strap locks onto cadence for four minutes."""
    m = (t >= 480) & (t < 720)
    hr[m] = 172 + np.sin(t[m])
    return hr, v


def gps(t, hr, v):
    """GPS speed triples for three minutes (and the distance with it)."""
    m = (t >= 600) & (t < 780)
    v[m] *= 3
    return hr, v


CORRUPT = {1: strap, 2: gps}
FLAGS = {1: [{"from": 470, "to": 730, "reason": "strap"}], 2: [{"from": 590, "to": 790, "reason": "GPS"}]}
PARAMS = {"slow": False, "n_boot": 0, "compare": False, "window": {"kind": "single"}}
SHOWN = [0, 1, 5, 6, 7]  # k, tau, a, b, c: the slow stage is held


def library(root, corrupt, flag, n=5):
    """n synthetic runs, two of them with a corrupted stretch if ``corrupt``, those stretches flagged if ``flag``."""
    create_profile(root, "Me", pid="me")
    files = [
        (f"{1000 + i}_ACTIVITY.fit", fx.synth_run(i, fx.T0 + timedelta(days=2 * i), h=100 + i % 3,
                                                  corrupt=CORRUPT.get(i) if corrupt else None))
        for i in range(n)
    ]  # fmt: skip
    ids = [r["id"] for r in A.add_files(root, "me", files)["added"]]
    if flag:
        for i, bad in FLAGS.items():
            A.annotate(root, "me", ids[i], bad=bad)
    return ids


def fitted(root, ids):
    fid = fit_kind.run(Ctx(root, {**PARAMS, "ids": ids}))["fit_id"]
    d = F.fit_dir(root, "me", fid)
    return F.load_fit(root, "me", fid), read_json(d / "meta.json"), read_json(d / "baselines.json")["h"], d


@pytest.fixture
def four(tmp_path):
    """{(corrupt, flag): (fit, meta, baselines, fit dir, ids)} for the four combinations."""
    out = {}
    for corrupt in (False, True):
        for flag in (False, True):
            root = tmp_path / f"c{int(corrupt)}f{int(flag)}"
            ids = library(root, corrupt, flag)
            out[corrupt, flag] = (*fitted(root, ids), ids)
    return out


def test_a_corrupted_stretch_spoils_the_fit_until_it_is_flagged(four):
    clean, spoiled, flagged, clean_flagged = (four[k] for k in ((False, False), (True, False), (True, True),
                                                                (False, True)))  # fmt: skip
    for name, (f, m, b, *_) in (("clean", clean), ("corrupted", spoiled), ("corrupted, flagged", flagged)):
        print(f"{name:20s} k, tau, a, b, c = {np.round(f.theta[SHOWN], 3)}; held-out RMS {m['heldout_rms']:.3f} bpm; "
              f"baselines {np.round(b, 2)}")  # fmt: skip
    # flagged, the corrupted samples have no influence: the answer of the clean recording with the same flags (to
    # the centimetre rounding of the FIT file's distance, which the GPS fault offsets after its stretch)
    assert np.allclose(flagged[0].theta, clean_flagged[0].theta, rtol=1e-4)
    assert flagged[1]["heldout_rms"] == pytest.approx(clean_flagged[1]["heldout_rms"], rel=1e-4)
    # and it is the uncorrupted answer: the response (k, tau, a) within 2 %, held-out error and baselines alike
    k_tau_a = [0, 1, 5]
    assert np.allclose(flagged[0].theta[k_tau_a], clean[0].theta[k_tau_a], rtol=0.02)
    assert abs(flagged[1]["heldout_rms"] - clean[1]["heldout_rms"]) < 0.05
    assert np.allclose(flagged[2], clean[2], atol=0.3)
    # unflagged, the same data give a different model
    assert np.all(np.abs(spoiled[0].theta[k_tau_a] / clean[0].theta[k_tau_a] - 1) > 0.5)
    assert spoiled[1]["heldout_rms"] > 5 * clean[1]["heldout_rms"]
    assert np.max(np.abs(np.array(spoiled[2]) - clean[2])) > 10
    assert flagged[1]["bad"] == {flagged[4][1]: [[470.0, 730.0]], flagged[4][2]: [[590.0, 790.0]]}
    assert spoiled[1]["bad"] == {}


def test_flagged_samples_are_absent_from_cross_validation_and_the_fit(four):
    f, meta, _, d, ids = four[True, True]
    root = d.parents[3]  # <root>/profiles/me/fits/<fid>
    held = F.read_heldout(d)
    for i, aid in enumerate(ids):
        t = A.load_session(root, "me", aid).t
        out = A.bad_mask(t, A.bad_spans(root, "me").get(aid))
        assert len(held[i]) == len(f.pred[i]) == len(t) - out.sum()  # no prediction, so no residual, in a stretch
        assert out.any() == (i in FLAGS)
    v = F.session_under_fit(root, "me", meta["id"], ids[1])
    assert v["bad_used"] == [[470.0, 730.0]] and len(v["heldout"]) == v["keep"].sum() < len(v["full"].t)
    assert v["heldout_errors"][0] < 1.0  # the locked strap is not scored


def test_rolling_cache_keys_on_the_flags(tmp_path):
    root = tmp_path
    create_profile(root, "Me", pid="me")
    ids = fx.seed_runs(root, "me", 6, every_days=3)  # 09-01 .. 09-16
    params = {"slow": False, "n_boot": 0, "compare": False, "window": {"kind": "boxcar", "days": 7,
              "until": "2026-09-17"}, "grid": {"from": "2026-09-09", "step_days": 4}}  # fmt: skip

    def windows():
        ctx = Ctx(root, params)
        res = rolling_fit.run(ctx)
        return [e for e in ctx.events if e["type"] == "window"], F.read_meta(root, "me", res["fit_id"])

    first, _ = windows()
    assert [w["date"] for w in first] == ["2026-09-17", "2026-09-13", "2026-09-09"]
    assert not any(w["cached"] for w in first)
    A.annotate(root, "me", ids[3], bad=[{"from": 300, "to": 400}])  # 09-10: only the window ending 09-13 has it
    flagged, meta = windows()
    assert [w["cached"] for w in flagged] == [True, False, True] and meta["bad"] == {ids[3]: [[300.0, 400.0]]}
    assert flagged[1]["theta"] != first[1]["theta"]
    A.annotate(root, "me", ids[3], bad=[])
    again, meta = windows()
    assert all(w["cached"] for w in again) and meta["bad"] == {}  # the keys from before the flag still hold
    assert again[1]["theta"] == first[1]["theta"]
