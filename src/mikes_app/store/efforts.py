"""Best efforts of a profile's sessions for the Model tab, under a stored fit (see ``mikes_app.core.efforts``).

Runs: the effort is grade-adjusted speed v * f(g), with the fit's grade factor at its fitted parameters at every
grade, as its published curve and the heart-rate model have it. Under a joint road + trail fit each run takes its
own surface's curve. Each run is loaded as the fit loads runs (its grade window and speed source). The fit's
parameter draws give intervals, approximately: each draw is evaluated on the windows that are best under the fitted
parameters (the best window of each of the CONTENDERS best sessions at that duration, and the sessions' longest
windows the curve takes) and takes the highest of them, so a window elsewhere that a draw would favour is missed.
Rides: the effort is the recorded power, with no model in it.

In TAP, with a joint fit's Tap (see ``mikes_app.core.pacing.Tap``), each trail sample of a run takes its TAP speed
instead (``E.tap_effort``), trail by the run's labels as the fit sees them; road samples keep their GAP. Each draw
of the fit is paired with the Tap's draw of the same index, which carries its own offset.

Sessions: every activity of the fit's sport that is not excluded and has the channel (runs need altitude, rides
power), without the stretches flagged or detected now (see ``A.detect``), as a fit made now would see it. Each
session's curve and longest window under the fitted parameters are cached, for runs in the fit's ``efforts.npz``,
for rides in the profile's ``cache/efforts_ride.npz``, keyed by the raw file and those stretches. TAP curves are
cached apart, in the fit's ``efforts_tap.npz``, keyed by the Tap's parameters too.
"""

import io
import json
import threading
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import numpy as np
from hrmodel.fit import Fit

from mikes_app.core import capability as C
from mikes_app.core import efforts as E
from mikes_app.core import records as R
from mikes_app.core.pacing import Tap
from mikes_app.store import activities as A
from mikes_app.store import fits as F
from mikes_app.store import surface_labels as L
from mikes_app.store.fs import read_json, write_bytes

CONTENDERS = 5  # sessions per duration whose best windows each draw is evaluated on
DRAW_BLOCK = 32  # draws evaluated at once (memory: block x seconds of a session)
CACHE_VERSION = 4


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
    """How one fit's sessions are loaded and turned into effort: GAP, or TAP under ``tap`` (runs of a joint fit)."""

    def __init__(self, root: Path, pid: str, fid: str, tap: Tap | None = None):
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
            if F.is_joint(self.model):
                self.joint, self.surfaces = True, {r["id"]: r["surface"] for r in A.list_activities(root, pid, "run")}
        else:
            self.model = None
            self.cache = A.cache_dir(root, pid) / "efforts_ride.npz"
        self.tap = tap if self.sport == "run" else None
        if self.tap is not None:
            if not self.joint:
                raise ValueError("TAP needs a fit with road and trail grade curves")
            self.cache = d / "efforts_tap.npz"

    def session(self, aid: str):
        return F.load_for(self.root, self.pid, aid, {**self.params, "hourly": False}, surface=self.surfaces.get(aid))

    def factor(self, theta, g, surface="road") -> np.ndarray:
        """The model's grade factor on a surface (a joint fit's road or trail curve)."""
        return F.grade_factor(self.model, theta, g, surface if self.joint else "road")

    def factors(self, s, theta) -> np.ndarray:
        """A loaded run's grade factor per sample: under a joint fit, each sample's surface's curve."""
        g = s.channels["g"]
        if not self.joint:
            return self.factor(theta, g)
        return np.where(s.channels["trail"] > 0.5, self.factor(theta, g, "trail"), self.factor(theta, g, "road"))

    def effort(self, s, theta=None, j=None) -> np.ndarray:
        """Per sample: GAP (TAP under a Tap, with its draw j) at ``theta``, by default the fitted one; rides' power."""
        if self.sport != "run":
            return s.channels["w"]
        w = s.channels["v"] * self.factors(s, self.fit.theta if theta is None else theta)
        return w if self.tap is None else E.tap_effort(w, s.channels["trail"] > 0.5, self.tap, j)

    def draws(self) -> list[tuple[np.ndarray, int | None]]:
        """The fit's parameter draws, each with the index of its Tap draw (None without a Tap or its draws)."""
        draws = self.fit.ensemble.draws
        if self.tap is None or not self.tap.n_draws:
            return [(th, None) for th in draws]
        return [(th, j) for j, th in enumerate(draws[: self.tap.n_draws])]

    def fingerprint(self, aid: str) -> str:
        spans, _ = F.flagged_now(self.root, self.pid, aid, self.params, self.manual.get(aid, []))
        surface = [self.surfaces.get(aid) or "road"] if self.joint else []  # the curve a run takes
        if self.joint and self.params.get("trail_delta"):  # and where, by its map labels
            surface.append(L.digest(F.labels_for(self.root, self.pid, aid, self.params, surface[0])))
        tap = [] if self.tap is None else [repr(float(x)) for x in self.tap._params()]
        return json.dumps(A.fingerprint(self.root, self.pid, aid) + [spans, A.DETECTOR_VERSION] + surface + tap)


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
    draws = src.draws()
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
            x = np.array([src.effort(s, th, j)[g.rec] for th, j in draws[k0 : k0 + DRAW_BLOCK]])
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
                 draws: bool = True, tap: Tap | None = None):  # fmt: skip
    """(source, [Line per range], skipped): the best efforts of the fit's sport in each range. A range is (from,
    through), inclusive local dates (None for open), over the runs of ``surface`` (see ``candidates``; None: the
    fit's own, see ``fit_surface``, which ``source.surface`` then holds); or (from, through, ids), exactly the
    sessions in ``ids``, whatever their dates and surface. With ``capability``, runs' first line has its estimate.
    Without ``draws``, no line has envelopes under the fit's parameter draws (the slow part). With ``tap``, runs'
    efforts are in TAP."""
    src = Source(root, pid, fid, tap)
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


