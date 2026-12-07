"""Route finder: vertmaxxer's options as a validated model, its schema for the panel, and the search and spurify
jobs. Options arrive in the profile's units (mi/ft or km/m) and leave for the job in vertmaxxer's (mi, ft, minutes
per mile, hours; m for the short technical lengths).

The search's model is a run fit, the current one unless the options pin one, as in the Pacing Plan: its own grade
curves are the default road and trail curves, and its TAP (``routes_plan.tap_source``) gives a time-at-TAP budget.
vertmaxxer itself knows only GAP: at TAP speed u a trail stretch takes f L / w(u), so the search runs a time at a GAP
pace of the TAP, its trail table's factors times s = u / w(u)."""

import importlib.util
import re
from typing import Literal

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from mikes_app.server import fmt
from mikes_app.store import routes as route_store
from mikes_app.store.fs import NotFound, check_id, jobs_dir
from mikes_app.store.profiles import SETTINGS, get_profile, get_settings

router = APIRouter()

# Shapes, as vertmaxxer's README describes them. Only traverse and any take an end.
TOPOLOGIES = {
    "loop": "One loop, nothing repeated",
    "out-and-back": "Out and back along the same trail",
    "lollipop": "Out on a stem, around a loop, back down the stem",
    "figure-8": "Two loops through one crossing point, nothing repeated",
    "dumbbell": "A loop, a repeated connector, a second loop, then back",
    "traverse": "Point to point; needs an end point or the best trailhead",
    "double-lollipop": "A stem to two separate loops",
    "loop-spurs": "One loop plus out-and-back side trips (the loop at least three-quarters of the route)",
    "spurred": "Any closed route with out-and-back side trips",
    "any": "Whatever climbs most, as long as no trail is run more than twice",
    "repeat": "Out to one stretch, laps up and down it (two or more), and back",
}
TAKES_END = ("traverse", "any")
# vertmaxxer's search time limits by shape (s); test_finder_api checks them against vertmaxxer.
TIME_LIMITS = {"figure-8": 600.0, "dumbbell": 600.0, "double-lollipop": 600.0}
DEFAULT_TIME_LIMIT = 120.0

# The defaults of find_route that an empty field falls back to (test_finder_api checks them against its signature).
VM_DEFAULTS = {
    "min_end_dist_mi": 1.0,
    "max_road_fraction": 0.1,
    "trailhead_roads_m": 400.0,
    "min_loop_mi": 1.0,
    "smooth_m": 50.0,
    "turn_penalty_ft": 30.0,
    "repeat_min_mi": 0.1,
    "workers": 8,
}
SICKO = {"topology": "any", "turn_penalty_ft": 0.0, "smooth_m": 0.0, "seg_max_m": 50.0}

MI = fmt.M_PER_MI
FT = fmt.M_PER_FT
Point = tuple[float, float]


def _point(v):
    """ "lat, lon" text (as copied from a map) or a [lat, lon] pair."""
    if isinstance(v, str):
        parts = [x for x in re.split(r"[,\s]+", v.strip()) if x]
        if len(parts) != 2:
            raise ValueError(f"{v!r} isn't a latitude, longitude pair such as 42.03545, -74.35961")
        try:
            v = (float(parts[0]), float(parts[1]))
        except ValueError:
            raise ValueError(f"{v!r} isn't a latitude, longitude pair such as 42.03545, -74.35961") from None
    lat, lon = v
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError(f"{lat}, {lon} isn't a latitude, longitude")
    return (float(lat), float(lon))


def _clock(text: str, what: str, max_plain: float | None = None) -> float:
    """A:BB or A:BB:CC (or a plain number) as A + BB/60 + CC/3600."""
    s = text.strip()
    try:
        parts = [float(x) for x in s.split(":")]
    except ValueError:
        raise ValueError(f"{text!r} isn't a {what}") from None
    if not 1 <= len(parts) <= 3 or any(p < 0 for p in parts) or any(p >= 60 for p in parts[1:]):
        raise ValueError(f"{text!r} isn't a {what}")
    v = sum(p / 60**i for i, p in enumerate(parts))
    if not v > 0:
        raise ValueError(f"the {what} must be more than zero")
    if max_plain is not None and len(parts) == 1 and v > max_plain:
        raise ValueError(f"{text} hours? Give the time as H:MM, e.g. 1:30")
    return v


