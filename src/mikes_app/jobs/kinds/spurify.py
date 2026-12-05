"""Summit side trips: vertmaxxer's ``spurify`` on a route in the library; the result is stored as a new route.

Params (written by ``server/routes_finder.py``): ``route_id``, ``kwargs`` for spurify in vertmaxxer's units,
``units``.
"""

from mikes_app.jobs import JobError
from mikes_app.server import fmt
from mikes_app.store import routes as route_store


def info_rows(s, base_name: str, units: str) -> list[dict]:
    r = s.route
    rows = []
    add = lambda label, value: rows.append({"label": label, "value": value})
    mi, ft = fmt.M_PER_MI, fmt.M_PER_FT
    add("From", base_name)
    add("Shape", f"{r.shape} ({r.details})")
    add(
        "Before",
        f"{fmt.elevation(s.base_gain_ft * ft, units)} over {fmt.distance(s.base_distance_mi * mi, units)}",
    )
    gain = r.gain_ft - s.base_gain_ft
    add(
        "After",
        f"{fmt.elevation(r.gain_m, units)} over {fmt.distance(float(r.dist[-1]), units)} "
        f"({'+' if gain >= 0 else '-'}{fmt.elevation(abs(gain) * ft, units)})"
        + (", proven the best possible" if r.proven else ""),
    )
    for i, t in enumerate(s.side_trips, 1):
        where = fmt.distance(t.leaves_at_mi * mi, units)
        summits = ", ".join(t.summits) or "connector, no summit"
        add(
            f"Side trip {i}",
            f"at {where}: {fmt.distance(t.length_mi * mi, units)} out and back, "
            f"{fmt.elevation(t.gain_ft * ft, units)}; {summits}",
        )
    if not s.side_trips:
        add("Side trips", "none: no summit side trip fits the budget")
    return rows


def run(ctx):
    import vertmaxxer as vm
    from vertmaxxer import core

    p = ctx.params
    units = p.get("units", "imperial")
    core.METRIC = units == "metric"  # vertmaxxer's own messages in the profile's units; this process only
    rid = p["route_id"]
    base = route_store.get_route(ctx.data_root, ctx.pid, rid)
    ctx.emit({"type": "progress", "message": "downloading trails, peaks and elevation"})
    try:
        s = vm.spurify(str(route_store.gpx_path(ctx.data_root, ctx.pid, rid)), **p["kwargs"], stop=ctx.should_stop)
    except vm.VertmaxxerError as e:
        if ctx.should_stop():
            ctx.emit({"type": "progress", "message": str(e)})
            return {"route_id": None, "message": str(e)}
        raise JobError(str(e)) from e
    stopped = ctx.should_stop()
    name = f"{base['name']} + summits"
    gpx = ctx.job_dir / "route.gpx"
    s.route.write_gpx(gpx, name)
    meta = route_store.add_route(
        ctx.data_root,
        ctx.pid,
        gpx.read_bytes(),
        name=name,
        source="finder",
        metadata={
            "info": info_rows(s, base["name"], units),
            "job": ctx.job_dir.name,
            "spurified_from": rid,
            "gain_m": s.route.gain_m,
            "proven": bool(s.route.proven),
            "stopped": stopped,
            "search": {"kwargs": p["kwargs"]},
        },
    )
    ctx.log(f"stored route {meta['id']}: {name}")
    return {"route_id": meta["id"], "name": name, "stopped": stopped}
