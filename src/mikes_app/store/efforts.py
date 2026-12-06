"""Best efforts of a profile's sessions for the Model tab, under a stored fit (see ``mikes_app.core.efforts``).

Runs: the effort is grade-adjusted speed v * f(g), with the fit's grade factor at its fitted parameters on the
grades the fit covers (those of its stored grade table) and, past them, the published curve's rule: Strava's curve
scaled to meet the factor at each end. Under a joint road + trail fit each run takes its own surface's curve. Each
run is loaded as the fit loads runs (its grade window and speed source). The fit's parameter draws give intervals,
approximately: each draw is evaluated on the windows that are best under the fitted parameters (the best window
of each of the CONTENDERS best sessions at that duration, and the sessions' longest windows the curve takes) and
takes the highest of them, so a window elsewhere that a draw would favour is missed. Rides: the effort is the
recorded power, with no model in it.

Sessions: every activity of the fit's sport that is not excluded and has the channel (runs need altitude, rides
power), without the stretches flagged or detected now (see ``A.detect``), as a fit made now would see it. Each
session's curve and longest window under the fitted parameters are cached, for runs in the fit's ``efforts.npz``,
for rides in the profile's ``cache/efforts_ride.npz``, keyed by the raw file and those stretches.
"""

import io
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import numpy as np
from hrmodel.fit import Fit

from mikes_app.core import capability as C
from mikes_app.core import efforts as E
from mikes_app.core.curves import outside_with_strava
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store.fs import read_json, write_bytes

CONTENDERS = 5  # sessions per duration whose best windows each draw is evaluated on
DRAW_BLOCK = 32  # draws evaluated at once (memory: block x seconds of a session)
CACHE_VERSION = 3


@dataclass
class Line:
    """The best efforts of the sessions in one date range. ``env.start`` is the start of each record's window in
    seconds on its session's clock; ``env.which`` indexes ``rows``. ``draws`` (K, D) is the envelope under each
    parameter draw, for runs under a fit with draws. ``mono`` and ``mono_draws`` are the same made monotone.
    ``tail`` holds the sessions' longest windows that lie off the grid and set the monotone curve (see
    ``E.tail_points``), ``tail_draws`` (K, T) their means under each draw. ``cap`` is the capability estimate
    (see ``mikes_app.core.capability``), for the first range of runs when asked."""

    lo: date | None
    hi: date | None
    rows: list[dict]
    env: E.Envelope
    tail: E.Envelope
    draws: np.ndarray | None = None
    tail_draws: np.ndarray | None = None
    mono: E.Envelope | None = None
    mono_draws: np.ndarray | None = None
    cap: C.Capability | None = None


SURFACES = ("road", "trail", "all")


def candidates(root: Path, pid: str, sport: str, surface: str = "all") -> list[dict]:
    """Activity rows of the sport that best efforts may use, oldest first; runs of the ``surface`` only ("road",
    "trail", or "all", which also takes runs of neither, see ``A.effective_surface``)."""
    need = "has_altitude" if sport == "run" else "has_power"
    rows = A.list_activities(root, pid, sport=sport)
    out = [r for r in rows if not r["exclude"] and not r.get("error") and r["start"] and r.get(need)]
    if sport == "run" and surface != "all":
        out = [r for r in out if r["surface"] == surface]
    return sorted(out, key=lambda r: r["start"])


