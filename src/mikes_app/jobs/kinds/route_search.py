"""Route search: vertmaxxer's ``find_route`` in this job's process, streaming the searched network and each better
route, then storing the result in the route library.

Params (written by ``server/routes_finder.py``): ``kwargs`` for find_route in vertmaxxer's units, ``curves``
{"road": spec, "trail": spec} (a curve id, or {"fit": id, "curve": "road" | "trail"} for a run fit's own curve),
``units``, ``settings`` (Info rows describing the request), ``plan_target`` (the planner's target for the route: the
GAP, pace or TAP of a time budget, or null), ``fit`` (the search's model, a run fit's id or null), ``hold`` (what the
route's first plan holds even) and ``tap`` (a time-at-TAP budget's {"pace", "s", "delta"}: the trail table's factors
are multiplied by s, so that vertmaxxer's time at a GAP pace of the TAP is the time at the TAP).

The stored route keeps the search's own elevation and road flags (``searched.npz``), and its saved plan settings
start as the search scored it, pinned to its model, so the pacing plan's time is the time the search budgeted.

Events besides ``progress``:

- ``{"type": "network", "n": k, "file": "network-k.json", "n_edges": E}`` whenever the searched network changes.
  The file holds ``{"edges": [{"lat": [...], "lon": [...], "kind": "road" | "trail"}], "bbox": {"lat": [s, n],
  "lon": [w, e]}}``; route events index into it.
- ``{"type": "route", "network": k, "edges": [i, ...], "runs": [1 | 2, ...], "gain_m", "bound_m", "score_m",
  "gain_str", "bound_str", "score_str", "elapsed_s", "elapsed_str", "final", "status",
  "trace": [[elapsed_s, gain, bound, score], ...], "unit"}`` for the best route so far, at most every ``EVERY``
  seconds and always the final one. ``trace`` holds every improvement since the previous route event, in ``unit``
  (ft or m). The bound is on the score, what the search maximises: the gain less the turnaround costs, the gain
  itself where a shape has none. ``bound`` is null when the search has none (a climb target's bound is a distance,
  shown in ``status``), ``score`` when vertmaxxer does not report one.
"""

import dataclasses
import threading
import time

import numpy as np

from mikes_app.jobs import JobError
from mikes_app.server import fmt
from mikes_app.store.fs import write_json
from mikes_app.store.routes import LAST_PLAN, add_route, save_plan, save_searched

EVERY = 0.5  # s between route events; improvements in between still reach the chart through ``trace``


def _write_tables(ctx, curves: dict, trail_scale: float = 1.0) -> tuple[str, str]:
    """The road and trail curves as table files in the job directory, so vertmaxxer never falls back to tables of
    its own; the trail one's factors times ``trail_scale``."""
    from mikes_app.server.routes_plan import search_curve
    from mikes_app.store import curves as curve_store

    paths = []
    for surface in ("road", "trail"):
        p = ctx.job_dir / f"{surface}_gap_table.dat"
        curve = search_curve(ctx.data_root, ctx.pid, curves[surface])
        curve_store.write_search_table(curve, p, trail_scale if surface == "trail" else 1.0)
        paths.append(str(p))
    return paths[0], paths[1]