def _way_ids(text: str) -> list[int]:
    try:
        return [int(x) for x in re.split(r"[,\s]+", text.strip()) if x]
    except ValueError:
        raise ValueError(f"{text!r} isn't a list of OSM way ids (numbers separated by commas)") from None


class Units:
    """The profile's units for each kind of length: dist (mi | km), climb and short (ft | m)."""

    def __init__(self, units: str):
        self.units = units
        self.metric = units == "metric"
        self.dist_m = 1000.0 if self.metric else MI
        self.dist = "km" if self.metric else "mi"
        self.elev = "m" if self.metric else "ft"

    def to_mi(self, x):
        return x * self.dist_m / MI

    def to_ft(self, x):
        return x / FT if self.metric else x

    def to_m(self, x):
        return x if self.metric else x * FT

    def label(self, kind: str) -> str:
        return {"dist": self.dist, "climb": self.elev, "short": self.elev}[kind]

    def show(self, kind: str, meters: float) -> str:
        return fmt.distance(meters, self.units) if kind == "dist" else fmt.elevation(meters, self.units)


class SearchOptions(BaseModel):
    """find_route's options in the profile's units. Empty (null) fields take vertmaxxer's defaults."""

    model_config = ConfigDict(extra="forbid")

    start: list[Point] = Field(min_length=1, title="Start", description="One or more starts; the best is used")
    distance: float | None = Field(None, gt=0, title="Distance", description="Longest route")
    time: str | None = Field(None, title="Time", description="Time budget, H:MM; with a pace or a GAP pace")
    pace: str | None = Field(None, title="Pace", description="Plain pace, M:SS; sets the distance from the time")
    gap: str | None = Field(None, title="GAP pace", description="Grade-adjusted pace, M:SS; climbs cost more")
    tap: str | None = Field(
        None, title="TAP", description="Terrain-adjusted pace, M:SS: GAP on roads, trail slower by the model's δ"
    )
    fit: str | None = Field(None, title="Model", description="The run fit for the model's curves and TAP")
    gain_target: float | None = Field(
        None, gt=0, title="Climb target", description="Least flat-equivalent distance climbing at least this"
    )
    topology: Literal[tuple(TOPOLOGIES)] | None = Field(
        None, title="Shape", description="Empty: lollipop (any with a climb target or sicko)"
    )
    end: list[Point] | None = Field(None, title="End", description="Finish here (traverse or any)")
    end_trailheads: bool = Field(False, title="End at best trailhead", description="Finish at the best trailhead")
    min_end_dist: float | None = Field(
        None, ge=0, title="Min end distance", description="With best trailhead: ignore trailheads closer than this"
    )
    any_end: bool = Field(
        False,
        title="Any trailhead",
        description="With best trailhead, also allow the Mount Washington Auto Road, its summit and Breakneck Road",
    )
    roads: bool = Field(False, title="Trails + roads", description="Allow roads as well as trails, any amount")
    roads_only: bool = Field(False, title="Roads only", description="Streets only, paved or dirt")
    max_road_fraction: float | None = Field(
        None, ge=0, le=1, title="Max road fraction", description="Share of the distance on roads, trail routes only"
    )
    paved_only: bool = Field(False, title="Paved only", description="Leave out roads tagged unpaved")
    road_time_frac: float | None = Field(
        None, gt=0, le=1, title="Road time fraction", description="Allow roads, up to this share of the GAP time"
    )
    trailhead_roads: float | None = Field(
        None, ge=0, title="Trailhead roads", description="Roads this close to the start are walkable (lots, access)"
    )
    ways_include: str = Field("", title="Include ways", description="OSM way ids to allow whatever their type")
    ways_exclude: str = Field("", title="Exclude ways", description="OSM way ids never to use")
    minimize: bool = Field(
        False,
        title="Minimize",
        description="Find the flattest route, at least 98 % of the distance (flat-equivalent at a GAP pace)",
    )
    min_loop: float | None = Field(None, ge=0, title="Min loop", description="Shortest loop")
    min_loop_frac: float | None = Field(
        None, ge=0, le=0.99, title="Min loop fraction", description="Shortest loop as a share of the route"
    )
    max_sac: int | None = Field(
        None, ge=1, le=6, title="Max SAC grade", description="Skip trails harder than this (1–6 for T1–T6)"
    )
    marked_only: bool = Field(False, title="Marked only", description="Skip herd paths and unmarked ways")
    primary_roads: bool = Field(
        False, title="Primary roads", description="Allow running along primary roads, not only across them"
    )
    both_sides: bool = Field(
        False, title="Both sides", description="Streets may be run twice, once on each side, never turning back"
    )
    both_sides_streets: str = Field(
        "", title="Both sides: streets", description="Only these streets or route numbers, comma-separated"
    )
    repeat_min: float | None = Field(None, gt=0, title="Repeat min", description="Repeat: the shortest stretch to lap")
    turn_penalty: float | None = Field(
        None, ge=0, title="Turn penalty", description="The turnaround cost: the climb a turnaround must be worth"
    )
    dem: Literal["auto", "3dep", "terrarium"] = Field(
        "auto", title="Elevation", description="auto: USGS 3DEP in the US, AWS terrain tiles elsewhere"
    )
    smooth: float | None = Field(None, ge=0, le=5000, title="Smoothing (m)", description="Elevation smoothing length")
    seg_max: float | None = Field(
        None, gt=0, title="Turnaround spacing", description="Distance between points where a route may turn back"
    )
    time_limit_s: float | None = Field(None, gt=0, title="Time limit (s)", description="Seconds to search")
    workers: int | None = Field(None, ge=1, le=64, title="Solver threads", description="Threads for the solver")
    road_curve: str | None = Field(None, title="Road grade adjustment", description="Grade adjustment for roads")
    trail_curve: str | None = Field(None, title="Trail grade adjustment", description="Grade adjustment for trails")
    sicko: bool = Field(
        False,
        title="Sicko",
        description="Any shape, free turnarounds every 50 m, unsmoothed elevation",
    )

    @field_validator("start", "end", mode="before")
    @classmethod
    def _points(cls, v):
        if v is None:
            return v
        if isinstance(v, str):
            v = [x for x in v.split(";") if x.strip()]
        if not isinstance(v, list):
            raise ValueError("give a list of latitude, longitude points")
        return [_point(p) for p in v]

    @field_validator("time")
    @classmethod
    def _time(cls, v):
        if v is not None:
            _clock(v, "time (H:MM)", max_plain=24)
        return v

    @field_validator("pace", "gap", "tap")
    @classmethod
    def _pace(cls, v):
        if v is not None:
            _clock(v, "pace (M:SS)")
        return v

    @field_validator("ways_include", "ways_exclude")
    @classmethod
    def _ways(cls, v):
        _way_ids(v)
        return v

    @property
    def shape(self) -> str:
        return self.topology or ("any" if self.sicko or self.gain_target is not None else "lollipop")

    @model_validator(mode="after")
    def _combinations(self):
        if (self.distance is not None) + (self.time is not None) + (self.gain_target is not None) != 1:
            raise ValueError("give one budget: a distance, a time with a pace or a GAP pace, or a climb target")
        if self.time is not None and sum(x is not None for x in (self.pace, self.gap, self.tap)) != 1:
            raise ValueError("with a time, give one of a pace, a GAP pace or a TAP")
        if self.time is None and (self.pace is not None or self.gap is not None):
            raise ValueError("a pace or a GAP pace goes with a time budget")
        if self.time is None and self.tap is not None:
            raise ValueError("a TAP goes with a time budget")
        if self.minimize and self.gain_target is not None:
            raise ValueError("a climb target already finds the least distance; it can't be combined with minimize")
        shape = self.shape
        if shape == "repeat" and (self.minimize or self.gain_target is not None):
            raise ValueError("repeat routes take a distance or a time, not minimize or a climb target")
        if self.end and self.end_trailheads:
            raise ValueError("give an end point or the best trailhead, not both")
        if (self.end or self.end_trailheads) and shape not in TAKES_END:
            raise ValueError(f"a {shape} returns to the start; only traverse and any take an end")
        if shape == "traverse" and not (self.end or self.end_trailheads):
            raise ValueError("a traverse needs an end point or the best trailhead")
        if self.roads and self.roads_only:
            raise ValueError("choose trails + roads or roads only, not both")
        if self.max_road_fraction is not None and (self.roads or self.roads_only):
            raise ValueError(
                "the max road fraction limits roads on trail routes; trails + roads and roads only allow any amount"
            )
        if self.roads_only and self.end_trailheads:
            raise ValueError("the best trailhead is a trail end; with roads only, give an end point")
        return self

    def to_kwargs(self, units: str) -> dict:
        """find_route keyword arguments (all but gap_model, on_route and stop), in vertmaxxer's units."""
        u = Units(units)
        kw: dict = {"start": [list(p) for p in self.start], "topology": self.shape}
        if self.distance is not None:
            kw["distance_mi"] = u.to_mi(self.distance)
        if self.time is not None:
            kw["time_h"] = _clock(self.time, "time", max_plain=24)
        per_mi = MI / u.dist_m  # a pace per distance unit, per mile
        if self.pace is not None:
            kw["pace"] = _clock(self.pace, "pace") * per_mi
        if self.gap is not None:
            kw["gap"] = _clock(self.gap, "pace") * per_mi
        if self.tap is not None:  # trail slowed in its table instead (search_params)
            kw["gap"] = _clock(self.tap, "pace") * per_mi
        if self.gain_target is not None:
            kw["gain_target_ft"] = u.to_ft(self.gain_target)
        if self.end:
            kw["end"] = [list(p) for p in self.end]
        if self.min_end_dist is not None:
            kw["min_end_dist_mi"] = u.to_mi(self.min_end_dist)
        if self.min_loop is not None:
            kw["min_loop_mi"] = u.to_mi(self.min_loop)
        if self.repeat_min is not None:
            kw["repeat_min_mi"] = u.to_mi(self.repeat_min)
        if self.turn_penalty is not None:
            kw["turn_penalty_ft"] = u.to_ft(self.turn_penalty)
        for f, p in (("trailhead_roads", "trailhead_roads_m"), ("seg_max", "seg_max_m")):
            if getattr(self, f) is not None:
                kw[p] = u.to_m(getattr(self, f))
        if self.smooth is not None:
            kw["smooth_m"] = self.smooth  # always metres, as in the profile's settings
        if self.sicko:
            for p in ("turn_penalty_ft", "smooth_m", "seg_max_m"):
                kw.setdefault(p, SICKO[p])
        for f in ("end_trailheads", "any_end", "roads", "roads_only", "paved_only", "minimize", "marked_only",
                  "primary_roads"):  # fmt: skip
            if getattr(self, f):
                kw[f] = True
        for f in ("max_road_fraction", "road_time_frac", "min_loop_frac", "max_sac", "time_limit_s", "workers"):
            if getattr(self, f) is not None:
                kw[f] = getattr(self, f)
        if self.dem != "auto":
            kw["dem"] = self.dem
        if self.ways_include.strip() or self.ways_exclude.strip():
            kw["ways"] = {"include": _way_ids(self.ways_include), "exclude": _way_ids(self.ways_exclude)}
        streets = [s.strip() for s in self.both_sides_streets.split(",") if s.strip()]
        if streets:
            kw["both_sides"] = streets
        elif self.both_sides:
            kw["both_sides"] = True
        return kw

    @property
    def hold(self) -> str:
        """What a plan of the route the search finds holds even: what the time budget was at."""
        return "pace" if self.pace is not None else "tap" if self.tap is not None else "gap"

    def settings(self, units: str, curves: dict, model: str | None = None, tap: dict | None = None) -> list[dict]:
        """The search settings as Info rows, in the profile's units. ``model``: the run fit's name; ``tap``: the
        TAP budget's ``delta`` (m/s) and ``s``."""
        u = Units(units)
        rows = []
        add = lambda label, value: rows.append({"label": label, "value": value})
        add("Start", "; ".join(f"{la:.5f}, {lo:.5f}" for la, lo in self.start))
        if self.distance is not None:
            add("Budget", fmt.distance(self.distance * u.dist_m, units))
        elif self.time is not None:
            how = f"at {self.pace} /{u.dist}" if self.pace else f"at {self.tap} /{u.dist} TAP" if self.tap else (
                f"at {self.gap} /{u.dist} GAP")  # fmt: skip
            add("Budget", f"{self.time} {how}")
        else:
            add("Budget", f"climb {fmt.elevation(u.to_m(self.gain_target), units)}")
        add("Shape asked for", self.shape)
        if self.end:
            add("End", "; ".join(f"{la:.5f}, {lo:.5f}" for la, lo in self.end))
        if self.end_trailheads:
            add("End", "best trailhead")
        surface = "roads only" if self.roads_only else "trails + roads" if self.roads else "trails"
        if not (self.roads or self.roads_only):
            frac = VM_DEFAULTS["max_road_fraction"] if self.max_road_fraction is None else self.max_road_fraction
            surface += f", at most {frac:.0%} roads"
        add("Surface", surface)
        if self.minimize:
            add("Minimize", "yes (flattest route)")
        if self.sicko:
            add("Sicko", "yes")
        limit = self.time_limit_s or TIME_LIMITS.get(self.shape, DEFAULT_TIME_LIMIT)
        add("Time limit", f"{limit:g} s")
        road, trail = curves["road"], curves["trail"]
        if isinstance(road["id"], dict) and isinstance(trail["id"], dict):
            own = "the model's road and trail curves" if road["id"] != trail["id"] else "the model's"
            add("Grade adjustments", own)
        else:
            add("Grade adjustments", f"road {road['name']}, trail {trail['name']}")
        if model:
            add("Model", model)
        if tap:
            add("Trail at TAP", f"δ {tap['delta']:.2f} m/s: trail takes {tap['s']:.3f} × its GAP time")
        common = {"start", "distance", "time", "pace", "gap", "tap", "fit", "gain_target", "topology", "end",
                  "end_trailheads", "roads", "roads_only", "max_road_fraction", "minimize", "sicko", "time_limit_s",
                  "road_curve", "trail_curve"}  # fmt: skip
        for name, f in type(self).model_fields.items():
            v = getattr(self, name)
            if name in common or v is None or v is False or v == "" or v == f.default:
                continue
            kind = UNIT_KIND.get(name)
            value = "yes" if v is True else u.show(kind, _to_meters(u, kind, v)) if kind else str(v)
            if name == "smooth":
                value = f"{v:g} m"
            add(f.title, value)
        return rows


