import importlib.util
import os
from pathlib import Path

import numpy as np
import pytest

from mikes_app.core.curves import GradeCurve, builtin, extend_with_strava, interp_extrap

DATA = Path(__file__).parent.parent / "data"
LEGACY = Path(os.environ.get("MYG_TRAINING_DIR", Path.home() / "code" / "myg_training_2025"))
needs_legacy = pytest.mark.skipif(not LEGACY.is_dir(), reason="legacy repo myg_training_2025 not present")

GRID = np.r_[np.linspace(-80, 80, 3201), np.arange(-40, 41, 1.0), -34.74698448350189, 34.93677431721856]


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def legacy_profile():
    mod = _load_module("legacy_elevation_profile", LEGACY / "gap_calculator" / "elevation_profile.py")
    mod.GAP_TABLE_PATH = str(LEGACY / "gap_calculator" / "strava_GAP_table.dat")
    return mod


@pytest.mark.local
@needs_legacy
def test_strava_and_minetti_match_legacy_bitwise(legacy_profile):
    assert np.array_equal(GradeCurve.load("strava")(GRID), legacy_profile._strava_gap_factor(GRID))
    assert np.array_equal(GradeCurve.load("minetti")(GRID), legacy_profile._minetti_gap_factor(GRID))


@pytest.mark.local
@needs_legacy
def test_garmin_matches_datafield_reference():
    gap_model = _load_module("legacy_gap_model", LEGACY / "gap_datafield" / "reference" / "gap_model.py")
    grid = np.r_[GRID, -24.0, 14.0, -24.5, 14.5, -23.999, 13.999]
    expected = np.array([gap_model.factor(float(g)) for g in grid])
    assert np.array_equal(GradeCurve.load("garmin")(grid), expected)


def test_builtin_supports():
    assert GradeCurve.load("strava").support == pytest.approx((-34.747, 34.937), abs=1e-3)
    assert GradeCurve.load("minetti").support == (-45.0, 45.0)
    assert GradeCurve.load("garmin").support == (-24.0, 14.0)
    for name in ("strava", "minetti", "garmin"):
        c = GradeCurve.load(name)
        assert c.draws is None and c.draws_at(GRID) is None
        assert c(0.0) == pytest.approx(1.0, abs=0.12)


def _table(path, g, f, extra_cols=(), header=""):
    cols = np.column_stack([g, f, *extra_cols])
    np.savetxt(path, cols, header=header)
    return path


@pytest.fixture
def quad_table(tmp_path):
    g = np.arange(-12.0, 13.0)
    f = 1.0 + 0.04 * g + 0.0012 * g**2
    return _table(tmp_path / "quad.dat", g, f), g, f


def test_file_table_matches_vertmaxxer(quad_table):
    vcore = pytest.importorskip("vertmaxxer.core")
    path, g, f = quad_table
    curve = GradeCurve.load(path)
    assert np.array_equal(curve.grade, g) and np.array_equal(curve.f, f)
    assert curve.support == (-12.0, 12.0) and curve.sd is None and curve.draws is None
    table = vcore.gap_table(path)
    inside = (GRID >= table[0][0]) & (GRID <= table[0][-1])  # vertmaxxer holds its ends flat beyond Strava's grid
    assert np.array_equal(curve(GRID[inside]), vcore.gap_factor(GRID[inside], table))
    # Beyond Strava's grid the scaled Strava curve continues along its end segments.
    G, F = extend_with_strava(g, f)
    outside = GRID[~inside]
    assert len(outside) and np.array_equal(curve(outside), interp_extrap(outside, G, F))
    # Continuous where the table hands over to Strava's curve.
    for edge in (-12.0, 12.0):
        assert curve(np.array([edge - 1e-9, edge + 1e-9])) == pytest.approx(curve(np.array([edge, edge])), abs=1e-9)


def test_legacy_six_column_table(tmp_path):
    g = np.arange(-10.0, 11.0)
    f = 1.0 + 0.03 * g + 0.001 * g**2
    sd = 0.01 + 0.001 * np.abs(g)
    other = [np.full_like(g, 9.0)] * 3
    path = _table(tmp_path / "six.dat", g[::-1], f[::-1], [sd[::-1], *other], header="personal: comment\nmore")
    curve = GradeCurve.load(path)
    assert np.array_equal(curve.grade, g) and np.array_equal(curve.f, f) and np.array_equal(curve.sd, sd)
    assert curve.draws is None and curve.minutes is None and curve.name == "six"