class Live:
    """``on_route`` for find_route. Called on a solver thread; a flusher thread sends the latest route when the
    solver goes quiet, so the map never lags the search by more than EVERY."""

    def __init__(self, ctx, units: str):
        self.ctx, self.units = ctx, units
        self.per_m = 1.0 if units == "metric" else 1.0 / fmt.M_PER_FT
        self.lock = threading.Lock()
        self.edges = None
        self.k = 0
        self.pending = None
        self.trace = []
        self.last_emit = -np.inf
        self.gain_m = self.bound_m = self.score_m = None
        self.n_routes = 0
        self.t0 = time.monotonic()
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._flusher, daemon=True)
        self._thread.start()

    def _disp(self, m):
        return None if m is None else round(m * self.per_m, 1)

    def _network(self, edges):
        self.k += 1
        name = f"network-{self.k}.json"
        lat = np.concatenate([np.asarray(e["lat"], float) for e in edges])
        lon = np.concatenate([np.asarray(e["lon"], float) for e in edges])
        out = {
            "edges": [
                {
                    "lat": np.round(np.asarray(e["lat"], float), 5),
                    "lon": np.round(np.asarray(e["lon"], float), 5),
                    "kind": "road" if e.get("road") else "trail",
                }
                for e in edges
            ],
            "bbox": {"lat": [float(lat.min()), float(lat.max())], "lon": [float(lon.min()), float(lon.max())]},
        }
        write_json(self.ctx.job_dir / name, out)
        self.edges = edges
        self.ctx.emit({"type": "network", "n": self.k, "file": name, "n_edges": len(edges)})
        self.ctx.emit({"type": "progress", "message": f"searching {len(edges):,} trail and road sections"})

    def __call__(self, edges, m, gain_m, bound_m, elapsed_s, start=None, final=False, status=None, score_m=None):
        with self.lock:
            if edges is not self.edges:
                self._network(edges)
            t = time.monotonic() - self.t0
            self.trace.append([round(t, 2), self._disp(gain_m), self._disp(bound_m), self._disp(score_m)])
            self.gain_m, self.bound_m = float(gain_m), None if bound_m is None else float(bound_m)
            self.score_m = None if score_m is None else float(score_m)
            self.n_routes += 1
            m = np.asarray(m)
            used = np.flatnonzero(m > 0)
            self.pending = {
                "type": "route",
                "network": self.k,
                "edges": used,
                "runs": m[used],
                "gain_m": self.gain_m,
                "bound_m": self.bound_m,
                "score_m": self.score_m,
                "gain_str": fmt.elevation(self.gain_m, self.units),
                "bound_str": fmt.elevation(self.bound_m, self.units),
                "score_str": fmt.elevation(self.score_m, self.units),
                "elapsed_s": round(t, 2),
                "elapsed_str": fmt.duration(t),
                "final": bool(final),
                "status": status,
                "unit": "m" if self.units == "metric" else "ft",
            }
            if final or t - self.last_emit >= EVERY:
                self._emit(t)

    def _emit(self, t=None):
        ev = dict(self.pending, trace=self.trace)
        self.pending, self.trace = None, []
        self.last_emit = time.monotonic() - self.t0 if t is None else t
        self.ctx.emit(ev)
        scored = ev["score_m"] is not None and abs(ev["score_m"] - ev["gain_m"]) > 0.05
        msg = ev["status"] or f"gain {ev['gain_str']}, {f'score {ev["score_str"]}, ' if scored else ''}bound {ev['bound_str']}"
        self.ctx.emit({"type": "progress", "message": msg})

    def _flusher(self):
        while not self._done.wait(EVERY):
            with self.lock:
                if self.pending:
                    self._emit()

    def close(self):
        self._done.set()
        self._thread.join()
        with self.lock:
            if self.pending:
                self._emit()


def _legs(legs, min_m=50.0):
    """The turn list with consecutive legs of one name merged and short connectors folded into the leg before."""
    out = []
    for name, length in legs:
        if out and (out[-1][0] == name or length < min_m):
            out[-1][1] += length
        else:
            out.append([name, float(length)])
    return out