def _to_meters(u: Units, kind: str, x: float) -> float:
    return x * u.dist_m if kind == "dist" else x if u.metric else x * FT


# Fields with a length, by kind; their titles get the unit.
UNIT_KIND = {
    "distance": "dist",
    "min_end_dist": "dist",
    "min_loop": "dist",
    "repeat_min": "dist",
    "gain_target": "climb",
    "turn_penalty": "climb",
    "trailhead_roads": "short",
    "seg_max": "short",
}

# find_route parameter(s) each option sets.
PARAMS = {
    "start": ("start",),
    "distance": ("distance_mi",),
    "time": ("time_h",),
    "pace": ("pace",),
    "gap": ("gap",),
    "tap": ("gap",),
    "fit": ("gap_model",),
    "gain_target": ("gain_target_ft",),
    "topology": ("topology",),
    "end": ("end",),
    "end_trailheads": ("end_trailheads",),
    "min_end_dist": ("min_end_dist_mi",),
    "any_end": ("any_end",),
    "roads": ("roads",),
    "roads_only": ("roads_only",),
    "max_road_fraction": ("max_road_fraction",),
    "paved_only": ("paved_only",),
    "road_time_frac": ("road_time_frac",),
    "trailhead_roads": ("trailhead_roads_m",),
    "ways_include": ("ways",),
    "ways_exclude": ("ways",),
    "minimize": ("minimize",),
    "min_loop": ("min_loop_mi",),
    "min_loop_frac": ("min_loop_frac",),
    "max_sac": ("max_sac",),
    "marked_only": ("marked_only",),
    "primary_roads": ("primary_roads",),
    "both_sides": ("both_sides",),
    "both_sides_streets": ("both_sides",),
    "repeat_min": ("repeat_min_mi",),
    "turn_penalty": ("turn_penalty_ft",),
    "dem": ("dem",),
    "smooth": ("smooth_m",),
    "seg_max": ("seg_max_m",),
    "time_limit_s": ("time_limit_s",),
    "workers": ("workers",),
    "road_curve": ("gap_model",),
    "trail_curve": ("gap_model",),
    "sicko": ("topology", "turn_penalty_ft", "smooth_m", "seg_max_m"),
}
# find_route parameters no option sets: the job passes these, or they keep vertmaxxer's default. closures takes
# files of OSM node pairs, which the bundled closures cover; verbose is the solver's log.
NOT_OPTIONS = {"on_route", "stop", "quiet", "verbose", "closures", "_target_gain_m"}

