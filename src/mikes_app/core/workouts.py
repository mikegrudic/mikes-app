"""Structured workouts: the internal form, a small text format, Zwift .zwo and FIT workout import, and flattening
to model input channels at 1 Hz.

Text format, one step per line; a repeat is a line ``5x`` followed by its steps, indented::

    10min easy
    5x
      3min @ 6:30/mi
      1:30 jog
    2mi @ 7:00/mi +4%
    6x
      3min @ 5k
    8min @ 250W 90rpm
    20min @ 88%
    10min @ 55% -> 75%

A step is an amount (a duration such as ``90s``, ``10min``, ``1h30min``, ``1:30`` or ``1:05:00``, or for runs a
distance ``400m``, ``2mi``, ``5km``), then optionally a target (``@`` is optional) with an optional ramp ``-> end``,
a grade (signed, ``+4%``, runs) and a cadence (``90rpm``, rides). Targets: a pace ``6:30/mi`` or ``4:00/km``
(runs), watts ``250W`` (rides), a percentage ``88%`` of threshold (FTP for rides, threshold speed for runs), or a
named effort (easy, jog, recovery, threshold, rest, and for runs the race paces 3k, 5k, 10k), optionally followed by
``pace``, resolved through ``Settings``. A step without a target is run at easy.
"""

import io
import re
from dataclasses import dataclass, field
from xml.etree import ElementTree

import numpy as np

SPORTS = ("run", "ride")
RACE_M = {"3k": 3000.0, "5k": 5000.0, "10k": 10000.0}  # race efforts (runs) and their distances
EFFORTS = ("easy", "jog", "recovery", "threshold", "rest", *RACE_M)
EASY_FTP = 0.55  # easy riding as a fraction of FTP
RIEGEL = 1.06  # race time ~ distance ** RIEGEL
UNIT_M = {"mi": 1609.344, "km": 1000.0, "m": 1.0}
MAX_REPEAT = 100
MAX_SECONDS = 24 * 3600.0


# ---------------------------------------------------------------- internal form


@dataclass(frozen=True)
class Target:
    """kind "pace": value in seconds per ``unit`` ("mi" | "km"); "power": W; "pct": percent of threshold;
    "effort": one of EFFORTS. Values are kept as written so text round-trips exactly."""

    kind: str
    value: float | str
    unit: str | None = None


@dataclass(frozen=True)
class Step:
    """Exactly one of duration_s and distance (value, unit in UNIT_M) is set."""

    duration_s: float | None = None
    distance: tuple[float, str] | None = None
    target: Target | None = None
    ramp_to: Target | None = None
    cadence: float | None = None  # rpm, rides
    grade: float | None = None  # %, runs

    @property
    def distance_m(self):
        return None if self.distance is None else self.distance[0] * UNIT_M[self.distance[1]]


@dataclass(frozen=True)
class Repeat:
    count: int
    steps: tuple[Step, ...]


@dataclass(frozen=True)
class Workout:
    name: str
    sport: str  # "run" | "ride"
    steps: tuple[Step | Repeat, ...]


def riegel_pace(threshold_pace, distance_m):
    """Race pace (s/m) over a distance, with threshold pace taken as the pace of a one-hour race."""
    one_hour_m = 3600.0 / threshold_pace
    return threshold_pace * (distance_m / one_hour_m) ** (RIEGEL - 1.0)


@dataclass(frozen=True)
class Settings:
    """What named efforts and percentages mean for one athlete. Paces in s/m; a race pace left None follows from
    threshold pace (``race_pace``), and recovery pace left None is easy pace."""

    easy_pace: float = 600.0 / 1609.344
    recovery_pace: float | None = None
    threshold_pace: float = 450.0 / 1609.344
    ftp: float = 250.0
    cadence: float = 90.0
    pace_3k: float | None = None
    pace_5k: float | None = None
    pace_10k: float | None = None

    def race_pace(self, race):
        """s/m for a key of RACE_M: the pace set, else Riegel's from threshold pace."""
        p = getattr(self, f"pace_{race}")
        return riegel_pace(self.threshold_pace, RACE_M[race]) if p is None else p

    def recovery(self):
        """s/m of a recovery step: the pace set, else easy pace."""
        return self.easy_pace if self.recovery_pace is None else self.recovery_pace


# ---------------------------------------------------------------- text format

