"""Even-effort pacing along a route: route profile, time allocation, splits and grade-model intervals.

Effort per meter is a grade factor f(grade) (``curves.GradeCurve``), so an even-effort plan spends time in
proportion to the cumulative effort ``E(d) = integral f dd``. A fatigue rate inflates the held pace exponentially
with elapsed time while keeping the total fixed.

What the plan holds even (``PlanSettings.hold``) sets the shape, how the time is shared out: by the grade factor
(GAP), by distance alone (pace), or by the grade factor with trail slowed to match flat road in heart rate (TAP).
The target only sets the level, the total time. A schedule (a workout's steps) can set it instead, holding each
step's pace over its own stretch.

The up/down bias is a pacing choice, not a change to the grade model: time is allocated by the factor plus
``bias * grade``, but every grade-adjusted figure (flat-equivalent distance, GAP, a GAP target's total) is measured
with the factor without it. Technical sections belong to the terrain and so are in both.

TAP (terrain-adjusted pace, ``Tap``) is a flat-road-equivalent pace: trail runs at the grade-adjusted speed whose
steady heart rate, the trail offset included, is that of flat road at the TAP.

Limits (``PlanSettings.limits``) bound each stretch's pace, GAP, TAP or vertical speed; the held level is solved
again so the plan still takes the target's time (see plan()).

Aid stations (waypoints named as one, ``is_aid_station``) add a stop at each passing. A time target is the elapsed
time, stops included; pace, GAP and TAP targets set the moving plan, and the stops come on top. Every average the
plan reports (pace, GAP, TAP) is over the moving time.

A route recorded with timestamps also gets the recording's own pace, GAP and TAP (``Overlay``, ``Recorded``): in
the plan's grade model, but apart from its target and hold.

numpy and the standard library only, so the planner can also run in the browser (Pyodide).
"""

import re
from dataclasses import dataclass, field
from types import SimpleNamespace

import numpy as np

EARTH_RADIUS_M = 6371000.0
# A mile of 1/M_TO_MI m, 1e-10 longer than 1609.344 m: the constant of the original web calculator, kept so
# plans reproduce its splits to rounding.
M_TO_MI = 0.0006213711922
UNIT_M = {"mi": 1.0 / M_TO_MI, "km": 1000.0}
TARGETS = ("time", "pace", "gap", "tap")
HOLDS = ("pace", "gap", "tap")
SPLIT_MODES = ("distance", "distance-waypoints", "waypoints")
STEP_KINDS = ("distance", "time")  # a schedule step covers a distance along the route or lasts a time
# A limit: (quantity, bound, value). Pace, GAP and TAP limits are paces (s/m); vertical speed ones are m/s, > 0.
LIMIT_BOUNDS = {
    "pace": ("fastest", "slowest"),
    "gap": ("fastest", "slowest"),
    "tap": ("fastest", "slowest"),
    "vspeed": ("max_climb", "min_climb", "max_descent"),
}
# What names a waypoint as an aid station: (regex, flags), any one matching. "AS" is case-sensitive so that "Pass" and
# "Glass" are not stations; letters may not touch a whole-word pattern, digits may ("AS3", "AID2").
AID_STATION_PATTERNS = (
    (r"aid station", re.IGNORECASE),
    (r"(?<![A-Za-z])AID(?![A-Za-z])", re.IGNORECASE),
    (r"(?<![A-Za-z])AS(?![A-Za-z])", 0),
)

# Men's world records, (distance_mi, pace_min_per_mi), for the default target time.
WR_ANCHORS = (
    (3.10686, 4.0517),  # 5K: Cheptegei 12:35
    (26.2188, 4.5990),  # Marathon: Kiptum 2:00:35
    (50.0, 5.7672),  # 50 mi: Lawrence 4:48:21
    (62.137, 5.8840),  # 100 km: Sorokin 6:05:35
    (100.0, 6.5100),  # 100 mi: Sorokin ~10:51
)

WAYPOINT_RADIUS_M = 100.0  # a track point this close to a waypoint is a visit
WAYPOINT_MERGE_M = 500.0  # visits to one waypoint closer than this along the route are one visit
OVERLAY_GRID_S = 5.0
OVERLAY_HALF_WINDOW_S = 30.0  # centred difference over +-30 s so 1 Hz GPS jitter does not swamp the pace
# Standing still, GNSS Doppler noise of about 0.05 m/s per axis (open sky) gives the watch's speed a Rayleigh
# spread, and the +-2 s distance difference its average: both stay under 0.2 m/s for 99.97 % of samples or more.
# Under trees (0.1 m/s) a few percent get through, as isolated points that draw no line. Real movement is well
# above: 1 mph is 0.45 m/s, 70 min/mi 0.38 m/s.
STOPPED_M_PER_S = 0.2  # a recorded speed under this is standing still: 134:07 /mi, 83:20 /km


# ---------------------------------------------------------------- profile


@dataclass(eq=False)
class RouteProfile:
    distance: np.ndarray  # m, cumulative, strictly increasing
    elevation: np.ndarray  # m, smoothed
    grade: np.ndarray  # %
    lat: np.ndarray
    lon: np.ndarray
    time_s: np.ndarray  # s since the first timed point; NaN when absent or reversed
    road: np.ndarray | None = None  # per segment (len - 1): on a road; only when the caller gave surfaces


def haversine(lat1, lon1, lat2, lon2):
    """Great-circle distance (m) between paired points in degrees."""
    lat1, lon1, lat2, lon2 = (np.radians(x) for x in (lat1, lon1, lat2, lon2))
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_M * np.arcsin(np.sqrt(a))


def _iir_smooth(values, step, length):
    """Single-pole low-pass whose e-folding length is ``length`` in the units of ``step``, for uneven spacing."""
    alpha = 1.0 - np.exp(-step / length)
    out = np.empty_like(values)
    out[0] = values[0]
    for i in range(1, len(values)):
        out[i] = alpha[i - 1] * values[i] + (1.0 - alpha[i - 1]) * out[i - 1]
    return out


def build_profile(track, smoothing_m=30.0, reverse=False, road=None):
    """Distance, smoothed elevation and grade along a track. Repeated points are dropped; ``reverse`` runs the
    route end to start (before smoothing, which is directional) and discards the times. ``road`` (per point) flags
    road points; a segment takes the flag of its first point in the recorded direction, as vertmaxxer does."""
    lat, lon, elevation, time_abs = (np.asarray(a, dtype=float) for a in (track.lat, track.lon, track.ele, track.time))
    seg_road = None if road is None else np.asarray(road, dtype=bool)[:-1]
    if reverse:
        lat = lat[::-1]
        lon = lon[::-1]
        elevation = elevation[::-1]
        time_abs = np.full_like(time_abs, np.nan)
        seg_road = None if seg_road is None else seg_road[::-1]
    if len(lat) < 2:
        raise ValueError("the track has fewer than 2 points with elevation")

    segment_lengths = haversine(lat[:-1], lon[:-1], lat[1:], lon[1:])
    keep = np.concatenate(([True], segment_lengths > 0))
    lat, lon, elevation, time_abs = lat[keep], lon[keep], elevation[keep], time_abs[keep]
    if seg_road is not None:
        seg_road = seg_road[segment_lengths > 0]  # a dropped repeat's zero-length segment carries no distance
    if len(lat) < 2:
        raise ValueError("the track has fewer than 2 distinct points")
    segment_lengths = haversine(lat[:-1], lon[:-1], lat[1:], lon[1:])
    distance = np.concatenate(([0.0], np.cumsum(segment_lengths)))

    if smoothing_m > 0:
        elevation = _iir_smooth(elevation, segment_lengths, smoothing_m)

    if np.any(np.isfinite(time_abs)):
        time_s = time_abs - np.nanmin(time_abs)
    else:
        time_s = time_abs

    grade = np.gradient(elevation, distance) * 100.0
    return RouteProfile(
        distance=distance, elevation=elevation, grade=grade, lat=lat, lon=lon, time_s=time_s, road=seg_road
    )


def total_gain(profile):
    return float(np.sum(np.maximum(0.0, np.diff(profile.elevation))))


# ---------------------------------------------------------------- settings and result