# On the panel itself; everything else goes in the Advanced dialog.
COMMON = ["start", "distance", "time", "pace", "gap", "tap", "gain_target", "topology", "end", "end_trailheads",
          "roads", "roads_only", "max_road_fraction", "minimize", "time_limit_s", "fit", "road_curve", "trail_curve",
          "sicko", "repeat_min"]  # fmt: skip
ADVANCED = [f for f in SearchOptions.model_fields if f not in COMMON]


def _default_text(name: str, u: Units) -> str | None:
    """What an empty field means, in the profile's units."""
    d = VM_DEFAULTS
    return {
        "min_end_dist": u.show("dist", d["min_end_dist_mi"] * MI),
        "max_road_fraction": f"{d['max_road_fraction']:g}",
        "trailhead_roads": u.show("short", d["trailhead_roads_m"]),
        "min_loop": u.show("dist", d["min_loop_mi"] * MI),
        "min_loop_frac": "0.25; 0.75 for loop-spurs",
        "smooth": "the profile's search smoothing (Settings…); 0 with sicko",
        "turn_penalty": f"{u.show('climb', d['turn_penalty_ft'] * FT)}; 0 with sicko",
        "repeat_min": u.show("dist", d["repeat_min_mi"] * MI),
        "seg_max": f"{u.show('short', 500)}; {u.show('short', 100)} for a climb target; "
        f"{u.show('short', 50)} for repeat or sicko",
        "time_limit_s": f"{DEFAULT_TIME_LIMIT:g}; {max(TIME_LIMITS.values()):g} for {', '.join(TIME_LIMITS)}",
        "workers": str(d["workers"]),
        "road_curve": "the model's own (a joint fit's road curve); without a run fit, the profile's current road one",
        "trail_curve": "the model's own (a joint fit's trail curve); without a run fit, the profile's current trail "
        "one",
        "fit": "the current run fit",
    }.get(name)


