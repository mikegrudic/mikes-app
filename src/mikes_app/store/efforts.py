"""Best efforts of a profile's sessions for the Model tab, under a stored fit (see ``mikes_app.core.efforts``).

Runs: the effort is grade-adjusted speed v * f(g), with the fit's grade factor at its fitted parameters and each
run loaded as the fit loads runs (its grade window and speed source). The fit's parameter draws give intervals,
approximately: each draw is evaluated on the windows that are best under the fitted parameters (the best window
of each of the CONTENDERS best sessions at that duration) and takes the highest of them, so a window elsewhere
that a draw would favour is missed. Rides: the effort is the recorded power, with no model in it.

Sessions: every activity of the fit's sport that is not excluded and has the channel (runs need altitude, rides
power), with the stretches flagged now removed. Each session's curve under the fitted parameters is cached, for
runs in the fit's ``efforts.npz``, for rides in the profile's ``cache/efforts_ride.npz``, keyed by the raw file
and the flagged stretches.
"""

import io
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import numpy as np
from hrmodel.fit import Fit

from mikes_app.core import efforts as E
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json, write_bytes

CONTENDERS = 5  # sessions per duration whose best windows each draw is evaluated on
DRAW_BLOCK = 32  # draws evaluated at once (memory: block x seconds of a session)
CACHE_VERSION = 1


@dataclass
class Line:
    """The best efforts of the sessions in one date range. ``env.start`` is the start of each record's window in
    seconds on its session's clock; ``env.which`` indexes ``rows``. ``draws`` (K, D) is the envelope under each
    parameter draw, for runs under a fit with draws. ``mono`` and ``mono_draws`` are the same made monotone."""

    lo: date | None
    hi: date | None
    rows: list[dict]
    env: E.Envelope
    draws: np.ndarray | None = None
    mono: E.Envelope | None = None
    mono_draws: np.ndarray | None = None


def candidates(root: Path, pid: str, sport: str) -> list[dict]:
    """Activity rows of the sport that best efforts may use, oldest first."""
    need = "has_altitude" if sport == "run" else "has_power"
    rows = A.list_activities(root, pid, sport=sport)
    out = [r for r in rows if not r["exclude"] and not r.get("error") and r["start"] and r.get(need)]
    return sorted(out, key=lambda r: r["start"])


def local_date(row: dict) -> date:
    return datetime.fromisoformat(row["start"]).astimezone().date()


def in_range(row: dict, lo: date | None, hi: date | None) -> bool:
    d = local_date(row)
    return (lo is None or d >= lo) and (hi is None or d <= hi)


class Source:
    """How one fit's sessions are loaded and turned into effort."""

    def __init__(self, root: Path, pid: str, fid: str):
        d = F.fit_dir(root, pid, fid)
        self.root, self.pid = root, pid
        self.fit, self.meta = Fit.load(d), read_json(d / "meta.json")
        self.sport = self.meta["sport"]
        self.params = self.meta["params"]
        self.bad = A.bad_spans(root, pid)
        if self.sport == "run":
            self.model = F.model_for(self.fit)
            if not hasattr(self.model, "grade_factor"):
                raise ValueError(f"model {self.model.name} has no grade factor, so no grade-adjusted pace")
            self.cache = d / "efforts.npz"
        else:
            self.model = None
            self.cache = A.cache_dir(root, pid) / "efforts_ride.npz"

    def session(self, aid: str):
        s = A.load_session(self.root, self.pid, aid, F.grade_window(self.params), F.run_speed(self.params))
        return A.drop_bad(s, self.bad.get(aid, []))

    def effort(self, s, theta=None) -> np.ndarray:
        if self.sport == "run":
            th = self.fit.theta if theta is None else theta
            return s.channels["v"] * self.model.grade_factor(th, s.channels["g"])
        return s.channels["w"]

    def fingerprint(self, aid: str) -> str:
        return json.dumps(A.fingerprint(self.root, self.pid, aid) + [self.bad.get(aid, [])])


def grid_of(s, x: np.ndarray) -> E.Grid:
    ok = np.isfinite(x)
    return E.to_grid(s.t, E.piece_starts(s.t, s.reset, ok), ok)