_ALL_TIME = threading.Lock()


def all_time_best(root: Path, pid: str, fid: str, tap: Tap | None = None) -> tuple[R.Best | None, Source]:
    """(the monotone curve over every run of a run fit's surface, or every ride of a ride fit, with the sessions'
    longest windows, as the Best efforts table reads it, in TAP with ``tap``; None without an effort) and the fit's
    source. A ride's curve is power (W) where a run's is speed."""
    with _ALL_TIME:  # a cold cache is filled once, not by every request waiting on it
        src, (line,), _ = best_efforts(root, pid, fid, [(None, None)], draws=False, tap=tap)
    d, env, _ = E.with_tail(line.env, line.tail)
    ok = np.isfinite(env.best)
    if not ok.any():
        return None, src
    return R.Best(d[ok], env.best[ok], [local_date(line.rows[k]) for k in env.which[ok]]), src


def fit_capability(root: Path, pid: str, fid: str) -> tuple[C.Capability | None, dict]:
    """(the capability estimate, meta.json) of a run fit over its date range and its surface, as Best efforts shows
    it for the fit's date range; None without an effort of a minute or more there."""
    meta = F.read_meta(root, pid, fid)
    _, (line,), _ = best_efforts(root, pid, fid, [fit_range(meta)], None, capability=True, draws=False)
    return line.cap, meta


@dataclass(frozen=True)
class Medal:
    """A record a session set: its best effort over ``duration_s`` (GAP speed in m/s, or power in W), from
    ``start_s`` on its clock, beat every earlier session's; ``previous`` is the best before it and ``previous_on``
    the day it was set, both None for the first effort that long."""

    duration_s: int
    value: float
    start_s: float
    previous: float | None
    previous_on: date | None


def medals(root: Path, pid: str, fid: str, aid: str) -> list[Medal]:
    """The records session ``aid`` set, as Strava gives them: at each of ``E.MEDAL_DURATIONS`` (runs from
    ``E.MEDAL_RUN_MIN_S``), its best effort beat that of every session before it. The sessions are those Best efforts
    uses (of the fit's sport; runs of the fit's surface, at GAP under its fitted parameters); one they leave out, such
    as an excluded run, has none."""
    meta = F.read_meta(root, pid, fid)
    surface = fit_surface(meta) if meta.get("sport") == "run" else "all"
    rows = candidates(root, pid, meta.get("sport"), surface)
    k = next((i for i, r in enumerate(rows) if r["id"] == aid), None)
    if k is None:
        return []
    with _ALL_TIME:  # shares the cache Best efforts fills
        by_id, _ = curves(Source(root, pid, fid), rows[: k + 1])
    if aid not in by_id:
        return []
    lo = E.MEDAL_RUN_MIN_S if meta["sport"] == "run" else 0
    durations = [d for d in E.MEDAL_DURATIONS if d >= lo]
    cols = np.searchsorted(E.DURATIONS, durations)
    mine, start = by_id[aid][0][cols], by_id[aid][1][cols]
    earlier = [r for r in rows[:k] if r["id"] in by_id]
    before = np.array([by_id[r["id"]][0][cols] for r in earlier]).reshape(len(earlier), len(cols))
    out = []
    for j, d in enumerate(durations):
        if not np.isfinite(mine[j]):
            continue
        prev = before[:, j]
        if not np.isfinite(prev).any():
            out.append(Medal(d, float(mine[j]), float(start[j]), None, None))
        elif mine[j] > np.nanmax(prev):
            i = int(np.nanargmax(prev))
            out.append(Medal(d, float(mine[j]), float(start[j]), float(prev[i]), local_date(earlier[i])))
    return out