def schema(units: str) -> dict:
    u = Units(units)
    s = SearchOptions.model_json_schema()
    for name, prop in s["properties"].items():
        kind = UNIT_KIND.get(name)
        if kind:
            prop["title"] = f"{prop['title']} ({u.label(kind)})"
        if name in ("pace", "gap", "tap"):
            prop["title"] = f"{prop['title']} (/{u.dist})"
        text = _default_text(name, u)
        if text:
            prop["description"] = f"{prop['description']}. Empty: {text}."
    return s


class SpurifyOptions(BaseModel):
    """spurify's options in the profile's units: give ``extra`` or ``budget``."""

    model_config = ConfigDict(extra="forbid")

    extra: float | None = Field(None, ge=0, title="Extra distance", description="Distance that may be added")
    budget: float | None = Field(None, ge=0, title="Total distance", description="Total distance with side trips")
    time_limit_s: float = Field(60.0, gt=0, title="Time limit (s)", description="Seconds to search")
    match: float | None = Field(None, gt=0, title="Match distance", description="How close the track follows a trail")
    summit: float | None = Field(None, gt=0, title="Summit distance", description="How close a trail passes a peak")
    dem: Literal["auto", "3dep", "terrarium"] = Field("auto", title="Elevation")

    @model_validator(mode="after")
    def _one_budget(self):
        if (self.extra is None) == (self.budget is None):
            raise ValueError("give either an extra distance or a total distance")
        return self

    def to_kwargs(self, units: str) -> dict:
        u = Units(units)
        kw = {"time_limit_s": self.time_limit_s}
        if self.extra is not None:
            kw["extra_mi"] = u.to_mi(self.extra)
        if self.budget is not None:
            kw["budget_mi"] = u.to_mi(self.budget)
        if self.match is not None:
            kw["match_m"] = u.to_m(self.match)
        if self.summit is not None:
            kw["summit_m"] = u.to_m(self.summit)
        if self.dem != "auto":
            kw["dem"] = self.dem
        return kw