def info_rows(r, bound_m, units: str, settings: list, kwargs: dict, elapsed_s: float, stopped: bool,
              plain=None, score_m=None) -> list[dict]:  # fmt: skip
    """``plain``: for a time-at-TAP search, the route under its tables without the trail scaling, which give its
    flat-equivalent distance. ``score_m``: the score the bound is on, when it differs from the gain."""
    from vertmaxxer.core import MI_TO_M

    tap, plain = plain is not None, r if plain is None else plain
    rows = []
    add = lambda label, value: rows.append({"label": label, "value": value})
    add("Shape", f"{r.shape} ({r.details})")
    if r.end:
        add("End", f"{r.end[2]} ({r.end[0]:.5f}, {r.end[1]:.5f})")
    gain = fmt.elevation(r.gain_m, units)
    if r.proven:
        add("Gain", f"{gain}, proven the best possible")
    elif bound_m is not None and score_m is not None and abs(score_m - r.gain_m) > 0.05:
        add("Gain", f"{gain}, not proven the best: the search's bound {fmt.elevation(bound_m, units)} is on its "
                    f"score {fmt.elevation(score_m, units)}, the gain less the turnaround costs")
    elif bound_m is not None:
        add("Gain", f"{gain}; the search's bound {fmt.elevation(bound_m, units)}, not proven")
    else:
        add("Gain", f"{gain}, not proven the best")
    add("Unsmoothed gain", fmt.elevation(r.gain_raw_ft * fmt.M_PER_FT, units))
    add("Distance", fmt.distance(float(r.dist[-1]), units))
    flat = plain.flat_mi() * MI_TO_M
    flat_str = fmt.distance(flat, units)
    if r.closed:
        flat_str += f" ({fmt.distance(plain.flat_mi(True) * MI_TO_M, units)} reversed)"
    add("Flat-equivalent distance", flat_str)
    if tap:
        add("Time at TAP", fmt.duration(r.flat_mi() * kwargs["gap"] * 60, seconds=False))
    elif kwargs.get("gap"):
        add("Grade-adjusted time", fmt.duration(r.flat_mi() * kwargs["gap"] * 60, seconds=False))
    elif kwargs.get("pace"):
        add("Time at pace", fmt.duration(r.distance_mi * kwargs["pace"] * 60, seconds=False))
    add("Search", f"{'stopped early' if stopped else 'finished'} after {fmt.duration(elapsed_s)}")
    for i, (name, length) in enumerate(_legs(r.legs), 1):
        add(f"Leg {i}", f"{name}, {fmt.distance(length, units)}")
    return rows + settings


def run(ctx):
    import vertmaxxer as vm
    from vertmaxxer import core

    p = ctx.params
    units = p.get("units", "imperial")
    kwargs = dict(p["kwargs"])
    core.METRIC = units == "metric"  # vertmaxxer's own messages in the profile's units; this process only
    tap = p.get("tap")
    gap_model = _write_tables(ctx, p["curves"], tap["s"] if tap else 1.0)
    ctx.emit({"type": "progress", "message": "downloading trails and elevation"})
    live = Live(ctx, units)
    try:
        r = vm.find_route(**kwargs, gap_model=gap_model, on_route=live, stop=ctx.should_stop)
    except vm.VertmaxxerError as e:
        if ctx.should_stop():
            ctx.emit({"type": "progress", "message": str(e)})
            ctx.log(str(e))
            return {"route_id": None, "message": str(e)}
        raise JobError(str(e)) from e
    finally:
        live.close()
    elapsed = time.monotonic() - live.t0
    stopped = ctx.should_stop()

    gpx = ctx.job_dir / "route.gpx"
    name = f"{r.shape.capitalize()} {fmt.distance(float(r.dist[-1]), units)}, {fmt.elevation(r.gain_m, units)}"
    r.write_gpx(gpx, name)
    plain = None
    if tap:
        road_t, (g, f) = (core.gap_table(path) for path in gap_model)
        plain = dataclasses.replace(r, gap_tables=(road_t, (g, f / tap["s"])))
    rows = info_rows(r, live.bound_m, units, p.get("settings", []), kwargs, elapsed, stopped, plain, live.score_m)
    meta = add_route(
        ctx.data_root,
        ctx.pid,
        gpx.read_bytes(),
        name=name,
        source="finder",
        metadata={
            "info": rows,
            "job": ctx.job_dir.name,
            "shape": r.shape,
            "details": r.details,
            "gain_m": r.gain_m,
            "bound_m": live.bound_m,
            "proven": bool(r.proven),
            "stopped": stopped,
            "search": {"kwargs": kwargs, "curves": p["curves"], **{k: p.get(k) for k in ("fit", "hold", "tap")}},
        },
    )
    save_searched(ctx.data_root, ctx.pid, meta["id"], r.lat, r.lon, r.z,
                  np.ones(len(r.lat), bool) if r.street is None else r.street)  # fmt: skip
    first = {"as_searched": True, "target": p.get("plan_target"), "units": units}
    first.update({k: p[k] for k in ("hold", "fit") if p.get(k)})  # params from before these keep the defaults
    save_plan(ctx.data_root, ctx.pid, meta["id"], LAST_PLAN, first)
    ctx.log(f"stored route {meta['id']}: {name}")
    return {"route_id": meta["id"], "name": name, "stopped": stopped}