@pytest.mark.local
@needs_legacy
def test_personal_tables_match_vertmaxxer():
    vcore = pytest.importorskip("vertmaxxer.core")
    tables = sorted((LEGACY / "gap_tables").glob("*.dat"))
    assert tables
    for path in tables:
        curve = GradeCurve.load(path)
        raw = np.loadtxt(path)
        assert np.array_equal(curve.sd, raw[np.argsort(raw[:, 0]), 2])
        table = vcore.gap_table(path)
        x = GRID[(GRID >= table[0][0]) & (GRID <= table[0][-1])]
        assert np.array_equal(curve(x), vcore.gap_factor(x, table)), path.name


def test_draws_follow_the_same_extension_rule(quad_table):
    path, g, f = quad_table
    rng = np.random.default_rng(1)
    draws = f * (1.0 + 0.02 * rng.standard_normal((5, len(g))))
    curve = GradeCurve(grade=g, f=f, draws=draws)
    at = curve.draws_at(GRID)
    assert at.shape == (5, len(GRID))
    for k in range(5):
        assert np.array_equal(at[k], GradeCurve(grade=g, f=draws[k])(GRID))
    same = GradeCurve(grade=g, f=f, draws=np.tile(f, (3, 1)))
    assert np.array_equal(same.draws_at(GRID), np.tile(GradeCurve.load(path)(GRID), (3, 1)))


def test_save_load_round_trip(tmp_path, quad_table):
    vcore = pytest.importorskip("vertmaxxer.core")
    _, g, f = quad_table
    rng = np.random.default_rng(2)
    draws = f * (1.0 + 0.03 * rng.standard_normal((200, len(g))))
    meta = {"athlete": "test", "surface": "road", "window": {"kind": "boxcar", "days": 91}, "n_sessions": 26}
    curve = GradeCurve(grade=g, f=f, sd=draws.std(axis=0), minutes=np.arange(len(g)) * 7.0, draws=draws, meta=meta)
    path = tmp_path / "fitted.dat"
    curve.save(path)
    text = path.read_text().splitlines()
    assert text[0] == "# gapcurve 1" and text[2].split()[1:6] == ["columns:", "grade_pct", "f", "f_sd", "minutes"]
    assert text[2].split()[-1] == "s199"
    back = GradeCurve.load(path)
    for attr in ("grade", "f", "sd", "minutes", "draws"):
        assert np.array_equal(getattr(back, attr), getattr(curve, attr)), attr
    assert back.meta == meta
    assert np.array_equal(np.loadtxt(path)[:, :2], np.column_stack([g, f]))  # what vertmaxxer reads
    table = vcore.gap_table(path)
    x = GRID[(GRID >= table[0][0]) & (GRID <= table[0][-1])]
    assert np.array_equal(back(x), vcore.gap_factor(x, table))

    bare = tmp_path / "bare.dat"
    GradeCurve(grade=g, f=f).save(bare)
    b = GradeCurve.load(bare)
    assert b.sd is None and b.minutes is None and b.draws is None and b.meta == {}


def test_builtin_save_round_trip(tmp_path):
    strava = GradeCurve.load("strava")
    strava.save(tmp_path / "strava.dat")
    back = GradeCurve.load(tmp_path / "strava.dat")
    assert np.array_equal(back(GRID), strava(GRID))  # Strava's table extended by itself is itself


def test_bad_tables_raise(tmp_path):
    with pytest.raises(ValueError, match="at least two distinct grades"):
        GradeCurve.load(_table(tmp_path / "one.dat", [1.0, 1.0], [1.0, 1.1]))
    with pytest.raises(ValueError, match="factors above 0"):
        GradeCurve.load(_table(tmp_path / "neg.dat", [0.0, 1.0], [1.0, -1.0]))
    with pytest.raises(ValueError, match="unknown built-in"):
        builtin("nope")