SPURIFY_PARAMS = {
    "extra": ("extra_mi",),
    "budget": ("budget_mi",),
    "time_limit_s": ("time_limit_s",),
    "match": ("match_m",),
    "summit": ("summit_m",),
    "dem": ("dem",),
}
SPURIFY_NOT_OPTIONS = {"track", "workers", "stop", "quiet"}


def readable(err: ValidationError, model: type[BaseModel]) -> str:
    """One line per problem, named by the field's title."""
    out = []
    for e in err.errors():
        msg = e["msg"].removeprefix("Value error, ")
        loc = list(e["loc"])
        if e["type"] == "extra_forbidden":
            out.append(f"unknown option {loc[0]!r}")
            continue
        if loc:
            f = model.model_fields.get(loc[0])
            name = f.title if f is not None and f.title else str(loc[0])
            if len(loc) > 1 and isinstance(loc[1], int):
                name += f" {loc[1] + 1}"
            msg = f"{name}: {msg}"
        out.append(msg[:1].upper() + msg[1:])
    return "\n".join(out)


def _validate(model: type[BaseModel], body: dict):
    try:
        return model.model_validate(body)
    except ValidationError as e:
        raise HTTPException(422, readable(e, model)) from None


def _model(root, pid: str, fid: str | None) -> tuple[str | None, str | None]:
    """(id, name) of the run fit ``fid``, by default the current one; (None, None) without a run fit."""
    from mikes_app.store import fits

    fid = fid or fits.get_current(root, pid, "run")
    if fid is None:
        return None, None
    meta = fits.read_meta(root, pid, fid)  # NotFound for a pinned fit since deleted
    if meta.get("sport") != "run":
        raise ValueError(f"fit {fid} is a {meta.get('sport')} fit, not a run fit")
    return fid, meta.get("name") or fid