@dataclass(frozen=True)
class PlanSettings:
    """Every control of the planner.

    ``target`` sets the total time: ("time", s), ("pace", s/m), ("gap", s/m, average grade-adjusted pace) or
    ("tap", s/m, average TAP, which needs a ``Tap``: the time an even-TAP plan at it takes); None takes
    ``Plan.default_time_s``. ``hold`` is what the plan keeps even: "gap", "pace" or "tap" (which needs a ``Tap``).
    ``technical`` holds (start_m, end_m, fraction) ranges in the distance of the route as recorded, not reversed;
    they move with the terrain when ``reverse`` is set.
    ``split_pct`` (final held pace / initial - 1, in %) overrides ``fatigue_per_h`` when nonzero.
    ``schedule`` holds the plan to a workout, step by step: (kind, amount, held pace in s/m), kind "distance"
    (amount in m along the route) or "time" (s). With one, the target, fatigue, split and limits are not used (see
    plan()).
    ``limits`` hold (quantity, bound, value) triples, ``LIMIT_BOUNDS``: a fastest or slowest pace, GAP or TAP (s/m),
    or a vertical speed (m/s): the fastest climb, the slowest climb, the fastest descent.
    ``aid_stop_s`` is the stop at each passing of an aid station.
    """

    target: tuple[str, float] | None = None
    hold: str = "gap"
    fatigue_per_h: float = 0.0  # fractional inflation of the held pace per hour, 0.05 = 5 %/h
    split_pct: float = 0.0
    split_unit: str = "mi"  # "mi" | "km"
    split_mode: str = "distance"  # "distance" | "distance-waypoints" | "waypoints"
    bias: float = 0.0  # added to the factor per % grade when allocating time: > 0 eases off uphill; not for "pace"
    technical: tuple[tuple[float, float, float], ...] = ()
    smoothing_m: float = 30.0
    reverse: bool = False
    level: float = 0.68  # central probability of the grade-model intervals
    schedule: tuple[tuple[str, float, float], ...] = ()
    limits: tuple[tuple[str, str, float], ...] = ()
    aid_stop_s: float = 0.0

    def validate(self):
        if self.target is not None:
            kind, value = self.target
            if kind not in TARGETS or not (np.isfinite(value) and value > 0):
                raise ValueError(f"target must be (one of {TARGETS}, a positive number), got {self.target!r}")
        if self.hold not in HOLDS:
            raise ValueError(f"hold must be one of {HOLDS}, got {self.hold!r}")
        if self.split_unit not in UNIT_M:
            raise ValueError(f"split_unit must be 'mi' or 'km', got {self.split_unit!r}")
        if self.split_mode not in SPLIT_MODES:
            raise ValueError(f"split_mode must be one of {SPLIT_MODES}, got {self.split_mode!r}")
        for start, end, frac in self.technical:
            if end <= start:
                raise ValueError(f"technical section {start:g}-{end:g} m: end must be after start")
            if frac <= -1.0:
                raise ValueError("technical section penalty must be above -100 %")
        if not 0.0 < self.level < 1.0:
            raise ValueError("level must be between 0 and 1")
        if self.smoothing_m < 0:
            raise ValueError("smoothing_m must be >= 0")
        for step in self.schedule:
            kind, amount, held = step
            if kind not in STEP_KINDS or not all(np.isfinite(x) and x > 0 for x in (amount, held)):
                raise ValueError(f"a schedule step must be (one of {STEP_KINDS}, a positive amount, a positive pace), "
                                 f"got {step!r}")  # fmt: skip
        for limit in self.limits:
            q, bound, value = limit
            if bound not in LIMIT_BOUNDS.get(q, ()) or not (np.isfinite(value) and value > 0):
                raise ValueError(f"a limit must be (quantity, bound, a positive number) as in {LIMIT_BOUNDS}, "
                                 f"got {limit!r}")  # fmt: skip
        if not (np.isfinite(self.aid_stop_s) and self.aid_stop_s >= 0):
            raise ValueError("aid_stop_s must be >= 0")


@dataclass(eq=False)
class Searched:
    """A route as a search scored it: its own elevation per track point, used without further smoothing, and
    which points are on roads. Planned this way, effort is summed per segment, ``ds * f(100 dz / ds)`` with the
    road or trail curve by the segment's surface, which is how the search budgets a route."""

    elevation: np.ndarray
    road: np.ndarray


def _rise(u, k, slow, p_d):
    """Steady heart rate above baseline at flat-equivalent speed u (hrmodel's steady state; slow = d tau_w)."""
    return k * u + slow * max(0.0, u - p_d)


def _speed_at(y, k, slow, p_d):
    """The speed whose rise is y > 0: _rise's inverse."""
    k = max(k, 1e-9)
    return y / k if y <= k * p_d else p_d + (y - k * p_d) / (k + slow)


@dataclass(eq=False)
class Tap:
    """What TAP needs from a joint road + trail fit: the trail offset (bpm) and the steady state's k, slow = d tau_w
    and p_d, at the estimate and under ``draws`` (K, 4) in that order; ``fitted``, whether the offset is the fit's
    own delta_t (else matched by date from its baselines); and ``surface``, where the plan is trail: "road"
    (nowhere), "trail" (everywhere) or "segments" (the route's own road flags: a search's, or map labels)."""

    offset: float
    k: float
    slow: float
    p_d: float
    draws: np.ndarray | None = None
    surface: str = "road"
    fitted: bool = False

    @property
    def n_draws(self) -> int:
        return 0 if self.draws is None else len(self.draws)

    def _params(self, j=None):
        return (self.offset, self.k, self.slow, self.p_d) if j is None else tuple(self.draws[j])

    def trail_speed(self, u, j=None) -> float:
        """Trail GAP speed with the steady heart rate of flat road at speed u (draw j); 0 when the offset alone is
        more heart rate than u's."""
        off, k, slow, p_d = self._params(j)
        y = _rise(u, k, slow, p_d) - off
        return _speed_at(y, k, slow, p_d) if y > 0 else 0.0

    def delta(self, u, j=None) -> float:
        """delta: TAP speed u less the trail GAP speed it matches."""
        return u - self.trail_speed(u, j)

    def tap_speed(self, w, j=None) -> np.ndarray:
        """trail_speed's inverse (at the estimate, or draw j), per element of w: the TAP speed whose trail GAP speed
        is w > 0; 0 where none is that slow (a negative offset)."""
        off, k, slow, p_d = self._params(j)
        y = k * w + slow * np.maximum(0.0, w - p_d) + off  # _rise(w) + off: flat road's rise at the TAP
        k = max(k, 1e-9)
        return np.maximum(0.0, np.where(y <= k * p_d, y / k, p_d + (y - k * p_d) / (k + slow)))

    def trail_mask(self, profile) -> np.ndarray:
        """Per segment: on trail."""
        n = len(profile.distance) - 1
        if self.surface == "segments" and profile.road is not None:
            return ~np.asarray(profile.road, bool)
        return np.full(n, self.surface == "trail")


def _solve_tap(tap, road_m, trail_m, total_s, j=None) -> float:
    """The TAP speed whose plan covers road_m and trail_m flat-equivalent metres in total_s, trail at
    tap.trail_speed (of draw j): bisection, as the time falls while the speed rises."""
    if trail_m <= 0:
        return road_m / total_s

    def time(u):
        w = tap.trail_speed(u, j)
        return road_m / u + trail_m / w if w > 0 else np.inf

    lo, hi = 0.0, 2 * (road_m + trail_m) / total_s
    while time(hi) > total_s:
        hi *= 2
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if time(mid) > total_s else (lo, mid)
    return hi


@dataclass(eq=False)
class Split:
    """One row of the split table. ``kind``: "distance" (a whole unit, or the last partial one), "waypoint"
    (a split ending at a waypoint), "finish" (the end, in waypoint mode), or "passing" (a waypoint passed in
    distance+waypoints mode: elapsed time only)."""

    kind: str
    distance_m: float
    name: str | None
    elapsed_s: float
    gain_m: float | None = None
    duration_s: float | None = None
    pace_s_per_m: float | None = None
    elapsed_lo: float | None = None
    elapsed_hi: float | None = None
    duration_lo: float | None = None
    duration_hi: float | None = None
    flat_m: float | None = None  # the split's flat-equivalent length; its GAP is moving_s / flat_m
    tap_flat_m: float | None = None  # the same counted for TAP, with a Tap; its TAP is moving_s / tap_flat_m
    # Aid-station stops: a split runs from leaving its start to arriving at its end, so its duration is its moving
    # time and the stops between (stop_s). A row at a station arrives at elapsed_s and leaves at depart_s.
    moving_s: float | None = None
    stop_s: float = 0.0
    aid: bool = False
    depart_s: float | None = None


