"""Grade curves: the factor by which a grade multiplies time per meter, relative to flat ground.

A curve is a table on a grade grid, optionally with a per-grade sd, minutes of data behind each grade, and whole-curve
draws (one row per bootstrap replicate) so that uncertainty can be pushed through anything computed from it.

File format (``save`` writes it, ``load`` reads it and also plain 2-column and legacy 6-column tables)::

    # gapcurve 1
    # meta: {"athlete": "mike", "surface": "road", ...}
    # columns: grade_pct f f_sd minutes s000 s001 ...
    -12 0.7315 0.0402 23 0.7102 ...

The first two columns are (grade, factor), which is all vertmaxxer reads.
"""

import functools
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

DATA_DIR = Path(__file__).parent / "data" / "curves"
STRAVA_TABLE = DATA_DIR / "strava.dat"
BUILTINS = ("strava", "minetti", "garmin")

# Garmin's factor on a 1 %-grade grid from GARMIN_G0: fitted to the GAP speed an Enduro 3 records
# (gap_datafield/reference/gap_model.py).
GARMIN_G0 = -24.0
GARMIN_F = (
    1.0370, 1.0157, 0.9955, 0.9767, 0.9594, 0.9439, 0.9303, 0.9186, 0.9089, 0.9012,
    0.8954, 0.8916, 0.8896, 0.8895, 0.8910, 0.8943, 0.8991, 0.9056, 0.9136, 0.9232,
    0.9345, 0.9475, 0.9625, 0.9795, 0.9989, 1.0210, 1.0462, 1.0750, 1.1080, 1.1458,
    1.1892, 1.2391, 1.2965, 1.3623, 1.4380, 1.5247, 1.6241, 1.7377, 1.8673,
)  # fmt: skip
MINETTI_SUPPORT = 45.0  # |grade| % over which Minetti et al. (2002) measured


@functools.cache
def _strava_table():
    g, f = np.loadtxt(STRAVA_TABLE).T
    return g, f


def interp_extrap(grade_pct, g, f):
    """Linear interpolation in (g, f), extended past each end along the end segment."""
    grade_pct = np.asarray(grade_pct, dtype=float)
    factor = np.interp(grade_pct, g, f)
    below = grade_pct < g[0]
    if np.any(below):
        slope = (f[1] - f[0]) / (g[1] - g[0])
        factor[below] = f[0] + slope * (grade_pct[below] - g[0])
    above = grade_pct > g[-1]
    if np.any(above):
        slope = (f[-1] - f[-2]) / (g[-1] - g[-2])
        factor[above] = f[-1] + slope * (grade_pct[above] - g[-1])
    return factor


def extend_with_strava(g, f):
    """(grades, factors) of a table carried past its own grades by Strava's curve, scaled to meet it at each end.

    Same construction as ``vertmaxxer.core.gap_table``, so the route finder and the planner agree."""
    sg, sf = _strava_table()
    lo, hi = sg < g[0], sg > g[-1]
    return (
        np.r_[sg[lo], g, sg[hi]],
        np.r_[sf[lo] * f[0] / np.interp(g[0], sg, sf), f, sf[hi] * f[-1] / np.interp(g[-1], sg, sf)],
    )


def outside_with_strava(grade_pct, inside, lo, hi, f_lo, f_hi):
    """A factor known on the grades [lo, hi] (``inside``, evaluated at ``grade_pct``), carried past them as a
    published curve is: Strava's curve scaled to meet f_lo and f_hi at the ends, straight on past Strava's own
    range (see ``extend_with_strava`` and ``interp_extrap``)."""
    g = np.asarray(grade_pct, dtype=float)
    out = interp_extrap(g, *extend_with_strava(np.array([lo, hi], float), np.array([f_lo, f_hi], float)))
    return np.where((g >= lo) & (g <= hi), inside, out)


def minetti_factor(grade_pct):
    """Minetti et al. (2002) cost of running on a grade, relative to flat; polynomial in rise/run."""
    i = np.asarray(grade_pct, dtype=float) / 100.0
    c_r = 155.4 * i**5 - 30.4 * i**4 - 43.3 * i**3 + 46.3 * i**2 + 19.5 * i + 3.6
    return c_r / 3.6


def garmin_factor(grade_pct):
    """Garmin's curve: linear on its 1 % grid, extended linearly past the ends."""
    F = np.array(GARMIN_F)
    n = len(F)
    u = np.asarray(grade_pct, dtype=float) - GARMIN_G0
    i = np.clip(np.floor(u), 0, n - 2).astype(int)
    out = F[i] + (F[i + 1] - F[i]) * (u - i)
    out = np.where(u <= 0, F[0] + (F[1] - F[0]) * u, out)
    return np.where(u >= n - 1, F[n - 1] + (F[n - 1] - F[n - 2]) * (u - (n - 1)), out)