def _curves(root, pid: str, opts: SearchOptions, fid: str | None = None) -> dict:
    """{"road": {id, name}, "trail": {id, name}}: the chosen curves, else run fit ``fid``'s own, else the profile's
    current ones. A fit's own curve has the id {"fit": fid, "curve": "road" | "trail"}; a fit with one curve gives
    it for both."""
    from mikes_app.server.routes_plan import model_curves
    from mikes_app.store import curves as curve_store

    known = {c["id"]: c for c in curve_store.list_curves(root, pid)}
    current = curve_store.get_current(root, pid)
    own = model_curves(root, pid, fid) if fid else {}
    out = {}
    for surface, cid in (("road", opts.road_curve), ("trail", opts.trail_curve)):
        if cid is None and own:
            k = surface if surface in own else "road"
            out[surface] = {"id": {"fit": fid, "curve": k}, "name": own[k].name}
            continue
        cid = cid or current[surface]
        if cid not in known:
            raise ValueError(f"no grade adjustment {cid!r}")
        out[surface] = {"id": cid, "name": known[cid]["name"]}
    return out


def _tap_budget(root, pid: str, fid: str | None, pace_min_per_mi: float) -> dict:
    """The trail scaling of a time-at-TAP budget: {"pace" (min/mi), "s" = u / w(u), "delta" = u - w(u) (m/s)} at
    the TAP of run fit ``fid``; ValueError saying why it has none."""
    from mikes_app.server.routes_plan import tap_source

    tap, why = tap_source(root, pid, fid) if fid else (None, "there is no run fit yet")
    if tap is None:
        raise ValueError(f"{TAP_NEEDS}: {why}.")
    u = MI / (pace_min_per_mi * 60.0)
    w = tap.trail_speed(u)
    if w <= 0:
        raise ValueError("This TAP is too slow to match on trail: there the trail offset alone is more heart rate "
                         "than flat road at this pace.")  # fmt: skip
    return {"pace": pace_min_per_mi, "s": u / w, "delta": u - w}


TAP_NEEDS = "Time at TAP needs a run fit with road and trail grade curves"


def _submit(request: Request, pid: str, kind: str, params: dict) -> dict:
    runner = request.app.state.runner
    return runner.get(pid, runner.submit(pid, kind, params))


NO_FINDER = (
    "The route finder needs vertmaxxer: install the app again with the finder extra, as in "
    'uv tool install "mikes-app[finder,garmin] @ git+https://github.com/mikegrudic/mikes-app", then restart it.'
)


def require_finder():
    if importlib.util.find_spec("vertmaxxer") is None:
        raise HTTPException(503, NO_FINDER)