@dataclass(eq=False)
class Steps:
    """Per-unit averages over bins [edges_m[i], edges_m[i+1]]."""

    edges_m: np.ndarray
    factor: np.ndarray  # distance-weighted mean factor
    pace_s_per_m: np.ndarray
    vspeed_m_per_s: np.ndarray
    gap_pace_s_per_m: np.ndarray  # distance-weighted mean of the per-point GAP pace


def _per(time_s, length_m):
    """Time per metre; None without a length."""
    return time_s / length_m if length_m else None


@dataclass(eq=False)
class Recorded:
    """The recording's totals over the profile's segments. Moving segments are those covered at STOPPED_M_PER_S or
    faster. Flat-equivalent distance is by the plan's unbiased factor with technical sections. TAP-equivalent
    distance, with a Tap: each moving segment's TAP speed times its time, where the TAP speed is the segment's GAP
    speed on road and, on trail, the speed whose Tap.trail_speed is the segment's GAP speed; stopped segments add
    none."""

    elapsed_s: float
    moving_s: float
    distance_m: float
    moving_m: float
    flat_m: float
    moving_flat_m: float
    tap_m: float | None = None

    def averages(self, moving=False):
        """(pace, GAP, TAP), s/m, over the elapsed or the moving time; None where there is no such figure."""
        if moving:
            t, d, f = self.moving_s, self.moving_m, self.moving_flat_m
        else:
            t, d, f = self.elapsed_s, self.distance_m, self.flat_m
        return _per(t, d), _per(t, f), _per(t, self.tap_m)


@dataclass(eq=False)
class Overlay:
    """Actual pace from the GPX timestamps."""

    time_s: np.ndarray  # the timed points
    distance_m: np.ndarray
    elevation_m: np.ndarray
    grid_distance_m: np.ndarray  # a 5 s time grid, centred differences over +-30 s
    pace_s_per_m: np.ndarray
    vspeed_m_per_s: np.ndarray
    gap_pace_s_per_m: np.ndarray
    step_pace_s_per_m: np.ndarray  # per-unit averages on Plan.steps.edges_m
    step_vspeed_m_per_s: np.ndarray
    step_gap_pace_s_per_m: np.ndarray
    recorded: Recorded
    # with a Tap: the cumulative TAP-equivalent distance at the timed points (see Recorded), and per unit the time
    # over it
    tap_m: np.ndarray | None = None
    step_tap_pace_s_per_m: np.ndarray | None = None


@dataclass(eq=False)
class Followed:
    """How a plan followed its schedule. ``stretches``: (start_m, end_m, start_s, end_s) of each step it reached, the
    last running to the finish; ``carried_m``: how far the last step carried on past its own end to get there.
    ``left_steps``: the steps after the finish; ``left_m`` and ``left_s``: how much of the schedule lay past the
    finish, a time step's distance at its held pace and a distance step's time likewise."""

    stretches: list
    carried_m: float = 0.0
    left_steps: int = 0
    left_m: float = 0.0
    left_s: float = 0.0


@dataclass(eq=False)
class Stop:
    """A passing of an aid station: where, which, how long, and when the plan arrives and leaves."""

    distance_m: float
    name: str
    duration_s: float
    arrive_s: float = 0.0
    depart_s: float = 0.0


def is_aid_station(name) -> bool:
    """Whether a waypoint's name marks an aid station (``AID_STATION_PATTERNS``)."""
    return bool(name) and any(re.search(pat, name, flags) for pat, flags in AID_STATION_PATTERNS)


@dataclass(eq=False)
class Plan:
    profile: RouteProfile
    settings: PlanSettings
    target_kind: str  # which of time / pace / gap / tap was set (time when the default was taken), or "workout"
    # per point
    factor: np.ndarray  # grade factor with technical sections: the model every GAP figure is measured in
    alloc_factor: np.ndarray  # ``factor`` with the up/down bias (holding pace, technical sections only)
    elapsed_s: np.ndarray  # arriving at each point, stops before it included
    pace_s_per_m: np.ndarray  # pace, GAP and vertical speed while moving
    gap_pace_s_per_m: np.ndarray
    vspeed_m_per_s: np.ndarray
    # totals
    distance_m: float
    flat_m: float  # flat-equivalent distance, integral of ``factor``
    gain_m: float
    grade_min: float
    grade_max: float
    time_s: float  # elapsed, stops included
    avg_pace_s_per_m: float  # averages over the moving time
    avg_speed_m_per_s: float
    avg_gap_s_per_m: float
    initial_gap_s_per_m: float  # the GAP fatigue trend at the start and finish: the trend covers flat_m in time_s
    final_gap_s_per_m: float
    held_m: float  # the distance the held pace covers in the moving time: flat_m holding GAP; see plan()
    initial_held_s_per_m: float  # the held pace's fatigue trend at the start and finish (the GAP's, holding GAP)
    final_held_s_per_m: float
    fatigue_per_h: float  # effective, after converting split_pct
    default_time_s: (
        float  # the recording's elapsed time, else twice world-record pace over the flat-equivalent distance
    )
    timed: bool  # the track's timestamps are a plausible recording of someone covering it
    outside_support: float  # fraction of the distance at grades the curve has no data for
    technical_m: list  # (start_m, end_m, fraction) as applied along this direction of travel
    waypoint_marks: list  # (distance_m, name), sorted
    splits: list[Split]
    steps: Steps
    overlay: Overlay | None
    # grade-model intervals at settings.level; None when the curve has no draws
    n_draws: int = 0
    elapsed_lo: np.ndarray | None = None
    elapsed_hi: np.ndarray | None = None
    time_ci: tuple[float, float] | None = None
    avg_pace_ci: tuple[float, float] | None = None
    avg_gap_ci: tuple[float, float] | None = None
    flat_ci: tuple[float, float] | None = None
    # pace: each draw's own d(elapsed)/d(distance), per point and per Steps bin
    pace_lo: np.ndarray | None = None
    pace_hi: np.ndarray | None = None
    step_pace_lo: np.ndarray | None = None
    step_pace_hi: np.ndarray | None = None
    elapsed_draws: np.ndarray | None = field(default=None, repr=False)  # (K, n)
    # TAP, with a Tap: the average, delta at it with an interval over the Tap's draws, the distance on trail
    avg_tap_s_per_m: float | None = None
    tap_delta: float | None = None  # m/s
    tap_delta_ci: tuple[float, float] | None = None
    trail_m: float = 0.0
    followed: Followed | None = None  # with a schedule
    moving_s: float = 0.0  # time_s less the stops
    moving_elapsed_s: np.ndarray | None = field(default=None, repr=False)  # per point, without the stops
    stops: list = field(default_factory=list)  # Stop, each passing of an aid station, along the route
    # per segment, with limits: 1 where a limit holds it back (at its fastest), -1 where one pushes it (at its
    # slowest), 0 where the held level sets it
    limited: np.ndarray | None = None

    def arrival(self, x, elapsed=None):
        """Elapsed time (s) on arriving at distance(s) x along ``elapsed`` (per point, stops included; by default
        the plan's own, else a draw's): its moving time there plus the stops before x."""
        dist = self.profile.distance
        el = self.elapsed_s if elapsed is None else elapsed
        stop_m = np.array([st.distance_m for st in self.stops])
        stop_cum = np.r_[0.0, np.cumsum([st.duration_s for st in self.stops])]
        before = np.searchsorted(stop_m, np.asarray(x, float), "left")
        return np.interp(x, dist, el - (self.elapsed_s - self.moving_elapsed_s)) + stop_cum[before]

    def clock(self):
        """(elapsed s, distance m): the plan's points, each stop as two points at its distance, arriving and
        leaving, so that interpolating between them stands still for the stop."""
        t, d = self.elapsed_s, self.profile.distance
        at = [(int(np.searchsorted(d, st.distance_m)), st.depart_s) for st in self.stops if st.duration_s > 0]
        if not at:
            return t, d
        k = np.array([i + 1 for i, _ in at])
        return np.insert(t, k, [x for _, x in at]), np.insert(d, k, d[k - 1])


# ---------------------------------------------------------------- pieces