_NUM = r"(?:\d+(?:\.\d*)?|\.\d+)"
_DUR_UNITS = {"h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "min": 60, "mins": 60,
              "minute": 60, "minutes": 60, "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1}  # fmt: skip
_DIST_UNITS = {"mi": "mi", "mile": "mi", "miles": "mi", "km": "km", "m": "m"}
_DUR_ONE = rf"({_NUM})\s*(hours?|hrs?|h|minutes?|mins?|seconds?|secs?|s)(?![a-z])"
_TOKENS = re.compile(
    "|".join(
        [
            r"(?P<arrow>->|→)",
            r"(?P<pace>(\d+):([0-5]\d)\s*/\s*(mi|km)(?![a-z]))",
            r"(?P<clock>\d+:\d\d(?::\d\d)?(?![\d:])(?!\s*/))",  # m:ss or h:mm:ss; never the start of a pace
            r"(?P<race>\d+k(?![a-z]))",  # 5k is an effort; 5km is a distance
            rf"(?P<grade>[+-]{_NUM}\s*%)",
            rf"(?P<pct>{_NUM}\s*%)",
            rf"(?P<watts>{_NUM}\s*(?:watts?|w)(?![a-z]))",
            rf"(?P<rpm>{_NUM}\s*rpm(?![a-z]))",
            rf"(?P<dur>(?:{_DUR_ONE}\s*)+)",
            rf"(?P<dist>{_NUM}\s*(?:miles?|mi|km|m)(?![a-z]))",
            r"(?P<word>[a-z]+)",
            r"(?P<at>@)",
            r"(?P<space>\s+)",
        ]
    )
)
_REPEAT = re.compile(r"(\d+)\s*x\s*:?")
_FIRST_NUM = re.compile(_NUM)


def _num(x):
    """Shortest text that reads back as the same float."""
    s = repr(float(x))
    return s.removesuffix(".0")


def _tokens(line):
    """[(kind, text)] or raises ValueError naming the unreadable part."""
    out, i = [], 0
    while i < len(line):
        m = _TOKENS.match(line, i)
        if not m or m.end() == i:
            bad = line[i:].split()[0]
            raise ValueError(f"cannot read {bad!r}")
        if m.lastgroup not in ("space", "at"):
            out.append((m.lastgroup, m.group(m.lastgroup).strip()))
        i = m.end()
    return out


_TARGETS = ("pace", "pct", "watts", "word", "race")


def _value(kind, text):
    """A Target from one target token."""
    if kind == "pace":
        m = re.fullmatch(r"(\d+):(\d\d)\s*/\s*(mi|km)", text)
        return Target("pace", float(int(m[1]) * 60 + int(m[2])), m[3])
    if kind == "pct":
        return Target("pct", float(_FIRST_NUM.search(text)[0]))
    if kind == "watts":
        return Target("power", float(_FIRST_NUM.search(text)[0]))
    if kind == "race" and text not in RACE_M:
        raise ValueError(f"unknown effort {text!r}; the race paces are {', '.join(RACE_M)}")
    if text not in EFFORTS:
        raise ValueError(f"unknown effort {text!r}; use {', '.join(EFFORTS)}, a pace, watts or a percentage")
    return Target("effort", text)


def _target_at(toks, i):
    """(Target, index after it) from the target token toks[i]; a named effort may be followed by ``pace``."""
    t = _value(*toks[i])
    i += 1
    if t.kind == "effort" and i < len(toks) and toks[i] == ("word", "pace"):
        i += 1
    return t, i


def _clock(text):
    """Seconds in ``m:ss`` or ``h:mm:ss``."""
    parts = [int(x) for x in text.split(":")]
    if parts[-1] > 59 or (len(parts) == 3 and parts[1] > 59):
        raise ValueError(f"in {text}, minutes and seconds run from 00 to 59 (1:30 is 90 s, 1:05:00 is 65 min)")
    return float(sum(x * 60**k for k, x in enumerate(reversed(parts))))


def _parse_step(line, sport):
    toks = _tokens(line)
    if toks and toks[0][0] == "race":
        raise ValueError(f"{toks[0][1]!r} is not a distance; write {toks[0][1]}m (3k, 5k and 10k are race paces)")
    if not toks or toks[0][0] not in ("dur", "clock", "dist"):
        raise ValueError("a step starts with a duration (90s, 10min, 1h30min, 1:30) or a distance (400m, 2mi, 5km)")
    kind, text = toks[0]
    dur = dist = None
    if kind in ("dur", "clock"):
        dur = _clock(text) if kind == "clock" else sum(float(n) * _DUR_UNITS[u] for n, u in re.findall(_DUR_ONE, text))
        if not dur > 0:
            raise ValueError("the duration must be more than zero")
    else:
        if sport == "ride":
            raise ValueError("ride steps need a duration; a distance would need a speed")
        n, u = re.fullmatch(rf"({_NUM})\s*([a-z]+)", text).groups()
        dist = (float(n), _DIST_UNITS[u])
        if not dist[0] > 0:
            raise ValueError("the distance must be more than zero")
    target = ramp = cadence = grade = None
    i = 1
    while i < len(toks):
        kind, text = toks[i]
        if kind in _TARGETS:
            if target is not None:
                raise ValueError(f"a second target {text!r}; a ramp is written 'start -> end'")
            target, i = _target_at(toks, i)
            if i < len(toks) and toks[i][0] == "arrow":
                if i + 1 >= len(toks) or toks[i + 1][0] not in _TARGETS:
                    raise ValueError("a ramp needs an end target after '->'")
                ramp, i = _target_at(toks, i + 1)
            continue
        elif kind == "arrow":
            raise ValueError("'->' must follow a target")
        elif kind == "clock" and text.count(":") == 1:
            raise ValueError(f"a pace needs its unit: {text}/mi or {text}/km")
        elif kind == "grade":
            if sport == "ride":
                raise ValueError("a grade applies to runs (treadmill incline); rides use watts")
            if grade is not None:
                raise ValueError("a second grade")
            grade = float(text.rstrip("% "))
        elif kind == "rpm":
            if sport == "run":
                raise ValueError("cadence in rpm applies to rides")
            if cadence is not None:
                raise ValueError("a second cadence")
            cadence = float(_FIRST_NUM.search(text)[0])
        else:
            raise ValueError(f"{text!r} is out of place; write the amount first, then the target")
        i += 1
    for t in (target, ramp):
        if t is None:
            continue
        if t.kind == "pace" and sport == "ride":
            raise ValueError("a pace applies to runs; give rides watts or a percentage of FTP")
        if t.value in RACE_M and sport == "ride":
            raise ValueError(f"{t.value} pace applies to runs; give rides watts or a percentage of FTP")
        if t.kind == "power" and sport == "run":
            raise ValueError("watts apply to rides; give runs a pace or a percentage of threshold pace")
        if t.kind in ("pace", "power") and not t.value > 0:
            raise ValueError("a pace or power must be more than zero")
    if dist is not None and any(t is not None and t == Target("effort", "rest") for t in (target, ramp)):
        raise ValueError("a distance cannot be covered at rest; give the rest a duration")
    return Step(duration_s=dur, distance=dist, target=target, ramp_to=ramp, cadence=cadence, grade=grade)


def parse_workout(text, sport, name=""):
    """(Workout, []) or (None, [(line_number, message), ...])."""
    if sport not in SPORTS:
        return None, [(0, f"sport must be one of {SPORTS}")]
    lines = [(n, raw.expandtabs(4).rstrip()) for n, raw in enumerate(text.splitlines(), 1)]
    lines = [(n, s) for n, s in lines if s.strip()]
    errors, steps = [], []
    i = 0
    while i < len(lines):
        n, s = lines[i]
        indent = len(s) - len(s.lstrip())
        body = s.strip().lower()
        m = _REPEAT.fullmatch(body)
        if m:
            count = int(m[1])
            j = i + 1
            block = []
            while j < len(lines) and len(lines[j][1]) - len(lines[j][1].lstrip()) > indent:
                block.append(lines[j])
                j += 1
            if not 1 <= count <= MAX_REPEAT:
                errors.append((n, f"a repeat count must be 1 to {MAX_REPEAT}"))
            if not block:
                errors.append((n, f"'{m[1]}x' needs the steps to repeat on the following lines, indented"))
            inner = []
            for bn, bs in block:
                if _REPEAT.fullmatch(bs.strip().lower()):
                    errors.append((bn, "repeats nest one level only"))
                    continue
                try:
                    inner.append(_parse_step(bs.strip().lower(), sport))
                except ValueError as e:
                    errors.append((bn, str(e)))
            steps.append(Repeat(count, tuple(inner)))
            i = j
            continue
        if indent > 0:
            errors.append((n, "indented, but not under a repeat line such as '5x'"))
        else:
            try:
                steps.append(_parse_step(body, sport))
            except ValueError as e:
                errors.append((n, str(e)))
        i += 1
    if not errors and not steps:
        errors.append((1, "the workout has no steps"))
    if errors:
        return None, sorted(errors)
    return Workout(name, sport, tuple(steps)), []


def step_lines(text):
    """Line numbers (from 1) of the steps of ``text``, which parses without errors, in the order of ``written``."""
    lines = [(n, raw.strip().lower()) for n, raw in enumerate(text.splitlines(), 1)]
    return [n for n, s in lines if s and not _REPEAT.fullmatch(s)]


def format_duration(s):
    """``90s``, ``2min30s``, ``10min``, ``1h30min``."""
    s = float(s)
    if s < 120 and s % 60:
        return f"{_num(s)}s"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    parts = [f"{int(h)}h" if h else "", f"{int(m)}min" if m else "", f"{_num(sec)}s" if sec else ""]
    return "".join(parts) or "0s"


def format_target(t):
    if t.kind == "pace":
        s = round(t.value)
        return f"{s // 60}:{s % 60:02d}/{t.unit}"
    if t.kind == "power":
        return f"{_num(t.value)}W"
    if t.kind == "pct":
        return f"{_num(t.value)}%"
    return t.value


def format_amount(step):
    if step.distance is not None:
        return f"{_num(step.distance[0])}{step.distance[1]}"
    return format_duration(step.duration_s)


def format_step(step):
    parts = [format_amount(step)]
    if step.target is not None:
        if step.target.kind == "effort" and step.ramp_to is None:
            parts.append(step.target.value)
        else:
            parts.append("@ " + format_target(step.target))
            if step.ramp_to is not None:
                parts.append("-> " + format_target(step.ramp_to))
    if step.grade is not None:
        parts.append(f"{'+' if step.grade >= 0 else '-'}{_num(abs(step.grade))}%")
    if step.cadence is not None:
        parts.append(f"{_num(step.cadence)}rpm")
    return " ".join(parts)


def format_workout(w):
    out = []
    for s in w.steps:
        if isinstance(s, Repeat):
            out.append(f"{s.count}x")
            out += ["  " + format_step(x) for x in s.steps]
        else:
            out.append(format_step(s))
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- flattening


@dataclass(eq=False)
class Flat:
    """A workout at 1 Hz. Sample i stands for the second ending at t[i] (t[0] = 0 only sets the start); the last
    sample may be shorter. Executed steps (repeats unrolled) are samples bounds[j]:bounds[j + 1]."""

    t: np.ndarray
    channels: dict[str, np.ndarray]
    bounds: np.ndarray
    steps: list[Step]
    reps: list[tuple[int, int] | None]  # (iteration from 1, count) for a step inside a repeat
    levels: np.ndarray  # (n_steps, 2) speed (m/s) or power (W) at each step's start and end
    durations: np.ndarray  # s
    distances: np.ndarray  # m (runs; NaN for rides)


def level(target, sport, settings):
    """Speed (m/s) for a run or power (W) for a ride. No target is easy."""
    t = target or Target("effort", "easy")
    if sport == "run":
        if t.kind == "pace":
            return UNIT_M[t.unit] / t.value
        if t.kind == "pct":
            return t.value / 100.0 / settings.threshold_pace
        if t.kind == "power":
            raise ValueError("watts apply to rides")
        if t.value in RACE_M:
            return 1.0 / settings.race_pace(t.value)
        pace = {"easy": settings.easy_pace, "jog": settings.easy_pace, "recovery": settings.recovery(),
                "threshold": settings.threshold_pace}  # fmt: skip
        return 0.0 if t.value == "rest" else 1.0 / pace[t.value]
    if t.kind == "power":
        return float(t.value)
    if t.kind == "pct":
        return t.value / 100.0 * settings.ftp
    if t.kind == "pace" or t.value in RACE_M:
        raise ValueError("a pace applies to runs")
    share = {"easy": EASY_FTP, "jog": EASY_FTP, "recovery": EASY_FTP, "threshold": 1.0, "rest": 0.0}
    return share[t.value] * settings.ftp


def written(workout):
    """The steps in the order they are written, a repeat's once each."""
    return [x for s in workout.steps for x in (s.steps if isinstance(s, Repeat) else (s,))]


def executed(workout):
    """[(step, (iteration, count) | None)] in the order they are done."""
    out = []
    for s in workout.steps:
        if isinstance(s, Repeat):
            out += [(x, (k + 1, s.count)) for k in range(s.count) for x in s.steps]
        else:
            out.append((s, None))
    return out


def written_index(workout):
    """For each executed step, its index in ``written``."""
    out, base = [], 0
    for s in workout.steps:
        if isinstance(s, Repeat):
            out += [base + k for _ in range(s.count) for k in range(len(s.steps))]
            base += len(s.steps)
        else:
            out.append(base)
            base += 1
    return out


def flatten(workout, settings=Settings()):
    """Model input channels at 1 Hz: v (m/s) and g (%) for runs, w (W) and cad (rpm) for rides. Ramps are
    linear in time in speed or power; a distance step lasts distance / its mean speed."""
    run = workout.sport == "run"
    ex = executed(workout)
    if not ex:
        raise ValueError("the workout has no steps")
    lv = np.array([(level(s.target, workout.sport, settings), level(s.ramp_to or s.target, workout.sport, settings))
                   for s, _ in ex])  # fmt: skip
    dur = np.empty(len(ex))
    dist = np.full(len(ex), np.nan)
    for j, (s, _) in enumerate(ex):
        if s.distance is not None:
            v = lv[j].mean()
            if not v > 0:
                raise ValueError(f"step {j + 1}: a distance needs a speed above zero")
            dur[j] = s.distance_m / v
        else:
            dur[j] = s.duration_s
        if run:
            dist[j] = dur[j] * lv[j].mean()
    total = float(dur.sum())
    if total > MAX_SECONDS:
        raise ValueError(f"the workout lasts more than {MAX_SECONDS / 3600:g} hours")
    ends = np.cumsum(dur)
    starts = ends - dur
    t = np.unique(np.r_[np.arange(0.0, total), total])
    mid = 0.5 * (t[:-1] + t[1:])
    j = np.minimum(np.searchsorted(ends, mid, "right"), len(ex) - 1)
    frac = (mid - starts[j]) / dur[j]
    x = lv[j, 0] + (lv[j, 1] - lv[j, 0]) * frac
    x = np.r_[x[0], x]
    js = np.r_[j[0], j]
    bounds = np.r_[0, np.searchsorted(js, np.arange(1, len(ex)), "left"), len(t)]
    if run:
        g = np.array([0.0 if s.grade is None else s.grade for s, _ in ex])[js]
        channels = {"v": x, "g": g}
    else:
        cad_step = np.array([s.cadence if s.cadence is not None else np.nan for s, _ in ex])[js]
        cad = np.where(np.isfinite(cad_step), cad_step, np.where(x > 0, settings.cadence, 0.0))
        channels = {"w": x, "cad": cad}
    return Flat(t, channels, bounds, [s for s, _ in ex], [r for _, r in ex], lv, dur, dist)


# ---------------------------------------------------------------- import


@dataclass
class Imported:
    """An imported workout and what could not be represented (shown to the user)."""

    workout: Workout
    notes: list[str] = field(default_factory=list)


def _pct(fraction):
    return Target("pct", round(float(fraction) * 100.0, 1))


def read_zwo(data):
    """Zwift workout. SteadyState, Warmup, Cooldown, Ramp, IntervalsT and FreeRide steps; power as a fraction of
    FTP (of threshold speed for runs); Duration in seconds, or metres when durationType is distance."""
    try:
        root = ElementTree.parse(io.BytesIO(data)).getroot()
    except ElementTree.ParseError as e:
        raise ValueError(f"not a Zwift workout (.zwo): {e}") from None
    if root.tag != "workout_file" or root.find("workout") is None:
        raise ValueError("not a Zwift workout (.zwo): no <workout_file> with a <workout>")
    sport = "run" if (root.findtext("sportType") or "bike").strip().lower() == "run" else "ride"
    by_distance = (root.findtext("durationType") or "").strip().lower() == "distance"
    name = (root.findtext("name") or "").strip()
    notes, steps = [], []

    def num(el, key, default=None):
        v = el.get(key)
        if v is None:
            for k, x in el.attrib.items():  # attribute case varies between editors
                if k.lower() == key.lower():
                    v = x
        return default if v is None else float(v)

    def amount(el, key="Duration"):
        d = num(el, key)
        if d is None or d <= 0:
            return None
        if by_distance and sport == "run":
            return {"distance": (d, "m")}
        return {"duration_s": d}

    def extra(el, cad_key="Cadence"):
        cad = num(el, cad_key)
        if cad is None:
            return {}
        if sport == "run":
            notes.append(f"step {len(steps) + 1}: run cadence {cad:g} is not modeled; left out")
            return {}
        return {"cadence": cad}

    for k, el in enumerate(root.find("workout"), 1):
        tag = el.tag
        if el.get("pace") is not None and sport == "run":
            notes.append(f"step {k}: Zwift pace reference {el.get('pace')} read as threshold pace")
        if tag in ("SteadyState", "SolidState"):
            a, p = amount(el), num(el, "Power")
            if a is None or p is None:
                notes.append(f"step {k}: {tag} without Duration or Power; left out")
                continue
            steps.append(Step(**a, target=_pct(p), **extra(el)))
        elif tag in ("Warmup", "Cooldown", "Ramp"):
            a, lo, hi = amount(el), num(el, "PowerLow"), num(el, "PowerHigh")
            if a is None or lo is None or hi is None:
                notes.append(f"step {k}: {tag} without Duration, PowerLow or PowerHigh; left out")
                continue
            steps.append(Step(**a, target=_pct(lo), ramp_to=None if hi == lo else _pct(hi), **extra(el)))
        elif tag == "IntervalsT":
            n = int(num(el, "Repeat", 1))
            on, off = amount(el, "OnDuration"), amount(el, "OffDuration")
            p_on, p_off = num(el, "OnPower", num(el, "PowerOnHigh")), num(el, "OffPower", num(el, "PowerOffLow"))
            if on is None or off is None or p_on is None or p_off is None:
                notes.append(f"step {k}: IntervalsT without on/off durations and powers; left out")
                continue
            body = (
                Step(**on, target=_pct(p_on), **extra(el)),
                Step(**off, target=_pct(p_off), **extra(el, "CadenceResting")),
            )
            steps.append(Repeat(min(max(n, 1), MAX_REPEAT), body))
        elif tag in ("FreeRide", "MaxEffort"):
            a = amount(el)
            if a is None:
                notes.append(f"step {k}: {tag} without Duration; left out")
                continue
            what = "free ride" if tag == "FreeRide" else "max effort"
            notes.append(f"step {k}: {what} has no target; predicted at easy")
            steps.append(Step(**a, **extra(el)))
        elif tag.lower() == "textevent":
            continue
        else:
            notes.append(f"step {k}: <{tag}> is not supported; left out")
    if not steps:
        raise ValueError("the Zwift workout has no steps that can be used")
    return Imported(Workout(name, sport, tuple(steps)), notes)


_FIT_SPORT = {"running": "run", "cycling": "ride"}
_FIT_TARGETS = {0: "speed", 1: "heart_rate", 2: "open", 3: "cadence", 4: "power", 5: "grade", 6: "resistance"}


def _fit_distance(m, pace_unit):
    """Metres as a distance in the unit it reads best in."""
    for unit in (pace_unit, "km" if pace_unit == "mi" else "mi"):
        x = m / UNIT_M[unit]
        if abs(round(x, 2) - x) * UNIT_M[unit] < 0.5:
            return (round(x, 2), unit)
    return (float(round(m)), "m")


def _fit_pace(v, unit):
    return Target("pace", float(round(UNIT_M[unit] / v)), unit)


def _fit_power(raw):
    """FIT workout power: below 1000 percent of FTP, from 1000 watts plus 1000."""
    return Target("power", float(raw - 1000)) if raw >= 1000 else Target("pct", float(raw))


def read_fit_workout(data, pace_unit="mi"):
    """FIT workout file (``workout`` and ``workout_step`` messages). Durations: time, distance, and
    repeat-until-steps-complete (repeats nested deeper than one level are unrolled). Targets: custom speed
    (as the pace of the middle speed), custom power (watts or % FTP, middle value), custom cadence (primary or
    secondary, rides), open. Steps of another duration kind are left out and targets of another kind dropped;
    every such case is noted."""
    import fitparse

    try:
        ff = fitparse.FitFile(io.BytesIO(data))
        msgs = list(ff.get_messages(["file_id", "workout", "workout_step"]))
    except Exception as e:  # fitparse raises several exception types for a bad file
        raise ValueError(f"not a FIT file: {e}") from None
    head = [m.get_values() for m in msgs if m.name == "workout"]
    if not head:
        raise ValueError("the FIT file holds no workout")
    sport = _FIT_SPORT.get(head[0].get("sport"))
    if sport is None:
        raise ValueError(f"only running and cycling workouts can be used, not {head[0].get('sport')!r}")
    name = (head[0].get("wkt_name") or "").strip()
    rows = [m.get_values() for m in msgs if m.name == "workout_step"]
    rows.sort(key=lambda r: r.get("message_index", 0) or 0)
    notes = []
    out = []  # (first message index, Step | Repeat)

    def low_high(r, what):
        lo, hi = r.get(f"custom_target_{what}_low"), r.get(f"custom_target_{what}_high")
        vals = [x for x in (lo, hi) if x]
        return sum(vals) / len(vals) if vals else None

    for r in rows:
        idx = r.get("message_index", 0) or 0
        k = idx + 1
        dtype = r.get("duration_type")
        if dtype == "repeat_until_steps_cmplt":
            first, count = r.get("duration_step"), r.get("repeat_steps") or r.get("target_value")
            group = [x for x in out if x[0] >= (first or 0)]
            out = [x for x in out if x[0] < (first or 0)]
            body = []
            for _, item in group:
                if isinstance(item, Repeat):
                    notes.append(f"step {k}: a repeat inside a repeat was unrolled")
                    body += [s for _ in range(item.count) for s in item.steps]
                else:
                    body.append(item)
            if not body or not count:
                notes.append(f"step {k}: a repeat with no steps or no count; left out")
                out += group
                continue
            out.append((first or 0, Repeat(min(int(count), MAX_REPEAT), tuple(body))))
            continue
        if dtype == "time" and r.get("duration_time"):
            amount = {"duration_s": float(r["duration_time"])}
        elif dtype == "distance" and r.get("duration_distance"):
            if sport == "ride":
                notes.append(f"step {k}: a ride step ending on distance needs a speed; left out")
                continue
            amount = {"distance": _fit_distance(float(r["duration_distance"]), pace_unit)}
        else:
            how = "lap button" if dtype == "open" else str(dtype).replace("_", " ")
            notes.append(f"step {k}: ends on {how}, which has no fixed length; left out")
            continue
        target, cadence = None, None
        ttype = r.get("target_type")
        if ttype == "speed":
            v = low_high(r, "speed")
            if r.get("target_speed_zone") or v is None:
                notes.append(f"step {k}: speed zone targets are not supported; predicted at easy")
            elif sport == "ride":
                notes.append(f"step {k}: a speed target on a ride is not supported; predicted at easy")
            else:
                target = _fit_pace(v, pace_unit)
        elif ttype == "power":
            p = low_high(r, "power")
            if r.get("target_power_zone") or p is None:
                notes.append(f"step {k}: power zone targets are not supported; predicted at easy")
            elif sport == "run":
                notes.append(f"step {k}: running power is not modeled; predicted at easy")
            else:
                target = _fit_power(p)
        elif ttype == "cadence" and sport == "ride" and low_high(r, "cadence"):
            cadence = float(round(low_high(r, "cadence")))
        elif ttype not in (None, "open"):
            notes.append(f"step {k}: {str(ttype).replace('_', ' ')} targets are not supported; predicted at easy")
        # fitparse's profile predates the secondary target (fields 19-22), which then arrives as unknown_<n>
        st = r.get("secondary_target_type", r.get("unknown_19"))
        st = _FIT_TARGETS.get(st, f"type {st}") if isinstance(st, int) else st
        if st == "cadence" and sport == "ride":
            lo = r.get("secondary_custom_target_cadence_low", r.get("unknown_21"))
            hi = r.get("secondary_custom_target_cadence_high", r.get("unknown_22"))
            vals = [x for x in (lo, hi) if x]
            if vals:
                cadence = float(round(sum(vals) / len(vals)))
        elif st not in (None, "open"):
            notes.append(f"step {k}: secondary {str(st).replace('_', ' ')} target dropped")
        if target is None and r.get("intensity") == "rest" and "duration_s" in amount:
            target = Target("effort", "rest")
        out.append((idx, Step(**amount, target=target, cadence=cadence)))
    steps = tuple(item for _, item in out)
    if not steps:
        raise ValueError("the FIT workout has no steps that can be used")
    return Imported(Workout(name, sport, steps), notes)