@router.get("/api/finder/schema")
def finder_schema(units: Literal["imperial", "metric"] = "imperial"):
    require_finder()
    u = Units(units)
    return {
        "schema": schema(units),
        "common": COMMON,
        "advanced": ADVANCED,
        "defaults": {k: f.default for k, f in SearchOptions.model_fields.items() if k != "start"},
        "topologies": [
            {
                "id": k,
                "description": v,
                "takes_end": k in TAKES_END,
                "time_limit_s": TIME_LIMITS.get(k, DEFAULT_TIME_LIMIT),
            }
            for k, v in TOPOLOGIES.items()
        ],
        "units": {"dist": u.dist, "climb": u.elev, "short": u.elev, "pace": f"/{u.dist}"},
        "chart": {"x_format": fmt.hint("num", "s", 1), "y_format": fmt.hint("num", u.elev, 0)},
        "max_road_fraction": VM_DEFAULTS["max_road_fraction"],
        "repeat_min": round(VM_DEFAULTS["repeat_min_mi"] * MI / (MI if units == "imperial" else 1000.0), 2),
        "search_smooth_default": SETTINGS["search_smooth_m"],
        "spurify": SpurifyOptions.model_json_schema(),
    }


def plan_target(opts: SearchOptions) -> dict | None:
    """The pacing planner's target for a route the search finds: the GAP, pace or TAP the time budget used, as
    M:SS in the profile's units."""
    for field in ("gap", "pace", "tap"):
        text = getattr(opts, field)
        if opts.time is not None and text is not None:
            if not re.fullmatch(r"\s*\d+:[0-5]\d\s*", text):
                s = round(_clock(text, "pace") * 60)
                text = f"{s // 60}:{s % 60:02d}"
            return {"field": field, "text": text.strip()}
    return None


def search_params(root, pid: str, opts: SearchOptions) -> dict:
    """The route_search job's params. Without a smoothing of its own (or sicko's), a search uses the profile's.
    ``fit`` is the model's id, ``hold`` what the route's first plan holds even, and ``tap`` a TAP budget's trail
    scaling (``_tap_budget``)."""
    units = get_profile(root, pid)["units"]
    if opts.smooth is None and not opts.sicko:
        opts = opts.model_copy(update={"smooth": get_settings(root, pid)["search_smooth_m"]})
    fid, name = _model(root, pid, opts.fit)
    curves = _curves(root, pid, opts, fid)
    kwargs = opts.to_kwargs(units)
    tap = _tap_budget(root, pid, fid, kwargs["gap"]) if opts.tap is not None else None
    return {
        "kwargs": kwargs,
        "curves": {k: c["id"] for k, c in curves.items()},
        "units": units,
        "settings": opts.settings(units, curves, name, tap),
        "plan_target": plan_target(opts),
        "fit": fid,
        "hold": opts.hold,
        "tap": tap,
    }


@router.get("/api/p/{pid}/finder/model")
def finder_model(pid: str, request: Request, fit: str | None = None):
    """The search's model, run fit ``fit`` or the current one: its name, its own curves' names, and whether it
    gives a time-at-TAP budget (``why`` not)."""
    from mikes_app.server.routes_plan import model_curves, tap_source

    root = request.app.state.root
    get_profile(root, pid)
    fid, name = _model(root, pid, fit)
    tap, why = tap_source(root, pid, fid) if fid else (None, "there is no run fit yet")
    curves = model_curves(root, pid, fid) if fid else {}
    return {"fit": fid, "name": name, "tap": tap is not None, "why": None if tap else f"{TAP_NEEDS}: {why}.",
            "curves": {k: c.name for k, c in curves.items()}}  # fmt: skip


@router.post("/api/p/{pid}/finder/search", status_code=202)
def search(pid: str, request: Request, body: dict = Body(...)):
    require_finder()
    opts = _validate(SearchOptions, body)
    return _submit(request, pid, "route_search", search_params(request.app.state.root, pid, opts))


@router.post("/api/p/{pid}/routes/{rid}/spurify", status_code=202)
def spurify(pid: str, rid: str, request: Request, body: dict = Body(...)):
    require_finder()
    root = request.app.state.root
    units = get_profile(root, pid)["units"]
    opts = _validate(SpurifyOptions, body)
    route_store.get_route(root, pid, rid)  # NotFound now rather than in the job
    return _submit(request, pid, "spurify", {"route_id": rid, "kwargs": opts.to_kwargs(units), "units": units})


@router.get("/api/p/{pid}/finder/jobs/{jid}/network/{n}")
def network(pid: str, jid: str, n: int, request: Request):
    """The searched network a route_search job wrote: {"edges": [{lat, lon, kind}], "bbox": {lat, lon}}."""
    p = jobs_dir(request.app.state.root, pid) / check_id(jid, "job id") / f"network-{n}.json"
    if not p.is_file():
        raise NotFound(f"job {jid!r} has no network {n}")
    return FileResponse(p, media_type="application/json")