def parse_technical(text, split_unit="mi"):
    """Technical sections from lines 'start-end pct' (distances in ``split_unit``) -> [(start_m, end_m, frac)]."""
    unit_m = UNIT_M[split_unit]
    sections = []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        m = re.fullmatch(r"(\d*\.?\d+)\s*-\s*(\d*\.?\d+)\s*[:,]?\s*([+-]?\d*\.?\d+)\s*%?", line)
        if not m:
            raise ValueError(f"line {n}: expected 'start-end percent', got {line!r}")
        start, end, pct = (float(g) for g in m.groups())
        if end <= start:
            raise ValueError(f"line {n}: end must be after start")
        if pct <= -100:
            raise ValueError(f"line {n}: percent must be above -100")
        sections.append((start * unit_m, end * unit_m, pct / 100.0))
    return sections


def _adjust(factor, grade, distance, bias, technical):
    """Uphill/downhill bias, then technical-section multipliers."""
    if bias != 0.0:
        factor = np.maximum(0.01, factor + bias * grade)
    for start, end, frac in technical:
        inside = (distance >= start) & (distance <= end)
        factor = np.where(inside, factor * (1.0 + frac), factor)
    return factor


def _effort(factor, distance):
    """Flat-equivalent distance (m): trapezoid integral of a per-point factor."""
    return _segment_effort(0.5 * (factor[:-1] + factor[1:]), distance)


def _segment_effort(seg_factor, distance):
    """Flat-equivalent distance (m): each segment's factor times its length, summed."""
    return float(np.sum(seg_factor * np.diff(distance)))


def _point_factor(seg_factor, distance):
    """Per-point factor from per-segment ones: the factor np.gradient of an even-effort elapsed time implies,
    so planned GAP pace (pace / factor) is flat where the effort is even."""
    h = np.diff(distance)
    inner = (h[:-1] * seg_factor[1:] + h[1:] * seg_factor[:-1]) / (h[:-1] + h[1:])
    return np.concatenate((seg_factor[:1], inner, seg_factor[-1:]))


def _elapsed_minutes(seg_factor, distance, total_time_minutes, fatigue_rate_per_hour):
    """Elapsed minutes at each point for an even effort finishing in ``total_time_minutes``; with fatigue, GAP
    pace grows as (1 + rate)**hours and the total is still conserved."""
    segment_effort = seg_factor * np.diff(distance)
    cumulative_effort = np.concatenate(([0.0], np.cumsum(segment_effort)))
    g_ratio = cumulative_effort / cumulative_effort[-1]
    if fatigue_rate_per_hour == 0.0:
        return total_time_minutes * g_ratio
    k = np.log1p(fatigue_rate_per_hour)
    total_hours = total_time_minutes / 60.0
    decay = 1.0 - np.exp(-k * total_hours)
    return -np.log1p(-decay * g_ratio) / k * 60.0


def effective_fatigue(fatigue_per_h, split_pct, total_time_s):
    """Fatigue rate; a nonzero split % R overrides it with R**(1/hours) - 1, so final GAP = (1 + R) x initial."""
    if split_pct == 0.0:
        return fatigue_per_h
    R = 1.0 + split_pct / 100.0
    T_hours = total_time_s / 60.0 / 60.0
    if R > 0 and T_hours > 0:
        return R ** (1.0 / T_hours) - 1.0
    return 0.0


def _trend(total_s, fatigue, length_m):
    """(initial, final) s/m of a pace that grows by the fatigue rate and covers length_m in total_s."""
    T_hours = total_s / 3600.0
    k_eff = np.log1p(fatigue)
    if abs(k_eff) < 1e-12 or T_hours <= 0:
        initial = total_s / length_m
    else:
        initial = 3600.0 * (1.0 - np.exp(-k_eff * T_hours)) / (k_eff * length_m)
    return float(initial), float(initial * (1.0 + fatigue) ** T_hours)


def _follow(schedule, distance, held, alloc, trail, ratio):
    """(total s, elapsed s per point, Followed) holding each step of ``schedule`` in turn.

    ``held`` and ``alloc`` are per segment the held distance per metre without and with the bias; a step multiplies
    them on ``trail`` segments by ratio(its held pace). A step's stretch comes from ``held``: a distance step
    covers its distance, a time step lasts until its held pace times the held distance covered is its time. Within
    the stretch, ``alloc`` shares that time out. The last step carries on to the finish; a step stops there."""
    ds = np.diff(distance)
    D = float(distance[-1])
    on = np.asarray(trail, float)
    road_h, trail_h, road_a, trail_a = (np.r_[0.0, np.cumsum(w * ds * x)] for w in (held, alloc) for x in (1 - on, on))
    cum_h = {}  # ratio -> cumulative held distance at the points

    def held_at(r):
        if r not in cum_h:
            cum_h[r] = road_h + r * trail_h
        return cum_h[r]

    stretches, paces, ratios = [], [], []
    a = t = 0.0
    out = Followed(stretches)
    for kind, amount, p in schedule:
        if a >= D:
            out.left_steps += 1
            out.left_m += amount if kind == "distance" else amount / p
            out.left_s += amount * p if kind == "distance" else amount
            continue
        r = ratio(p)
        h = held_at(r)
        h_a = float(np.interp(a, distance, h))
        if kind == "distance":
            b, past = min(a + amount, D), a + amount - D
        else:
            goal = h_a + amount / p
            b, past = (float(np.interp(goal, h, distance)), 0.0) if goal < h[-1] else (D, goal - h[-1])
        t_b = t + p * (float(np.interp(b, distance, h)) - h_a)
        stretches.append([a, b, t, t_b])
        paces.append(p)
        ratios.append(r)
        if past > 0:
            out.left_m += past
            out.left_s += past * p
        a, t = b, t_b
    if a < D:  # the last step carries on
        last = stretches[-1]
        h = held_at(ratios[-1])
        last[3] = last[2] + paces[-1] * (h[-1] - float(np.interp(last[0], distance, h)))
        last[1], out.carried_m = D, D - a
    st, rs = np.array(stretches), np.array(ratios)
    k = np.minimum(np.searchsorted(st[:, 1], distance, "left"), len(st) - 1)
    alloc_at = road_a + rs[k] * trail_a
    a_ends = [np.interp(st[:, i], distance, road_a) + rs * np.interp(st[:, i], distance, trail_a) for i in (0, 1)]
    frac = (alloc_at - a_ends[0][k]) / (a_ends[1][k] - a_ends[0][k])
    out.stretches = [tuple(float(x) for x in row) for row in st]
    return float(st[-1, 3]), st[k, 2] + (st[k, 3] - st[k, 2]) * frac, out


