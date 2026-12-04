"""Regenerate the pacing goldens by running the legacy calculator (myg_training_2025/gap_calculator) under CPython.

    .venv/bin/python tests/tools/make_pacing_goldens.py [path/to/myg_training_2025]

Writes, under tests/data/:
  gpx_timed_outback.gpx       synthetic timed out-and-back with waypoints (input, not legacy output)
  pacing_goldens.json         metrics, split tables, per-unit averages and GPX-pace overlay, for a grid of settings
  pacing_points.npz           per-point arrays: ElevationProfile directly, and the factor and elapsed time of each
                              configuration

The calculator's Python lives in a JS template literal in index.html; it is extracted, unescaped and executed as is.
render() returns HTML with rounded strings, so its locals are captured with a tracer instead: the split-table loop
at each row, everything else on return. Legacy numbers are in display units (mi/ft or km/m, minutes); they are
converted to SI with the legacy's own conversion constants so the comparison isolates the pacing arithmetic.
"""

import datetime
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
ESCARPMENT = DATA / "Escarpment_Race.gpx"
TIMED = DATA / "gpx_timed_outback.gpx"

M_TO_MI = 0.0006213711922
M_TO_FT = 3.280839895
KM_PER_MI = 1.609344


def write_timed_fixture(path):
    """Out and back over a 120 m hill with GPS-like jitter, uneven speed and a pause. 'Bridge' is passed twice,
    'Summit' once at the turnaround; 'Elsewhere' is never visited and one waypoint has no name."""
    rng = np.random.default_rng(7)
    n_out = 400
    s = np.linspace(0.0, 3000.0, n_out)
    s = np.concatenate((s, s[-2::-1]))  # back the same way
    lat0, lon0 = 42.0, -74.0
    lat = lat0 + s / 111_195.0 + rng.normal(0, 2e-6, len(s))
    lon = lon0 + 3e-4 * np.sin(s / 400.0) + rng.normal(0, 2e-6, len(s))
    ele = 300.0 + 120.0 * np.sin(np.pi * s / 3000.0) ** 2 + rng.normal(0, 0.5, len(s))
    grade = np.gradient(ele, np.arange(len(s)) * 7.5)
    speed = np.clip(3.0 * (1.0 - 4.0 * grade) + rng.normal(0, 0.2, len(s)), 0.8, 5.0)
    step = np.r_[0.0, np.abs(np.diff(s))]
    dt = step / speed
    dt[n_out + 50] += 90.0  # a pause
    t = 1_780_000_000.0 + np.round(np.cumsum(dt))
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="make_pacing_goldens">',
        "<metadata><name>Synthetic out and back</name></metadata>",
        f'<wpt lat="{lat0 + 1000 / 111_195.0!r}" lon="{lon0 + 3e-4 * float(np.sin(2.5))!r}"><name>Bridge</name></wpt>',
        f'<wpt lat="{lat0 + 3000 / 111_195.0!r}" lon="{lon0 + 3e-4 * float(np.sin(7.5))!r}"><name>Summit</name></wpt>',
        f'<wpt lat="{lat0 + 0.05!r}" lon="{lon0!r}"><name>Elsewhere</name></wpt>',
        f'<wpt lat="{lat0 + 2000 / 111_195.0!r}" lon="{lon0!r}"><name> </name></wpt>',
        "<trk><name>Synthetic out and back</name><trkseg>",
    ]
    for i in range(len(s)):
        ts = datetime.datetime.fromtimestamp(t[i], datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        ele_tag = "" if i in (5, 17) else f"<ele>{ele[i]:.2f}</ele>"  # two points without elevation
        lines.append(f'<trkpt lat="{float(lat[i])!r}" lon="{float(lon[i])!r}">{ele_tag}<time>{ts}</time></trkpt>')
    lines += ["</trkseg></trk>", "</gpx>", ""]
    path.write_text("\n".join(lines))


def load_legacy(repo):
    """The legacy page's Python namespace, plus the line numbers of the split-table appends in render()."""
    gapcalc = Path(repo) / "gap_calculator"
    sys.path.insert(0, str(gapcalc))
    import elevation_profile

    elevation_profile.GAP_TABLE_PATH = str(gapcalc / "strava_GAP_table.dat")
    html = (gapcalc / "index.html").read_text()
    start = html.index("pyodide.runPython(`") + len("pyodide.runPython(`")
    end = html.index("`);", start)
    raw = html[start:end]
    assert "${" not in raw and "\\`" not in raw
    assert raw.replace("\\\\", "").count("\\") == 0, "unexpected JS escape in the embedded Python"
    src = raw.replace("\\\\", "\\")
    ns = {"__name__": "legacy_page"}
    exec(compile(src, "<index.html>", "exec"), ns)
    lines = src.splitlines()
    split_line = 1 + next(i for i, ln in enumerate(lines) if "table_entries.append((mark_d, row))" in ln)
    info_line = 1 + next(i for i, ln in enumerate(lines) if "table_entries.append((wp_dist, row))" in ln)
    return ns, split_line, info_line, elevation_profile


def traced_render(ns, split_line, info_line):
    rows, final = [], {}
    code = ns["render"].__code__

    def local_trace(frame, event, arg):
        if event == "line" and frame.f_lineno == split_line:
            v = frame.f_locals
            rows.append(
                dict(
                    info=False,
                    mark_d=v["mark_d"],
                    label=v["label"],
                    is_wp=v["is_wp_styled"],
                    cum_min=v["cum_min"],
                    dur_min=v["dur_min"],
                    seg_len=v["seg_len"],
                    gain=v["gain"],
                )
            )
        elif event == "line" and frame.f_lineno == info_line:
            v = frame.f_locals
            rows.append(dict(info=True, mark_d=v["wp_dist"], label=v["name"], cum_min=v["cum_min"]))
        elif event == "return":
            final.update(dict(frame.f_locals))
        return local_trace

    def global_trace(frame, event, arg):
        return local_trace if frame.f_code is code else None

    sys.settrace(global_trace)
    try:
        ns["render"]()
    finally:
        sys.settrace(None)
    rows.sort(key=lambda r: r["mark_d"])  # as the legacy table is sorted
    return rows, final


# Settings grid. Distances in technical text are in the config's units, along the route as recorded.
BASE = dict(
    gpx="Escarpment_Race.gpx",
    model="strava",
    units="imperial",
    smoothing=30.0,
    target=("minutes", 360.0),
    fatigue=0.0,
    split_pct=0.0,
    bias=0.0,
    technical="",
    reverse=False,
    mode="distance",
)
CONFIGS = {
    "strava": {},
    "minetti": dict(model="minetti"),
    "fatigue": dict(fatigue=0.05),
    "minetti_fatigue": dict(model="minetti", fatigue=0.05),
    "positive_split": dict(split_pct=10.0),
    "negative_split": dict(split_pct=-8.0, fatigue=0.03),
    "bias_up": dict(bias=0.01),
    "bias_down": dict(bias=-0.03),
    "technical": dict(technical="3.2-4.5 20\n10-11.25 -10\n15.5-17 35%"),
    "technical_reverse": dict(technical="3.2-4.5 20\n10-11.25 -10", reverse=True),
    "reverse": dict(reverse=True),
    "metric": dict(units="metric"),
    "metric_technical_fatigue": dict(units="metric", technical="5-8 25\n20.5-22 10", fatigue=0.04),
    "distance_waypoints": dict(mode="distance-waypoints"),
    "waypoints": dict(mode="waypoints"),
    "waypoints_reverse": dict(mode="waypoints", reverse=True),
    "metric_waypoints_minetti": dict(units="metric", mode="waypoints", model="minetti", fatigue=0.02),
    "no_smoothing": dict(smoothing=0.0),
    "heavy_smoothing": dict(smoothing=200.0),
    "kitchen_sink": dict(
        model="minetti", units="metric", smoothing=60.0, split_pct=5.0, bias=0.005,
        technical="4-6 15\n12-14.5 30", reverse=True, mode="distance-waypoints", target=("minutes", 412.5),
    ),  # fmt: skip
    "target_gap_mi": dict(target=("gap", 14.0)),
    "target_pace_km": dict(units="metric", target=("pace", 9.5), fatigue=0.02),
    "target_gap_km_split": dict(units="metric", target=("gap", 8.0), split_pct=6.0),
    "default_target": dict(target=("default", None)),
    "default_target_metric_minetti": dict(target=("default", None), units="metric", model="minetti", bias=0.01),
    "timed": dict(gpx="gpx_timed_outback.gpx", target=("default", None), mode="distance-waypoints", fatigue=0.03),
    "timed_waypoints_metric": dict(gpx="gpx_timed_outback.gpx", target=("minutes", 50.0), mode="waypoints", units="metric"),
    "timed_reverse": dict(gpx="gpx_timed_outback.gpx", target=("default", None), reverse=True, mode="waypoints"),
}  # fmt: skip


DENSE = ("strava", "fatigue", "kitchen_sink", "timed")  # configurations whose per-point pace is also kept


def run_config(ns, split_line, info_line, cfg):
    st = ns["_state"]
    st.update(
        bytes=None, smoothing=30.0, total_time_minutes=120.0, fatigue_rate_per_hour=0.0, split_pct=0.0,
        units="imperial", splits_mode="distance", gap_model="strava", show_gpx_pace=True, reverse=False,
        step_averages=True, gap_bias_slope=0.0, technical_sections=[],
    )  # fmt: skip
    ns["set_bytes"]((DATA / cfg["gpx"]).read_bytes())
    ns["set_units"](cfg["units"])
    ns["set_smoothing"](cfg["smoothing"])
    ns["set_gap_model"](cfg["model"])
    ns["set_gap_bias"](cfg["bias"])
    ns["set_technical_sections"](cfg["technical"])
    technical_fwd = [list(t) for t in st["technical_sections"]]
    ns["set_reverse"](cfg["reverse"])  # mirrors the sections, as the page does
    ns["set_fatigue"](cfg["fatigue"])
    ns["set_split_pct"](cfg["split_pct"])
    ns["set_splits_mode"](cfg["mode"])

    metric = cfg["units"] == "metric"
    dc = KM_PER_MI if metric else 1.0
    # The page's JS: the fields it links, in minutes and min per display unit.
    effort_mi = ns["total_effort_mi_current"]()
    dist_mi = ns["total_distance_mi_current"]()
    gpx_min = ns["gpx_total_time_minutes"]()
    default_min = gpx_min if gpx_min is not None else ns["default_initial_time_minutes"]()
    kind, value = cfg["target"]
    # Per-display-unit paces become s/m through the page's own mile, so km = 1/(KM_PER_MI * M_TO_MI) m here.
    if kind == "minutes":
        minutes, target = value, ["time", value * 60.0]
    elif kind == "default":
        minutes, target = default_min, None
    elif kind == "gap":
        minutes, target = value * effort_mi * dc, ["gap", value * dc * 60.0 * M_TO_MI]
    else:
        minutes, target = value * dist_mi * dc, ["pace", value * dc * 60.0 * M_TO_MI]
    ns["set_total_time"](minutes)

    rows, v = traced_render(ns, split_line, info_line)

    # Legacy display units -> SI.
    if metric:
        dist_m, elev_m = 1000.0, 1.0  # m per display unit
        effort_m = 1.0 / (KM_PER_MI * M_TO_MI)
    else:
        dist_m, elev_m = 1.0 / M_TO_MI, 1.0 / M_TO_FT
        effort_m = 1.0 / M_TO_MI
    pace_si = 60.0 / dist_m  # (min per display distance) -> s/m
    gap_si = 60.0 / effort_m

    def name_of(label):
        return label.rsplit(" (", 1)[0]

    splits = []
    for r in rows:
        row = dict(distance_m=r["mark_d"] * dist_m, elapsed_s=r["cum_min"] * 60.0)
        if r["info"]:
            row.update(kind="passing", name=name_of(r["label"]))
        else:
            kind_ = "waypoint" if r["is_wp"] else ("finish" if r["label"] == "Finish" else "distance")
            row.update(
                kind=kind_,
                name=name_of(r["label"]) if kind_ == "waypoint" else None,
                gain_m=r["gain"] * elev_m,
                duration_s=r["dur_min"] * 60.0,
                pace_s_per_m=(r["dur_min"] / r["seg_len"]) * pace_si if r["seg_len"] > 0 else None,
            )
        splits.append(row)

    expect = dict(
        distance_m=float(v["distance"][-1]) * dist_m,
        flat_m=v["total_effort_disp"] * effort_m,
        gain_m=v["gain_disp"] * elev_m,
        grade_min=float(v["profile"].grade.min()),
        grade_max=float(v["profile"].grade.max()),
        time_s=minutes * 60.0,
        avg_pace_s_per_m=v["pace_min_per_unit"] * pace_si,
        avg_speed_m_per_s=v["avg_speed"] * dist_m / 3600.0,
        avg_gap_s_per_m=v["gap_pace_min_per_unit"] * gap_si,
        initial_gap_s_per_m=float(v["initial_gap_pace"]) * gap_si,
        final_gap_s_per_m=float(v["final_gap_pace"]) * gap_si,
        fatigue_per_h=v["effective_fatigue"],
        default_time_s=default_min * 60.0,
        linked_gap_s_per_m=(minutes / (effort_mi * dc)) * dc * 60.0 * M_TO_MI,
        linked_pace_s_per_m=(minutes / (dist_mi * dc)) * dc * 60.0 * M_TO_MI,
        technical_m=[list(t) for t in st["technical_sections"]],
        splits=splits,
        steps=dict(
            edges_m=(v["bin_edges"] * dist_m).tolist(),
            factor=v["gap_bin"].tolist(),
            pace_s_per_m=(v["pace_bin"] * pace_si).tolist(),
            vspeed_m_per_s=(v["vspeed_bin"] * elev_m / 3600.0).tolist(),
        ),
    )
    if "model_gap_bin" in v:
        expect["steps"]["gap_pace_s_per_m"] = (v["model_gap_bin"] * pace_si).tolist()
    ov = v["gpx_overlay"]
    if ov is not None:
        expect["overlay"] = dict(
            time_s=(ov["t_h_raw"] * 3600.0).tolist(),
            distance_m=(ov["d_raw"] * dist_m).tolist(),
            elevation_m=(ov["z_raw"] * elev_m).tolist(),
            grid_distance_m=(ov["d_grid"] * dist_m).tolist(),
            pace_s_per_m=(ov["pace"] * pace_si).tolist(),
            vspeed_m_per_s=(ov["vspeed"] * elev_m / 3600.0).tolist(),
            step_pace_s_per_m=(v["gpx_pace_bin"] * pace_si).tolist(),
            step_vspeed_m_per_s=(v["gpx_vspeed_bin"] * elev_m / 3600.0).tolist(),
        )
        if "gpx_gap_pace" in v:
            expect["overlay"]["gap_pace_s_per_m"] = (v["gpx_gap_pace"] * pace_si).tolist()
            expect["overlay"]["step_gap_pace_s_per_m"] = (v["gpx_gap_bin"] * pace_si).tolist()

    settings = dict(
        target=target,
        fatigue_per_h=cfg["fatigue"],
        split_pct=cfg["split_pct"],
        split_unit="km" if metric else "mi",
        split_mode=cfg["mode"],
        bias=cfg["bias"],
        technical=technical_fwd,
        smoothing_m=cfg["smoothing"],
        reverse=cfg["reverse"],
    )
    points = dict(
        factor=np.array(v["profile"].gap_factor),
        elapsed_min=np.array(v["split_minutes"]),
        pace_s_per_m=np.array(v["pace_min_per_unit_series"]) * pace_si,
        vspeed_m_per_s=np.array(v["vspeed_per_h"]) * elev_m / 3600.0,
    )
    return dict(gpx=cfg["gpx"], curve=cfg["model"], settings=settings, minutes=minutes, expect=expect), points


def main(repo):
    write_timed_fixture(TIMED)
    ns, split_line, info_line, ep = load_legacy(repo)

    configs, arrays = {}, {}
    for name, overrides in CONFIGS.items():
        cfg = {**BASE, **overrides}
        configs[name], points = run_config(ns, split_line, info_line, cfg)
        for key in ("factor", "elapsed_min") + (("pace_s_per_m", "vspeed_m_per_s") if name in DENSE else ()):
            arrays[f"{name}/{key}"] = points[key]
        print(f"{name}: {len(configs[name]['expect']['splits'])} split rows")

    # ElevationProfile itself, for the bitwise checks of the profile and the allocation.
    for gpx in ("Escarpment_Race.gpx", "gpx_timed_outback.gpx"):
        for model in ("strava", "minetti"):
            prof = ep.ElevationProfile.from_gpx(str(DATA / gpx), smoothing_length=30.0, model=model)
            for attr in ("distance", "elevation", "grade", "latitude", "longitude", "time_seconds"):
                arrays[f"profile/{gpx}/{attr}"] = getattr(prof, attr)
            arrays[f"profile/{gpx}/{model}/gap_factor"] = prof.gap_factor
            for fatigue in (0.0, 0.05):
                elapsed = prof.constant_gap_split_time(360.0, fatigue_rate_per_hour=fatigue)
                arrays[f"profile/{gpx}/{model}/{fatigue}/elapsed_min_360"] = elapsed
        prof = ep.ElevationProfile.from_gpx(str(DATA / gpx), smoothing_length=75.0, reverse=True)
        for attr in ("distance", "elevation", "grade", "latitude", "longitude", "time_seconds"):
            arrays[f"profile/{gpx}/reverse75/{attr}"] = getattr(prof, attr)

    (DATA / "pacing_goldens.json").write_text(json.dumps(configs, indent=1, allow_nan=True) + "\n")
    np.savez_compressed(DATA / "pacing_points.npz", **arrays)
    print(f"wrote {len(configs)} configurations")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else Path.home() / "code" / "myg_training_2025")
