"""Grade curves: the factor by which a grade multiplies time per meter, relative to flat ground.

A curve is a table on a grade grid, optionally with a per-grade sd, minutes of data behind each grade, and whole-curve
draws (one row per bootstrap replicate) so that uncertainty can be pushed through anything computed from it.

File format (``save`` writes it, ``load`` reads it and also plain 2-column and legacy 6-column tables)::

    # gapcurve 1
    # meta: {"athlete": "mike", "surface": "road", ...}
    # columns: grade_pct f f_sd minutes s000 s001 ...
    -12 0.7315 0.0402 23 0.7102 ...

The first two columns are (grade, factor), which is all vertmaxxer reads.

Past its table a curve follows its own form: Strava's, Garmin's and Minetti's their own definitions; any other a
grade form of hrmodel's running model, scaled to meet the table at each end. A fitted curve's meta holds the fit's
own formula (``form``: its ``type``, one of hrmodel's grade forms, "quad" when absent, with a, b, c) and the grades
its data cover (``support``); any other table gets the quadratic fitted to its rows.
"""

import functools
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from hrmodel.models import grade_f

DATA_DIR = Path(__file__).parent / "data" / "curves"
STRAVA_TABLE = DATA_DIR / "strava.dat"
BUILTINS = ("strava", "minetti", "garmin")

# Garmin's factor on a 1 %-grade grid from GARMIN_G0: fitted to the GAP speed an Enduro 3 records
# (gap_datafield/reference/gap_model.py). Above the grid it rises by GARMIN_TAIL_SLOPE per % up to GARMIN_CAP and is
# flat beyond, as fitted to whole runs' recorded GAP distance.
GARMIN_G0 = -24.0
GARMIN_F = (
    1.0335, 1.0119, 0.9920, 0.9739, 0.9575, 0.9428, 0.9300, 0.9188, 0.9094, 0.9018,
    0.8959, 0.8919, 0.8895, 0.8890, 0.8902, 0.8932, 0.8980, 0.9046, 0.9130, 0.9232,
    0.9352, 0.9489, 0.9642, 0.9809, 0.9991, 1.0203, 1.0459, 1.0753, 1.1076, 1.1433,
    1.1878, 1.2403, 1.3027, 1.3777, 1.4659, 1.5595, 1.6493, 1.7299, 1.7968,
)  # fmt: skip
GARMIN_TAIL_SLOPE = 0.1014
GARMIN_CAP = 25.0
MINETTI_SUPPORT = 45.0  # |grade| % over which Minetti et al. (2002) measured
FLOOR = 0.1  # hrmodel's floor on the quadratic grade factor
TABLE_GRADES = np.arange(-60.0, 61.0)  # the grades a published fitted curve and a table for the route finder span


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


def quad_form(abc, grade_pct, floor=FLOOR):
    """hrmodel's quadratic grade factor: 1 + a x + (b uphill, c downhill) x^2 with x = grade / 100, floored.
    ``abc`` is (3,), or (K, 3) for K curves at once."""
    abc = np.asarray(abc, dtype=float)
    a, b, c = (abc[..., i, None] if abc.ndim > 1 else abc[i] for i in range(3))
    g = np.asarray(grade_pct, dtype=float)
    return np.maximum(1 + a * (g / 100) + np.where(g < 0, c, b) * (g / 100) ** 2, floor)


def form_values(abc, grade_pct, floor=FLOOR, kind="quad"):
    """The grade factor of hrmodel's grade form ``kind`` with ``abc`` = (a, b, c), floored: "quad" is
    ``quad_form``. ``abc`` is (3,), or (K, 3) for K curves at once."""
    if kind == "quad":
        return quad_form(abc, grade_pct, floor)
    abc = np.asarray(abc, dtype=float)
    a, b, c = (abc[..., i, None] if abc.ndim > 1 else abc[i] for i in range(3))
    return grade_f(a, b, c, grade_pct, kind, floor)


def fit_quad(grade, f, weights=None, floor=FLOOR):
    """(a, b, c) of ``quad_form`` fitted to a table by weighted least squares, leaving out rows at the floor."""
    x = np.asarray(grade, dtype=float) / 100
    w = np.ones_like(x) if weights is None or not np.any(weights > 0) else np.asarray(weights, dtype=float)
    ok = (np.asarray(f) > floor) & (w > 0)
    A = np.column_stack([x, np.where(x >= 0, x * x, 0.0), np.where(x < 0, x * x, 0.0)])[ok]
    sw = np.sqrt(w[ok])
    return np.linalg.lstsq(A * sw[:, None], (np.asarray(f, dtype=float)[ok] - 1) * sw, rcond=None)[0]