def _hms(s):
    s = round(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _limit_bounds(limits, ds, rise, seg, trail, tap, j=None):
    """Per segment (t_min, t_max), seconds, that ``limits`` allow. A pace limit converts by the segment's length, a
    GAP one by its grade factor ``seg`` too, a TAP one as GAP on road and, on ``trail``, through tap.trail_speed (of
    draw j). A vertical-speed limit converts by the segment's rise, and binds only where the rise has its sign. A
    fastest TAP that no trail GAP matches (the trail offset alone is more heart rate) is an error at the estimate;
    a draw leaves trail free of it."""
    lo, hi = np.zeros(len(ds)), np.full(len(ds), np.inf)
    for q, bound, v in limits:
        if q == "vspeed":
            sel = rise < 0 if bound == "max_descent" else rise > 0
            t = np.where(sel, np.abs(rise) / v, np.nan)
            if bound == "min_climb":
                hi = np.fmin(hi, t)
            else:
                lo = np.fmax(lo, t)
            continue
        t = v * ds if q == "pace" else v * seg * ds
        if q == "tap" and trail.any():
            w = tap.trail_speed(1.0 / v, j)
            if w <= 0 and bound == "fastest" and j is None:
                raise ValueError("The fastest TAP limit is too slow to match on trail: there the trail offset alone "
                                 "is more heart rate than flat road at it.")  # fmt: skip
            t = np.where(trail, seg * ds / w if w > 0 else (0.0 if bound == "fastest" else np.inf), t)
        if bound == "fastest":
            lo = np.maximum(lo, t)
        else:
            hi = np.minimum(hi, t)
    return lo, hi


def _within(times, lo, hi, total_s, family, x0, at=None):
    """Segment times clipped to [lo, hi] at the held level x whose clipped total is total_s, and that level.

    ``family(x)`` gives the held plan's segment times at level x > 0 (x0 the unlimited plan's), falling as x rises;
    ``times`` is family(x0). Limits that ``times`` already meets change nothing. ``at(i)`` says where segment i is,
    for errors; without it (a draw) contradictory bounds give way to the lower one, and bounds that cannot meet
    total_s are held."""
    tol = 1e-9
    if np.all(times >= lo * (1 - tol)) and np.all(times <= hi * (1 + tol)):
        return times, x0
    bad = lo > hi * (1 + tol)
    if bad.any():
        if at is not None:
            raise ValueError(f"The limits contradict each other from {at(int(np.argmax(bad)))}: no pace there meets "
                             "them all.")  # fmt: skip
        hi = np.maximum(hi, lo)
    t_min, t_max = float(lo.sum()), float(hi.sum())
    if t_min > total_s * (1 + tol) or t_max < total_s * (1 - tol):
        if at is not None:
            what, t = ("fastest", t_min) if t_min > total_s else ("slowest", t_max)
            raise ValueError(f"The limits cannot be met in this plan's {_hms(total_s)} of moving time: at the {what} "
                             f"they allow it takes {_hms(t)}.")  # fmt: skip
        return (lo if t_min > total_s else hi).copy(), x0

    def total(x):
        return float(np.clip(family(x), lo, hi).sum())

    a = b = x0
    for _ in range(200):
        if total(a) >= total_s:
            break
        a /= 2
    for _ in range(200):
        if total(b) <= total_s:
            break
        b *= 2
    for _ in range(60):
        mid = np.sqrt(a * b)
        a, b = (mid, b) if total(mid) > total_s else (a, mid)
    x = np.sqrt(a * b)
    return np.clip(family(x), lo, hi), x


def world_record_pace_min_per_mi(distance_mi):
    """Rough men's world-record pace (min/mi), piecewise linear in log-log, extrapolated past the anchors."""
    log_ds = np.log10([a[0] for a in WR_ANCHORS])
    log_ps = np.log10([a[1] for a in WR_ANCHORS])
    log_d = np.log10(distance_mi)
    if log_d < log_ds[0]:
        slope = (log_ps[1] - log_ps[0]) / (log_ds[1] - log_ds[0])
        log_p = log_ps[0] + slope * (log_d - log_ds[0])
    elif log_d > log_ds[-1]:
        slope = (log_ps[-1] - log_ps[-2]) / (log_ds[-1] - log_ds[-2])
        log_p = log_ps[-1] + slope * (log_d - log_ds[-1])
    else:
        log_p = float(np.interp(log_d, log_ds, log_ps))
    return float(10**log_p)


def _bin_avg_dist_weighted(series, ref_distance, edges):
    avgs = np.empty(len(edges) - 1)
    for i, (a, b) in enumerate(zip(edges[:-1], edges[1:])):
        mask = (ref_distance > a) & (ref_distance < b)
        d_seg = np.concatenate(([a], ref_distance[mask], [b]))
        s_seg = np.concatenate(
            ([np.interp(a, ref_distance, series)], series[mask], [np.interp(b, ref_distance, series)])
        )
        if b > a:
            avgs[i] = 0.5 * float(np.sum((s_seg[1:] + s_seg[:-1]) * np.diff(d_seg))) / (b - a)
        else:
            avgs[i] = np.nan
    return avgs


def _bin_avg_rate(numerator, denominator, ref_distance, edges):
    """Per-bin change of ``numerator`` over change of ``denominator``."""
    avgs = np.empty(len(edges) - 1)
    for i, (a, b) in enumerate(zip(edges[:-1], edges[1:])):
        n_a = np.interp(a, ref_distance, numerator)
        n_b = np.interp(b, ref_distance, numerator)
        d_a = np.interp(a, ref_distance, denominator)
        d_b = np.interp(b, ref_distance, denominator)
        avgs[i] = (n_b - n_a) / (d_b - d_a) if (d_b - d_a) != 0 else np.nan
    return avgs


def _in_units(x_m, split_unit):
    return x_m * M_TO_MI if split_unit == "mi" else x_m / 1000.0


def _unit_marks(profile, split_unit):
    """Whole split units along the route (m), then the finish unless the route ends on (within 0.001) a unit."""
    finish_u = _in_units(profile.distance[-1], split_unit)
    n = int(np.floor(finish_u))
    marks = [k * UNIT_M[split_unit] for k in range(1, n + 1)]
    if n == 0 or finish_u - n > 1e-3:
        marks.append(float(profile.distance[-1]))
    return marks


def match_waypoints(profile, waypoints):
    """(distance_m, name) of every visit to every waypoint, sorted along the route.

    Each track point belongs to its nearest waypoint only, so close waypoints (adjacent summits) do not alias;
    a waypoint visited twice (loops, out-and-backs) gives two marks."""
    marks = []
    if not waypoints:
        return marks
    distances_to_wps = np.array([haversine(wp.lat, wp.lon, profile.lat, profile.lon) for wp in waypoints])
    nearest_wp = np.argmin(distances_to_wps, axis=0)
    for wi, wp in enumerate(waypoints):
        d = distances_to_wps[wi]
        is_visit = (nearest_wp == wi) & (d < WAYPOINT_RADIUS_M)
        if not np.any(is_visit):
            continue
        transitions = np.diff(is_visit.astype(np.int8))
        starts = np.where(transitions == 1)[0] + 1
        ends = np.where(transitions == -1)[0] + 1
        if is_visit[0]:
            starts = np.concatenate(([0], starts))
        if is_visit[-1]:
            ends = np.concatenate((ends, [len(is_visit)]))
        # Closest point of each run; runs whose closest points are near each other along the route are a trail
        # kinking back across the radius, so they merge into one visit.
        merged = []  # (index, distance to waypoint)
        for s, e in zip(starts, ends):
            cand_idx = s + int(np.argmin(d[s:e]))
            cand_d = float(d[cand_idx])
            if merged and (profile.distance[cand_idx] - profile.distance[merged[-1][0]]) < WAYPOINT_MERGE_M:
                if cand_d < merged[-1][1]:
                    merged[-1] = (cand_idx, cand_d)
            else:
                merged.append((cand_idx, cand_d))
        marks += [(float(profile.distance[idx]), wp.name) for idx, _ in merged]
    marks.sort(key=lambda x: x[0])
    return marks


def _segment_gain(distance, elevation, a, b):
    inside = (distance > a) & (distance < b)
    seg = np.concatenate(([np.interp(a, distance, elevation)], elevation[inside], [np.interp(b, distance, elevation)]))
    return float(np.sum(np.maximum(0.0, np.diff(seg))))


def _recorded(profile, seg_factor, valid, tap, trail):
    """(Recorded, the cumulative TAP-equivalent distance at the timed points or None without a Tap), from the first
    timed point to the last; points between timed ones take times interpolated by distance."""
    i0, i1 = np.flatnonzero(valid)[[0, -1]]
    dist, time_s, ok = profile.distance[i0 : i1 + 1], profile.time_s[i0 : i1 + 1], valid[i0 : i1 + 1]
    t = np.where(ok, time_s, np.interp(dist, dist[ok], time_s[ok]))
    dt, ds = np.diff(t), np.diff(dist)
    flat = seg_factor[i0:i1] * ds
    moving = ds >= STOPPED_M_PER_S * dt
    tap_ds = None
    if tap is not None:
        tap_ds = np.where(moving, flat, 0.0)  # moving road, and a segment in no time, count their flat distance
        on = moving & trail[i0:i1] & (dt > 0)
        tap_ds[on] = tap.tap_speed(flat[on] / dt[on]) * dt[on]
    rec = Recorded(
        elapsed_s=float(t[-1] - t[0]),
        moving_s=float(np.sum(dt[moving])),
        distance_m=float(dist[-1] - dist[0]),
        moving_m=float(np.sum(ds[moving])),
        flat_m=float(np.sum(flat)),
        moving_flat_m=float(np.sum(flat[moving])),
        tap_m=None if tap_ds is None else float(np.sum(tap_ds)),
    )
    return rec, None if tap_ds is None else np.r_[0.0, np.cumsum(tap_ds)][ok]


def _overlay(profile, factor, seg_factor, edges, tap=None, trail=None):
    valid = np.isfinite(profile.time_s)
    if not np.any(valid):
        return None
    t = profile.time_s[valid]
    d = profile.distance[valid]
    z = profile.elevation[valid]
    if not t[-1] > t[0]:
        return None
    t_grid = np.arange(t[0], t[-1] + OVERLAY_GRID_S, OVERLAY_GRID_S)
    t_lo = np.clip(t_grid - OVERLAY_HALF_WINDOW_S, t[0], t[-1])
    t_hi = np.clip(t_grid + OVERLAY_HALF_WINDOW_S, t[0], t[-1])
    dd = np.interp(t_hi, t, d) - np.interp(t_lo, t, d)
    dz = np.interp(t_hi, t, z) - np.interp(t_lo, t, z)
    dt = t_hi - t_lo
    with np.errstate(divide="ignore", invalid="ignore"):
        pace = np.where(dd > 0, dt / dd, np.nan)
        vspeed = np.where(dt > 0, dz / dt, np.nan)
    d_grid = np.interp(t_grid, t, d)
    gap_pace = pace / np.interp(d_grid, profile.distance, factor)
    recorded, tap_m = _recorded(profile, seg_factor, valid, tap, trail)
    return Overlay(
        time_s=t,
        distance_m=d,
        elevation_m=z,
        grid_distance_m=d_grid,
        pace_s_per_m=pace,
        vspeed_m_per_s=vspeed,
        gap_pace_s_per_m=gap_pace,
        step_pace_s_per_m=_bin_avg_rate(t, d, d, edges),
        step_vspeed_m_per_s=_bin_avg_rate(z, t, d, edges),
        step_gap_pace_s_per_m=_bin_avg_dist_weighted(gap_pace, d_grid, edges),
        recorded=recorded,
        tap_m=tap_m,
        step_tap_pace_s_per_m=None if tap_m is None else _bin_avg_rate(t, tap_m, d, edges),
    )


def _outside(curve, grade):
    lo, hi = curve.support
    return ((grade < lo) | (grade > hi)).astype(float)


def _paired_draws(road_curve, trail_curve, grade, road):
    """(K, n) raw factors at each grade (per segment or per point): road and trail draws paired by index, K the
    fewer of the two; a curve without draws gives its best estimate in every row. None when neither has draws."""
    r, t = road_curve.draws_at(grade), trail_curve.draws_at(grade)
    if r is None and t is None:
        return None
    k = min(len(d) for d in (r, t) if d is not None)
    r = np.broadcast_to(road_curve(grade), (k, len(grade))) if r is None else r[:k]
    t = np.broadcast_to(trail_curve(grade), (k, len(grade))) if t is None else t[:k]
    return np.where(road, r, t)


def _interval(values, level):
    lo, hi = np.quantile(values, [(1.0 - level) / 2.0, (1.0 + level) / 2.0], axis=0)
    return lo, hi


# ---------------------------------------------------------------- plan


def plan(track, curve, settings=PlanSettings(), waypoints=(), searched=None, tap=None, road=None):
    """Even-effort pacing plan for ``track`` (a gpx.Track) under ``curve`` (a curves.GradeCurve).

    The target sets the total time and ``settings.hold`` how it is shared out: each stretch's time in proportion
    to its biased grade factor ("gap"), to its length ("pace"), or to its biased grade factor with trail's
    multiplied by u / w(u) ("tap"), where u is the TAP speed of the plan (the target's, or solved from the total)
    and w(u) = tap.trail_speed(u). Technical sections apply under any hold, the bias not under "pace".

    With curve draws, every draw goes through the same allocation and the plan carries intervals:
    with a time or pace target all draws finish together, so bands pinch at start and finish and the average
    GAP the total requires gets the interval; with a GAP target each draw's total is gap * its own
    flat-equivalent distance, so bands grow along the route and the finish time gets the interval.

    ``searched`` (a Searched) plans the route as a search scored it; settings.smoothing_m is not used.

    ``road`` (per track point) flags road points of an ordinary plan, for a Tap on "segments" and for a pair of
    curves (a searched route carries its own flags).

    With ``searched`` or ``road``, ``curve`` may be a (road, trail) pair: each stretch takes its surface's curve.
    The pair's draws go together by index, up to the shorter set; a curve without draws contributes its best
    estimate to every draw, and with no draws at all there are no intervals.

    Each draw allocates time by its own biased factor and measures its GAP figures by its own unbiased one.

    ``tap`` (a Tap) adds the average TAP and allows a TAP target and holding TAP; with either, the draws pair the
    curve's with the Tap's by index (a curve without draws gives its best estimate in each).

    ``settings.schedule`` sets the time in place of the target: each step holds its pace (by the hold) over its
    stretch, found with the unbiased factor; the bias then shares the stretch's time out within it, and technical
    sections apply as ever (``_follow``). Fatigue and split are not used. Every draw follows the same schedule, so
    a time step's stretch can differ between draws.

    ``settings.limits`` give each segment an interval of time [t_min, t_max] (``_limit_bounds``; several limits
    intersect, and contradictory ones are an error). The planned time is the held plan's clipped to it, at the held
    level (GAP or pace speed, or TAP speed u) whose clipped total is the target's: the unlimited plan's moving time,
    which for a GAP or TAP target is the time of an even plan at it. The rest of the route speeds up or slows down
    to make up what the limits take, still at one even level. Fatigue and split shape the held plan before it is
    clipped, on that plan's own clock; the bias, technical sections and ``reverse`` shape it as ever. A GAP limit
    is measured as every GAP figure is, with technical sections and without the bias. Bounds the time cannot meet
    are an error. Each draw goes through the same limiting with its own factors (and Tap draw); a draw whose bounds
    cannot meet its total is held at them. Limits do not apply to a schedule, whose steps set their own paces.

    Aid stations among ``waypoints`` (``is_aid_station``, not at the start or finish) stop the plan for
    ``settings.aid_stop_s`` at each passing (``Plan.stops``). A time target (or the default time) is the elapsed
    time, so the moving plan takes it less the stops; pace, GAP and TAP targets and a schedule set the moving plan,
    and the stops add to its time. Limits, fatigue and every average apply to the moving time."""
    s = settings
    s.validate()
    pair = isinstance(curve, tuple)
    if searched is None:
        if pair and road is None:
            raise ValueError("a (road, trail) pair of curves needs the route's surfaces (searched or road)")
        profile = build_profile(track, smoothing_m=s.smoothing_m, reverse=s.reverse, road=road)
    else:
        road_curve, trail_curve = curve if pair else (curve, curve)
        as_scored = SimpleNamespace(lat=track.lat, lon=track.lon, ele=searched.elevation, time=track.time)
        profile = build_profile(as_scored, smoothing_m=0.0, reverse=s.reverse, road=searched.road)
    dist = profile.distance
    D = float(dist[-1])
    technical = [(D - end, D - start, frac) if s.reverse else (start, end, frac) for start, end, frac in s.technical]

    if searched is None:
        # factor per point, trapezoid per segment
        def factors(raw, bias):
            f = _adjust(raw, profile.grade, dist, bias, technical)
            return f, 0.5 * (f[:-1] + f[1:])

        grade = profile.grade
        if pair:
            # A point takes the surface of the segment that starts at it (the last point, the last segment's), so a
            # segment where the surface changes averages the two curves' factors.
            road_curve, trail_curve = curve
            road_pt = np.r_[profile.road, profile.road[-1:]]
            raw = np.where(road_pt, road_curve(grade), trail_curve(grade))
            draws = _paired_draws(road_curve, trail_curve, grade, road_pt)
            out = np.where(road_pt, _outside(road_curve, grade), _outside(trail_curve, grade))
        else:
            raw = curve(grade)
            draws = curve.draws_at(grade)
            out = _outside(curve, grade)
        outside = float(np.sum(0.5 * (out[:-1] + out[1:]) * np.diff(dist)) / D)
    else:
        # factor per segment, at the segment's own grade
        seg_grade = 100.0 * np.diff(profile.elevation) / np.diff(dist)
        seg_mid = 0.5 * (dist[:-1] + dist[1:])
        road = profile.road

        def factors(raw, bias):
            f = _adjust(raw, seg_grade, seg_mid, bias, technical)
            return _point_factor(f, dist), f

        raw = np.where(road, road_curve(seg_grade), trail_curve(seg_grade))
        draws = _paired_draws(road_curve, trail_curve, seg_grade, road)
        out = np.where(road, _outside(road_curve, seg_grade), _outside(trail_curve, seg_grade))
        outside = float(np.sum(out * np.diff(dist)) / D)

    def model_and_alloc(raw):
        """((point, segment) factors of the grade model, the same with the bias for allocating time)."""
        model = factors(raw, 0.0)
        return model, factors(raw, s.bias) if s.bias else model

    (factor, seg_factor), (alloc_factor, alloc_seg) = model_and_alloc(raw)
    flat_m = _segment_effort(seg_factor, dist)

    flat_mi = flat_m * M_TO_MI
    record_s = world_record_pace_min_per_mi(flat_mi) * flat_mi * 60.0
    elapsed_s = float(np.nanmax(profile.time_s, initial=0.0))
    # Timestamps are a recording only if nobody could have run the route faster. Route builders stamp every point
    # with the moment of export, which would otherwise read as a run lasting seconds.
    timed = elapsed_s >= record_s
    default_time_s = elapsed_s if timed else 2.0 * record_s

    kind, value = s.target if s.target is not None else ("time", default_time_s)
    if s.schedule:
        kind, value = "workout", None
    limits = () if s.schedule else s.limits
    tap_limits = any(q == "tap" for q, _, _ in limits)
    if kind == "tap" and tap is None:
        raise ValueError("an Average TAP target needs the trail offset of a fit with road and trail grade curves")
    if s.hold == "tap" and tap is None:
        raise ValueError("an even TAP needs the trail offset of a fit with road and trail grade curves")
    if tap_limits and tap is None:
        raise ValueError("a TAP limit needs the trail offset of a fit with road and trail grade curves")
    trail = tap.trail_mask(profile) if tap is not None else np.zeros(len(dist) - 1, bool)
    # then each draw takes the Tap's draw of its index, if it has draws
    uses_tap = kind == "tap" or s.hold == "tap" or tap_limits

    wp_marks = match_waypoints(profile, waypoints)
    stops = [Stop(d, name, s.aid_stop_s) for d, name in wp_marks if is_aid_station(name) and 0.0 < d < D]
    stopped_s = sum(st.duration_s for st in stops)
    if kind == "time" and value <= stopped_s:
        raise ValueError(f"The aid-station stops ({len(stops)} x {_hms(s.aid_stop_s)}) take all of the total time.")
    ds, rise = np.diff(dist), np.diff(profile.elevation)

    def where(i):
        return f"{_in_units(dist[i], s.split_unit):.2f} {s.split_unit}"

    # Holding pace, time goes by distance with technical sections; the grade factor and the bias do not enter.
    tech_pt, tech_seg = factors(np.ones_like(raw), 0.0) if s.hold == "pace" else (None, None)

    def tap_scale(u, j=None):
        """Per segment, at TAP speed u: trail's time per flat-equivalent metre relative to road's."""
        w = tap.trail_speed(u, j)
        if w <= 0 and trail.any():
            raise ValueError("This Average TAP is too slow to match on trail: there the trail offset alone is more "
                             "heart rate than flat road at this pace.")  # fmt: skip
        return np.where(trail, u / w if w > 0 else 1.0, 1.0)

    def trail_ratio(p, j):
        """A workout step's tap_scale on trail, at held TAP p (s/m)."""
        u = 1.0 / p
        w = tap.trail_speed(u, j)
        if w <= 0 and trail.any():
            raise ValueError("A step's TAP is too slow to match on trail: there the trail offset alone is more heart "
                             "rate than flat road at its pace.")  # fmt: skip
        return u / w if w > 0 else 1.0

    def allocate(seg, seg_alloc, j=None):
        """One draw's plan from its unbiased and allocation segment factors: (moving time, fatigue, moving elapsed
        s, TAP speed held or None, Followed or None, (time, distance) of the held plan's trend, limited per segment
        or None). The target sets the total, the hold how it is shared out, and limits clip it; or the schedule sets
        both."""
        jt = j if uses_tap and tap.n_draws else None
        if s.schedule:
            held, alloc = (tech_seg, tech_seg) if s.hold == "pace" else (seg, seg_alloc)
            if s.hold == "tap":
                T, el, followed = _follow(s.schedule, dist, held, alloc, trail, lambda p: trail_ratio(p, jt))
            else:
                T, el, followed = _follow(s.schedule, dist, held, alloc, np.zeros_like(trail), lambda p: 1.0)
            return T, 0.0, el, None, followed, None, None
        u = m = None
        if kind == "tap":
            u = 1.0 / value
            m = tap_scale(u, jt)
            T = value * _segment_effort(seg * m, dist)  # the time of an even TAP at u
        else:
            T = value - stopped_s if kind == "time" else value * D if kind == "pace" else (
                value * _segment_effort(seg, dist))  # fmt: skip
            if s.hold == "tap":
                trail_flat = float(np.sum((seg * ds)[trail]))
                u = _solve_tap(tap, _segment_effort(seg, dist) - trail_flat, trail_flat, T, jt)
        if s.hold == "tap":
            weights = seg_alloc * (tap_scale(u, jt) if m is None else m)
        else:
            weights = tech_seg if s.hold == "pace" else seg_alloc
        fatigue = effective_fatigue(s.fatigue_per_h, s.split_pct, T)
        el = _elapsed_minutes(weights, dist, T / 60.0, fatigue) * 60.0
        if not limits:
            return T, fatigue, el, u, None, None, None
        lo, hi = _limit_bounds(limits, ds, rise, seg, trail, tap, jt)

        def family(x):
            """(segment times, held time, fatigue) of the unlimited plan at held speed x: TAP speed, else the held
            distance over its time."""
            if s.hold == "tap":
                w = tap.trail_speed(x, jt)
                if w <= 0 and trail.any():  # slower than any trail pace matches
                    return np.full(len(ds), np.inf), np.inf, 0.0
                sc = np.where(trail, x / w if w > 0 else 1.0, 1.0)
                Tx, wx = _segment_effort(seg * sc, dist) / x, seg_alloc * sc
            else:
                Tx, wx = held_m / x, weights
            fx = effective_fatigue(s.fatigue_per_h, s.split_pct, Tx)
            return np.diff(_elapsed_minutes(wx, dist, Tx / 60.0, fx)) * 60.0, Tx, fx

        held_m = _segment_effort(tech_seg if s.hold == "pace" else seg, dist)
        x0 = u if s.hold == "tap" else held_m / T
        free = np.diff(el)
        times, x = _within(free, lo, hi, T, lambda x: family(x)[0], x0, where if j is None else None)
        if x == x0 and np.array_equal(times, free):
            return T, fatigue, el, u, None, None, np.zeros(len(ds), np.int8)
        free, Tx, fx = family(x)
        limited = np.where(times > free * (1 + 1e-9), 1, np.where(times < free * (1 - 1e-9), -1, 0)).astype(np.int8)
        return T, fx, np.r_[0.0, np.cumsum(times)], x if s.hold == "tap" else None, None, (Tx, Tx * x), limited

    T, fatigue, moving, u_plan, followed, held_trend, limited = allocate(seg_factor, alloc_seg)
    if s.hold == "pace":
        alloc_factor = tech_pt
    if s.schedule and s.hold == "tap":  # the TAP of an even plan as long
        trail_flat = float(np.sum((seg_factor * np.diff(dist))[trail]))
        u_plan = _solve_tap(tap, flat_m - trail_flat, trail_flat, T)

    # Stops: each point's elapsed time counts those before it, so a station's point is the arrival there.
    stop_m = np.array([st.distance_m for st in stops])
    stop_cum = np.r_[0.0, np.cumsum([st.duration_s for st in stops])]
    before = np.zeros(len(dist))
    np.add.at(before, np.searchsorted(dist, stop_m) + 1, [st.duration_s for st in stops])
    before = np.cumsum(before)

    def arrive(x, mov):
        """Elapsed time on arriving at x, by moving elapsed time ``mov`` per point."""
        return np.interp(x, dist, mov) + stop_cum[np.searchsorted(stop_m, x, "left")]

    elapsed = moving + before
    for st, t in zip(stops, np.interp(stop_m, dist, moving) + stop_cum[:-1]):
        st.arrive_s, st.depart_s = float(t), float(t + st.duration_s)
    by_mark = {(st.distance_m, st.name): st for st in stops}

    pace = np.gradient(moving, dist)
    vspeed = np.gradient(profile.elevation, moving)

    avg_gap = T / flat_m
    initial_gap, final_gap = _trend(T, fatigue, flat_m)
    # the distance the held pace covers: flat-equivalent, technical-weighted or TAP-equivalent; with limits binding,
    # the held plan's, whose level the stretches no limit holds keep
    if held_trend is not None:
        T_held, held_m = held_trend
    else:
        T_held = T
        if s.hold == "gap":
            held_m = flat_m
        elif s.hold == "pace":
            held_m = _segment_effort(tech_seg, dist)
        else:
            held_m = _segment_effort(seg_factor * tap_scale(u_plan), dist)
    initial_held, final_held = _trend(T_held, fatigue, held_m)

    edges = np.array([0.0] + _unit_marks(profile, s.split_unit))
    steps = Steps(
        edges_m=edges,
        factor=_bin_avg_dist_weighted(factor, dist, edges),
        pace_s_per_m=_bin_avg_rate(moving, dist, dist, edges),
        vspeed_m_per_s=_bin_avg_rate(profile.elevation, moving, dist, edges),
        gap_pace_s_per_m=_bin_avg_dist_weighted(pace / factor, dist, edges),
    )

    # Split rows: (kind, end_m, name), then waypoint "passing" rows that carry elapsed time only; aid stations pass
    # in distance splits too.
    if s.split_mode == "waypoints":
        rows = [("waypoint", d, name) for d, name in wp_marks]
        if not rows or _in_units(D, s.split_unit) - _in_units(rows[-1][1], s.split_unit) > 1e-3:
            rows.append(("finish", D, None))
        passing = []
    else:
        rows = [("distance", d, None) for d in _unit_marks(profile, s.split_unit)]
        passing = [(d, n) for d, n in wp_marks if s.split_mode == "distance-waypoints" or is_aid_station(n)]
    ends = np.array([r[1] for r in rows])
    pass_d = np.array([d for d, _ in passing])

    def stops_to(x, side):
        return stop_cum[np.searchsorted(stop_m, x, side)]

    at_end = stops_to(ends, "right") - stops_to(ends, "left")  # the stops at each end itself

    def split_times(mov):
        """(arrival at each end, time from leaving the previous end), by moving elapsed time ``mov``."""
        cum = arrive(ends, mov)
        return cum, cum - np.r_[0.0, (cum + at_end)[:-1]]

    cum, dur = split_times(moving)
    moving_dur = np.diff(np.interp(ends, dist, moving), prepend=0.0)
    flat_at = np.interp(ends, dist, np.concatenate(([0.0], np.cumsum(seg_factor * np.diff(dist)))))
    flat_len = np.diff(flat_at, prepend=0.0)

    def at_stop(row, d, name):
        st = by_mark.get((d, name))
        row.aid = is_aid_station(name)
        row.depart_s = st.depart_s if st is not None and st.duration_s > 0 else None
        return row

    splits = []
    prev = 0.0
    for (row_kind, end, name), c, du, mdu, fl in zip(rows, cum, dur, moving_dur, flat_len):
        seg_len = end - prev
        splits.append(
            at_stop(
                Split(
                    kind=row_kind,
                    distance_m=float(end),
                    name=name,
                    elapsed_s=float(c),
                    gain_m=_segment_gain(dist, profile.elevation, prev, end),
                    duration_s=float(du),
                    pace_s_per_m=float(mdu / seg_len) if seg_len > 0 else None,
                    flat_m=float(fl),
                    moving_s=float(mdu),
                    stop_s=float(stops_to(end, "left") - stops_to(prev, "right")),
                ),
                end,
                name,
            )
        )
        prev = end
    pass_rows = [
        at_stop(Split(kind="passing", distance_m=d, name=name, elapsed_s=float(arrive(d, moving))), d, name)
        for d, name in passing
    ]

    result = Plan(
        profile=profile,
        settings=s,
        target_kind=kind,
        factor=factor,
        alloc_factor=alloc_factor,
        elapsed_s=elapsed,
        pace_s_per_m=pace,
        gap_pace_s_per_m=pace / factor,
        vspeed_m_per_s=vspeed,
        distance_m=D,
        flat_m=flat_m,
        gain_m=total_gain(profile),
        grade_min=float(profile.grade.min()),
        grade_max=float(profile.grade.max()),
        time_s=T + stopped_s,
        avg_pace_s_per_m=T / D,
        avg_speed_m_per_s=D / T,
        avg_gap_s_per_m=avg_gap,
        initial_gap_s_per_m=initial_gap,
        final_gap_s_per_m=final_gap,
        held_m=held_m,
        initial_held_s_per_m=initial_held,
        final_held_s_per_m=final_held,
        fatigue_per_h=fatigue,
        default_time_s=default_time_s,
        outside_support=outside,
        technical_m=technical,
        waypoint_marks=wp_marks,
        splits=splits,
        steps=steps,
        overlay=_overlay(profile, factor, seg_factor, edges, tap, trail) if timed else None,
        timed=timed,
        followed=followed,
        moving_s=T,
        moving_elapsed_s=moving,
        stops=stops,
        limited=limited,
    )

    if tap is not None:
        trail_flat = float(np.sum((seg_factor * ds)[trail]))
        if u_plan is None or held_trend is not None:  # the even TAP as long
            u = _solve_tap(tap, flat_m - trail_flat, trail_flat, T)
        else:
            u = u_plan
        result.avg_tap_s_per_m, result.tap_delta = 1.0 / u, tap.delta(u)
        result.trail_m = float(ds[trail].sum())
        if held_trend is None:
            w = tap.trail_speed(u)
            tap_ds = seg_factor * ds * np.where(trail, u / w if w > 0 else np.nan, 1.0)
        else:  # each segment at its own TAP, as a recording's
            dt = np.diff(moving)
            tap_ds = seg_factor * ds
            tap_ds[trail] = tap.tap_speed(tap_ds[trail] / dt[trail]) * dt[trail]
        cum_tap = np.r_[0.0, np.cumsum(tap_ds)]
        for sp, fl in zip(splits, np.diff(np.interp(ends, dist, cum_tap), prepend=0.0)):
            sp.tap_flat_m = float(fl)
        if tap.n_draws:
            deltas = [tap.delta(u, j) for j in range(tap.n_draws)]
            result.tap_delta_ci = tuple(float(x) for x in _interval(deltas, s.level))
        if uses_tap and tap.n_draws:  # the Tap's draws join the curve's
            n = tap.n_draws if draws is None else min(len(draws), tap.n_draws)
            draws = np.broadcast_to(raw, (n, len(raw))) if draws is None else draws[:n]

    if draws is not None:
        totals, flats, el_draws, cum_draws, dur_draws = [], [], [], [], []
        for j, raw_k in enumerate(draws):
            (_, seg), (_, seg_alloc) = model_and_alloc(raw_k)
            flat = _segment_effort(seg, dist)
            T_k, _, el, _, _, _, _ = allocate(seg, seg_alloc, j)
            c, du = split_times(el)
            totals.append(T_k)
            flats.append(flat)
            el_draws.append(el)
            cum_draws.append(c)
            dur_draws.append(du)
        totals, flats = np.array(totals), np.array(flats)
        moving_draws = np.array(el_draws)
        el_draws = moving_draws + before
        lvl = s.level
        result.n_draws = len(draws)
        result.elapsed_draws = el_draws
        result.elapsed_lo, result.elapsed_hi = _interval(el_draws, lvl)
        result.time_ci = tuple(float(x) for x in _interval(totals + stopped_s, lvl))
        result.avg_pace_ci = tuple(float(x) for x in _interval(totals / D, lvl))
        result.avg_gap_ci = tuple(float(x) for x in _interval(totals / flats, lvl))
        result.flat_ci = tuple(float(x) for x in _interval(flats, lvl))
        # Unlike elapsed time, pace does not pinch at the ends under a fixed total.
        result.pace_lo, result.pace_hi = _interval(np.gradient(moving_draws, dist, axis=1), lvl)
        bin_m = np.diff(edges)
        bin_s = np.diff(np.array([np.interp(edges, dist, el) for el in moving_draws]), axis=1)
        step_pace = np.divide(bin_s, bin_m, out=np.full(bin_s.shape, np.nan), where=bin_m != 0)
        result.step_pace_lo, result.step_pace_hi = _interval(step_pace, lvl)
        c_lo, c_hi = _interval(np.array(cum_draws), lvl)
        d_lo, d_hi = _interval(np.array(dur_draws), lvl)
        for i, sp in enumerate(splits):
            sp.elapsed_lo, sp.elapsed_hi = float(c_lo[i]), float(c_hi[i])
            sp.duration_lo, sp.duration_hi = float(d_lo[i]), float(d_hi[i])
        if len(pass_d):
            p_lo, p_hi = _interval(np.array([arrive(pass_d, el) for el in moving_draws]), lvl)
            for i, sp in enumerate(pass_rows):
                sp.elapsed_lo, sp.elapsed_hi = float(p_lo[i]), float(p_hi[i])

    # Passing rows sort after split rows at the same distance.
    result.splits = sorted(splits + pass_rows, key=lambda r: r.distance_m)
    return result