def session_curve(s, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(best, start): a session's curve on the duration grid and each window's start on its clock (s)."""
    g = grid_of(s, x)
    best, i = E.mean_max(x[g.rec], g.room)
    return best, np.where(i >= 0, g.t[np.maximum(i, 0)] if len(g) else np.nan, np.nan)


def _read_cache(path: Path) -> dict:
    try:
        with np.load(path) as z:
            if int(z["version"]) != CACHE_VERSION or not np.array_equal(z["durations"], E.DURATIONS):
                return {}
            return {a: (fp, b, s) for a, fp, b, s in zip(z["ids"], z["fps"], z["best"], z["start"], strict=True)}
    except (OSError, KeyError, ValueError):
        return {}


def _write_cache(path: Path, entries: dict) -> None:
    ids = sorted(entries)
    D = len(E.DURATIONS)
    buf = io.BytesIO()
    np.savez(
        buf,
        version=CACHE_VERSION,
        durations=E.DURATIONS,
        ids=np.array(ids, dtype=str),
        fps=np.array([entries[a][0] for a in ids], dtype=str),
        best=np.array([entries[a][1] for a in ids], float).reshape(len(ids), D),
        start=np.array([entries[a][2] for a in ids], float).reshape(len(ids), D),
    )
    write_bytes(path, buf.getvalue())


def curves(src: Source, rows: list[dict]) -> tuple[dict, list[tuple[str, str]]]:
    """({aid: (best, start)}, skipped [(aid, reason)]) for the rows, from the cache where it holds."""
    cache = _read_cache(src.cache)
    out, skipped, changed = {}, [], False
    for r in rows:
        aid = r["id"]
        fp = src.fingerprint(aid)
        hit = cache.get(aid)
        if hit is not None and hit[0] == fp:
            out[aid] = (hit[1], hit[2])
            continue
        try:
            s = src.session(aid)
        except ValueError as e:
            skipped.append((aid, str(e)))
            continue
        out[aid] = session_curve(s, src.effort(s))
        cache[aid] = (fp, *out[aid])
        changed = True
    if changed:
        _write_cache(src.cache, cache)
    return out, skipped


def draw_envelopes(src: Source, lines: list[Line], by_id: dict) -> None:
    """Each line's envelope under every parameter draw, from its contenders' best windows (see the module)."""
    draws = src.fit.ensemble.draws
    K, D = len(draws), len(E.DURATIONS)
    jobs = {}  # aid -> [(line index, duration index, contender rank, window start)]
    vals = []
    for li, line in enumerate(lines):
        ids = [r["id"] for r in line.rows]
        best = np.array([by_id[a][0] for a in ids]).reshape(len(ids), D)
        start = np.array([by_id[a][1] for a in ids]).reshape(len(ids), D)
        top = E.contenders(best, CONTENDERS)
        for j in range(D):
            for m, i in enumerate(top[j]):
                if i >= 0:
                    jobs.setdefault(ids[i], []).append((li, j, m, start[i, j]))
        vals.append(np.full((K, D, CONTENDERS), np.nan))
    for aid, todo in jobs.items():
        s = src.session(aid)
        g = grid_of(s, src.effort(s))
        li, j, m, t0 = (np.array(v) for v in zip(*todo, strict=True))
        at = np.searchsorted(g.t, t0)
        dur = E.DURATIONS[j]
        for k0 in range(0, K, DRAW_BLOCK):
            x = np.array([src.effort(s, th)[g.rec] for th in draws[k0 : k0 + DRAW_BLOCK]])
            c = np.concatenate([np.zeros((len(x), 1)), np.cumsum(x, axis=1)], axis=1)
            w = E.window_means(c, at, dur)  # (block, windows)
            for q in range(len(todo)):
                vals[li[q]][k0 : k0 + DRAW_BLOCK, j[q], m[q]] = w[:, q]
    for line, v in zip(lines, vals, strict=True):
        with np.errstate(all="ignore"):
            line.draws = np.where(np.isnan(v).all(axis=2), np.nan, np.nanmax(np.where(np.isnan(v), -np.inf, v), axis=2))


def best_efforts(root: Path, pid: str, fid: str, ranges: list[tuple[date | None, date | None]]):
    """(source, [Line per range], skipped): the best efforts of the fit's sport in each date range (inclusive
    local dates, None for open)."""
    src = Source(root, pid, fid)
    rows = candidates(root, pid, src.sport)
    want = [r for r in rows if any(in_range(r, lo, hi) for lo, hi in ranges)]
    by_id, skipped = curves(src, want)
    D = len(E.DURATIONS)
    lines = []
    for lo, hi in ranges:
        rs = [r for r in want if r["id"] in by_id and in_range(r, lo, hi)]
        best = np.array([by_id[r["id"]][0] for r in rs]).reshape(len(rs), D)
        start = np.array([by_id[r["id"]][1] for r in rs]).reshape(len(rs), D)
        lines.append(Line(lo, hi, rs, E.envelope(best, start)))
    ens = src.fit.ensemble
    if src.sport == "run" and ens is not None and len(ens.draws):
        draw_envelopes(src, lines, by_id)
    for line in lines:
        line.mono = E.monotone_envelope(line.env)
        line.mono_draws = None if line.draws is None else E.monotone(line.draws)
    return src, lines, skipped