@dataclass(eq=False)
class GradeCurve:
    """A grade curve. ``draws`` is (K, n) on the same grid as ``grade``; ``builtin`` names a built-in evaluator."""

    grade: np.ndarray
    f: np.ndarray
    sd: np.ndarray | None = None
    minutes: np.ndarray | None = None
    draws: np.ndarray | None = None
    meta: dict = field(default_factory=dict)
    name: str = ""
    builtin: str | None = None

    @property
    def support(self):
        return float(self.grade[0]), float(self.grade[-1])

    def __call__(self, grade_pct):
        if self.builtin == "strava":
            return interp_extrap(grade_pct, self.grade, self.f)
        if self.builtin == "minetti":
            return minetti_factor(grade_pct)
        if self.builtin == "garmin":
            return garmin_factor(grade_pct)
        return interp_extrap(grade_pct, *extend_with_strava(self.grade, self.f))

    def draws_at(self, grade_pct):
        """(K, n) factors of every draw at ``grade_pct``, each extended past the grid like the best curve."""
        if self.draws is None:
            return None
        x = np.asarray(grade_pct, dtype=float)
        return np.array([interp_extrap(x, *extend_with_strava(self.grade, d)) for d in self.draws])

    @classmethod
    def load(cls, name_or_path):
        if isinstance(name_or_path, str) and name_or_path in BUILTINS:
            return builtin(name_or_path)
        path = Path(name_or_path)
        lines = path.read_text().splitlines()
        data = np.loadtxt(path, ndmin=2)
        if data.shape[1] < 2:
            raise ValueError(f"{path}: a grade adjustment table needs two columns, grade (%) and factor")
        meta, columns = {}, None
        if lines and lines[0].startswith("# gapcurve"):
            for line in lines:
                if line.startswith("# meta:"):
                    meta = json.loads(line[len("# meta:") :])
                elif line.startswith("# columns:"):
                    columns = line[len("# columns:") :].split()
        if columns is None:
            # Plain (grade, factor) table, or the older personal table: grade, factor, sd, then other curves.
            columns = ["grade_pct", "f", "f_sd"][: data.shape[1]]
        if len(columns) < data.shape[1]:
            columns = columns + [None] * (data.shape[1] - len(columns))
        data = data[np.argsort(data[:, 0], kind="stable")]
        col = {name: data[:, i] for i, name in enumerate(columns) if name}

        def optional(name):
            v = col.get(name)
            return None if v is None or np.all(np.isnan(v)) else v

        draw_cols = [data[:, i] for i, name in enumerate(columns) if name and name[0] == "s" and name[1:].isdigit()]
        g, f = col["grade_pct"], col["f"]
        if len(g) < 2 or np.any(np.diff(g) <= 0) or not np.all(np.isfinite(f)) or np.any(f <= 0):
            raise ValueError(f"{path}: a grade adjustment table needs at least two distinct grades and factors above 0")
        return cls(
            grade=g,
            f=f,
            sd=optional("f_sd"),
            minutes=optional("minutes"),
            draws=np.array(draw_cols) if draw_cols else None,
            meta=meta,
            name=meta.get("name", path.stem),
        )

    def save(self, path):
        n = len(self.grade)
        nan = np.full(n, np.nan)
        cols = [self.grade, self.f, nan if self.sd is None else self.sd, nan if self.minutes is None else self.minutes]
        names = ["grade_pct", "f", "f_sd", "minutes"]
        if self.draws is not None:
            cols += list(self.draws)
            names += [f"s{k:03d}" for k in range(len(self.draws))]
        head = ["# gapcurve 1", "# meta: " + json.dumps(self.meta), "# columns: " + " ".join(names)]
        rows = [" ".join(repr(float(c[i])) for c in cols) for i in range(n)]
        Path(path).write_text("\n".join(head + rows) + "\n")


def builtin(name):
    if name == "strava":
        g, f = _strava_table()
        return GradeCurve(
            grade=g.copy(), f=f.copy(), name="strava", builtin="strava", meta={"source": "Strava GAP table"}
        )
    if name == "minetti":
        g = np.arange(-MINETTI_SUPPORT, MINETTI_SUPPORT + 1.0)
        meta = {"source": "Minetti et al. (2002)"}
        return GradeCurve(grade=g, f=minetti_factor(g), name="minetti", builtin="minetti", meta=meta)
    if name == "garmin":
        g = GARMIN_G0 + np.arange(len(GARMIN_F))
        meta = {"source": "Garmin Enduro 3 recorded GAP"}
        return GradeCurve(grade=g, f=np.array(GARMIN_F), name="garmin", builtin="garmin", meta=meta)
    raise ValueError(f"unknown built-in grade adjustment {name!r}; expected one of {BUILTINS}")