def extend_with_form(x, grade, f, abc, floor=FLOOR, kind="quad"):
    """A table ``f`` on ``grade`` evaluated at ``x``: linear within it and, past each end, the grade form ``kind``
    (``form_values``) scaled to meet it there (a scale of exactly 1 when the table is the form's own values). ``f``
    may be (K, n) rows with ``abc`` (K, 3), for K curves at once."""
    x0 = np.asarray(x, dtype=float)
    x, rows = x0.ravel(), np.atleast_2d(f)
    out = np.array([np.interp(x, grade, row) for row in rows])
    for end, past in ((0, x < grade[0]), (-1, x > grade[-1])):
        if np.any(past):
            at_end = np.atleast_2d(form_values(abc, grade[[end]], floor, kind))[:, 0]
            out[:, past] = np.atleast_2d(form_values(abc, x[past], floor, kind)) * (rows[:, end] / at_end)[:, None]
    return out.reshape(x0.shape) if np.ndim(f) == 1 else out.reshape((len(rows), *x0.shape))


def minetti_factor(grade_pct):
    """Minetti et al. (2002) cost of running on a grade, relative to flat; polynomial in rise/run."""
    i = np.asarray(grade_pct, dtype=float) / 100.0
    c_r = 155.4 * i**5 - 30.4 * i**4 - 43.3 * i**3 + 46.3 * i**2 + 19.5 * i + 3.6
    return c_r / 3.6


def garmin_factor(grade_pct):
    """Garmin's curve: linear on its 1 % grid, its first segment carried on downhill, and uphill the fitted tail,
    held from GARMIN_CAP."""
    F = np.array(GARMIN_F)
    n = len(F)
    g = np.asarray(grade_pct, dtype=float)
    u = g - GARMIN_G0
    i = np.clip(np.floor(u), 0, n - 2).astype(int)
    out = F[i] + (F[i + 1] - F[i]) * (u - i)
    out = np.where(u <= 0, F[0] + (F[1] - F[0]) * u, out)
    g1 = GARMIN_G0 + n - 1
    return np.where(u > n - 1, F[n - 1] + GARMIN_TAIL_SLOPE * (np.minimum(g, GARMIN_CAP) - g1), out)


@dataclass(eq=False)
class GradeCurve:
    """A grade curve. ``draws`` is (K, n) on the same grid as ``grade``; ``builtin`` names a built-in evaluator.
    ``past_ends`` "linear" carries the table straight on past its ends, as vertmaxxer reads a table file."""

    grade: np.ndarray
    f: np.ndarray
    sd: np.ndarray | None = None
    minutes: np.ndarray | None = None
    draws: np.ndarray | None = None
    meta: dict = field(default_factory=dict)
    name: str = ""
    builtin: str | None = None
    past_ends: str = "form"

    @property
    def support(self):
        """The grades the data cover: a fitted curve's ``support``, else its table's."""
        lo, hi = self.meta.get("support") or (self.grade[0], self.grade[-1])
        return float(lo), float(hi)

    @property
    def floor(self):
        return (self.meta.get("form") or {}).get("floor", FLOOR)

    @property
    def form_type(self):
        """The grade form past the table: the fit's own when stored, else the quadratic."""
        return (self.meta.get("form") or {}).get("type", "quad")

    def form(self):
        """(a, b, c) of the form past the table: the fit's own when stored, else a quadratic fitted to the rows."""
        own = self.meta.get("form")
        if own:
            return np.array([own["a"], own["b"], own["c"]], dtype=float)
        return fit_quad(self.grade, self.f, self.minutes, self.floor)

    def draw_forms(self):
        """(K, 3): each draw's (a, b, c), the fit's own when stored, else a quadratic fitted to the draw's row."""
        own = (self.meta.get("form") or {}).get("draws")
        if own is not None and len(own) == len(self.draws):
            return np.array(own, dtype=float)
        return np.array([fit_quad(self.grade, d, self.minutes, self.floor) for d in self.draws])

    def __call__(self, grade_pct):
        if self.builtin == "strava" or self.past_ends == "linear":
            return interp_extrap(grade_pct, self.grade, self.f)
        if self.builtin == "minetti":
            return minetti_factor(grade_pct)
        if self.builtin == "garmin":
            return garmin_factor(grade_pct)
        return extend_with_form(grade_pct, self.grade, self.f, self.form(), self.floor, self.form_type)

    def draws_at(self, grade_pct):
        """(K, n) factors of every draw at ``grade_pct``, each extended past the grid like the best curve."""
        if self.draws is None:
            return None
        x = np.asarray(grade_pct, dtype=float)
        if self.past_ends == "linear":
            return np.array([interp_extrap(x, self.grade, d) for d in self.draws])
        return extend_with_form(x, self.grade, self.draws, self.draw_forms(), self.floor, self.form_type)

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


def for_search(curve):
    """The curve as the route finder reads it: a table spanning at least TABLE_GRADES, the curve's own rows kept and
    its own values elsewhere, carried straight on past the ends as vertmaxxer carries a table. Strava's is
    itself."""
    if curve.builtin == "strava":
        return curve
    g = curve.grade
    g = np.r_[TABLE_GRADES[TABLE_GRADES < g[0]], g, TABLE_GRADES[TABLE_GRADES > g[-1]]]
    meta = {**curve.meta, "support": list(curve.support)}
    return GradeCurve(grade=g, f=curve(g), draws=curve.draws_at(g), meta=meta, name=curve.name, past_ends="linear")