def fit_surface(meta: dict) -> str:
    """The surface a run fit was made on, as a Best efforts choice; "all" for road + trail."""
    return meta.get("surface") if meta.get("surface") in ("road", "trail") else "all"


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
        self.manual = A.bad_spans(root, pid)
        self.surface = None  # runs: the surface chosen, set by best_efforts
        self.joint, self.surfaces = False, {}  # a joint fit, and each run's surface under it
        if self.sport == "run":
            self.model = F.model_for(self.fit)
            if not hasattr(self.model, "grade_factor"):
                raise ValueError(f"model {self.model.name} has no grade factor, so no grade-adjusted pace")
            self.cache = d / "efforts.npz"
            self.fitted_by = {}  # surface -> the grades the fit covers, from its grade table
            for surface in F.SURFACES:
                if (d / F.curve_file(surface)).is_file():
                    with np.load(d / F.curve_file(surface)) as z:
                        g = z["grade_pct"]
                    if len(g) >= 2:
                        self.fitted_by[surface] = (float(g[0]), float(g[-1]))
            self.fitted = self.fitted_by.get("road")  # the grades the (road) curve covers
            if F.is_joint(self.model):
                self.joint, self.surfaces = True, {r["id"]: r["surface"] for r in A.list_activities(root, pid, "run")}
        else:
            self.model = None
            self.cache = A.cache_dir(root, pid) / "efforts_ride.npz"

    def session(self, aid: str):
        return F.load_for(self.root, self.pid, aid, {**self.params, "hourly": False}, surface=self.surfaces.get(aid))

    def factor(self, theta, g, surface="road") -> np.ndarray:
        """The grade factor on a surface (a joint fit's road or trail curve): the model's on the fitted grades, the
        published curve's rule past them."""
        surface = surface if self.joint else "road"
        f = F.grade_factor(self.model, theta, g, surface)
        if surface not in self.fitted_by:
            return f
        lo, hi = self.fitted_by[surface]
        f_lo, f_hi = F.grade_factor(self.model, theta, np.array([lo, hi]), surface)
        return outside_with_strava(g, f, lo, hi, f_lo, f_hi)

    def effort(self, s, theta=None) -> np.ndarray:
        if self.sport == "run":
            th = self.fit.theta if theta is None else theta
            return s.channels["v"] * self.factor(th, s.channels["g"], F.surface_of(s))
        return s.channels["w"]

    def fingerprint(self, aid: str) -> str:
        spans, _ = F.flagged_now(self.root, self.pid, aid, self.params, self.manual.get(aid, []))
        surface = [self.surfaces.get(aid) or "road"] if self.joint else []  # the curve a run takes
        return json.dumps(A.fingerprint(self.root, self.pid, aid) + [spans, A.DETECTOR_VERSION] + surface)


def grid_of(s, x: np.ndarray) -> E.Grid:
    ok = np.isfinite(x)
    return E.to_grid(s.t, E.piece_starts(s.t, s.reset, ok), ok)


def session_curve(s, x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(best, start, tail): a session's curve on the duration grid, each window's start on its clock (s), and its
    longest window as [duration (s), mean, start] (NaN without one)."""
    g = grid_of(s, x)
    best, i = E.mean_max(x[g.rec], g.room)
    start = np.where(i >= 0, g.t[np.maximum(i, 0)] if len(g) else np.nan, np.nan)
    if not len(g):
        return best, start, np.full(3, np.nan)
    n = int(g.room.max())
    b, k = E.mean_max(x[g.rec], g.room, np.array([n]))
    return best, start, np.array([n, b[0], g.t[k[0]]])


def _read_cache(path: Path) -> dict:
    try:
        with np.load(path) as z:
            if int(z["version"]) != CACHE_VERSION or not np.array_equal(z["durations"], E.DURATIONS):
                return {}
            cols = (z["ids"], z["fps"], z["best"], z["start"], z["tail"])
            return {a: (fp, b, s, t) for a, fp, b, s, t in zip(*cols, strict=True)}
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
        tail=np.array([entries[a][3] for a in ids], float).reshape(len(ids), 3),
    )
    write_bytes(path, buf.getvalue())


def curves(src: Source, rows: list[dict]) -> tuple[dict, list[tuple[str, str]]]:
    """({aid: (best, start, tail)}, skipped [(aid, reason)]) for the rows (see ``session_curve``), from the cache
    where it holds."""
    cache = _read_cache(src.cache)
    out, skipped, changed = {}, [], False
    for r in rows:
        aid = r["id"]
        fp = src.fingerprint(aid)
        hit = cache.get(aid)
        if hit is not None and hit[0] == fp:
            out[aid] = hit[1:]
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
    """Each line's envelope under every parameter draw, from its contenders' best windows (see the module), and its
    tail points' means under every draw."""
    draws = src.fit.ensemble.draws
    K, D = len(draws), len(E.DURATIONS)
    jobs = {}  # aid -> [(line index, column, contender rank, window start, duration)]; columns from D: tail points
    vals = []
    for li, line in enumerate(lines):
        ids = [r["id"] for r in line.rows]
        best = np.array([by_id[a][0] for a in ids]).reshape(len(ids), D)
        start = np.array([by_id[a][1] for a in ids]).reshape(len(ids), D)
        top = E.contenders(best, CONTENDERS)
        for j in range(D):
            for m, i in enumerate(top[j]):
                if i >= 0:
                    jobs.setdefault(ids[i], []).append((li, j, m, start[i, j], E.DURATIONS[j]))
        tail = line.tail
        for q in range(len(tail.best)):
            jobs.setdefault(ids[tail.which[q]], []).append((li, D + q, 0, tail.start[q], tail.held[q]))
        vals.append(np.full((K, D + len(tail.best), CONTENDERS), np.nan))
    for aid, todo in jobs.items():
        s = src.session(aid)
        g = grid_of(s, src.effort(s))
        li, j, m, t0, dur = (np.array(v) for v in zip(*todo, strict=True))
        at = np.searchsorted(g.t, t0)
        dur = dur.astype(int)
        for k0 in range(0, K, DRAW_BLOCK):
            x = np.array([src.effort(s, th)[g.rec] for th in draws[k0 : k0 + DRAW_BLOCK]])
            c = np.concatenate([np.zeros((len(x), 1)), np.cumsum(x, axis=1)], axis=1)
            w = E.window_means(c, at, dur)  # (block, windows)
            for q in range(len(todo)):
                vals[li[q]][k0 : k0 + DRAW_BLOCK, j[q], m[q]] = w[:, q]
    for line, v in zip(lines, vals, strict=True):
        with np.errstate(all="ignore"):
            peak = np.where(np.isnan(v).all(axis=2), np.nan, np.nanmax(np.where(np.isnan(v), -np.inf, v), axis=2))
        line.draws, line.tail_draws = peak[:, :D], peak[:, D:]


def fit_range(meta: dict) -> tuple[date | None, date | None]:
    """The local dates a fit's window covers: from its start to its end date (``until``). The start is the end
    minus the boxcar's days, or minus EXP_CUT time constants for an exponential window (where its weight is cut
    to 0), raised to the fit's From date; a single window starts at its From date, open (None) without one. A
    rolling fit is stored as its newest window, whose From is the first window's end, so From does not apply."""
    w = meta["window"]
    end = F.window_end(w["until"])
    span = F.window_span(w, end)
    lo = span.astimezone().date() if span is not None else None
    if w.get("from") and meta.get("kind") != "rolling":
        f = date.fromisoformat(w["from"])
        lo = f if lo is None else max(lo, f)
    return lo, date.fromisoformat(w["until"])


def best_efforts(root: Path, pid: str, fid: str, ranges: list[tuple], surface=None, capability: bool = False,
                 draws: bool = True):  # fmt: skip
    """(source, [Line per range], skipped): the best efforts of the fit's sport in each range. A range is (from,
    through), inclusive local dates (None for open), over the runs of ``surface`` (see ``candidates``; None: the
    fit's own, see ``fit_surface``, which ``source.surface`` then holds); or (from, through, ids), exactly the
    sessions in ``ids``, whatever their dates and surface. With ``capability``, runs' first line has its estimate.
    Without ``draws``, no line has envelopes under the fit's parameter draws (the slow part)."""
    src = Source(root, pid, fid)
    src.surface = None if src.sport != "run" else surface or fit_surface(src.meta)
    if src.surface not in (None, *SURFACES):
        raise ValueError(f"surface must be one of {', '.join(SURFACES)}, not {surface!r}")
    everything = candidates(root, pid, src.sport)
    of_surface = {r["id"] for r in candidates(root, pid, src.sport, src.surface or "all")}

    def pick(rng):
        lo, hi, *ids = rng
        if ids and ids[0] is not None:
            return [r for r in everything if r["id"] in ids[0]]
        return [r for r in everything if r["id"] in of_surface and in_range(r, lo, hi)]

    picked = [pick(rng) for rng in ranges]
    want = list({r["id"]: r for rs in picked for r in rs}.values())
    by_id, skipped = curves(src, sorted(want, key=lambda r: r["start"]))
    D = len(E.DURATIONS)
    lines = []
    for rng, rows in zip(ranges, picked, strict=True):
        rs = [r for r in rows if r["id"] in by_id]
        best = np.array([by_id[r["id"]][0] for r in rs]).reshape(len(rs), D)
        start = np.array([by_id[r["id"]][1] for r in rs]).reshape(len(rs), D)
        held, mean, at = np.array([by_id[r["id"]][2] for r in rs], float).reshape(len(rs), 3).T
        env = E.envelope(best, start)
        lines.append(Line(rng[0], rng[1], rs, env, E.tail_points(env, held, mean, at)))
        if capability and src.sport == "run" and len(lines) == 1:  # the main range only
            lines[0].cap = C.estimate(best, start, np.c_[held, mean, at])
    ens = src.fit.ensemble
    if draws and src.sport == "run" and ens is not None and len(ens.draws):
        draw_envelopes(src, lines, by_id)
    for line in lines:
        line.mono = E.monotone_envelope(line.env)
        line.mono_draws = None if line.draws is None else E.monotone(line.draws)
    return src, lines, skipped


def fit_capability(root: Path, pid: str, fid: str) -> tuple[C.Capability | None, dict]:
    """(the capability estimate, meta.json) of a run fit over its date range and its surface, as Best efforts shows
    it for the fit's date range; None without an effort of a minute or more there."""
    meta = F.read_meta(root, pid, fid)
    _, (line,), _ = best_efforts(root, pid, fid, [fit_range(meta)], None, capability=True, draws=False)
    return line.cap, meta
