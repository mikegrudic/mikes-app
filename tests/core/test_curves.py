import importlib.util
import os
from pathlib import Path

import numpy as np
import pytest

from mikes_app.core import curves as C
from mikes_app.core.curves import GradeCurve, builtin, fit_quad, for_search, interp_extrap, quad_form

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
    grid = np.r_[GRID, -24.0, 14.0, -24.5, 14.5, -23.999, 13.999, 20.0, 25.0, 30.0]
    expected = np.array([gap_model.garmin(float(g)) for g in grid])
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


def test_strava_is_unchanged():
    vcore = pytest.importorskip("vertmaxxer.core")
    strava = GradeCurve.load("strava")
    g, f = np.loadtxt(C.STRAVA_TABLE).T
    assert np.array_equal(strava(GRID), interp_extrap(GRID, g, f))  # its table, straight on past its ends
    assert np.array_equal(strava(GRID), vcore.gap_factor(GRID, vcore.gap_table()))
    assert for_search(strava) is strava


def test_quad_form_is_the_models_grade_factor():
    from hrmodel.models import RunGapModel, RunGapSurfacesModel, quad_f

    g = np.r_[GRID, -1e-300, 0.0, 1e-300]
    rng = np.random.default_rng(4)
    abc = np.column_stack([rng.normal(3, 3, 40), rng.normal(10, 20, 40), rng.normal(10, 20, 40)])
    assert np.array_equal(quad_form(abc, g), np.array([quad_f(*x, g) for x in abc]))
    th = np.r_[np.zeros(5), abc[0], abc[1]]
    assert np.array_equal(quad_form(abc[0], g), RunGapModel().grade_factor(th[:8], g))
    assert np.array_equal(quad_form(abc[1], g), RunGapSurfacesModel().grade_factor(th, g, "trail"))
    assert np.array_equal(quad_form([-9.0, 1.0, -5.0], g), np.maximum(quad_form([-9.0, 1.0, -5.0], g, 0.0), C.FLOOR))


def no_strava(monkeypatch):
    """Strava's table, unreadable: a curve other than the built-in that reads it raises."""

    def refuse():
        raise AssertionError("Strava's table read")

    monkeypatch.setattr(C, "_strava_table", refuse)


def test_imported_table_carries_on_by_its_own_quadratic(quad_table, monkeypatch):
    vcore = pytest.importorskip("vertmaxxer.core")
    path, g, f = quad_table
    curve = GradeCurve.load(path)
    assert np.array_equal(curve.grade, g) and np.array_equal(curve.f, f)
    assert curve.support == (-12.0, 12.0) and curve.sd is None and curve.draws is None
    inside = GRID[(GRID >= -12) & (GRID <= 12)]
    assert np.array_equal(curve(inside), vcore.gap_factor(inside, vcore.gap_table(path)))  # as vertmaxxer reads it
    no_strava(monkeypatch)
    assert curve.form() == pytest.approx([4.0, 12.0, 12.0], rel=1e-9)  # the table is that quadratic
    outside = GRID[(GRID < -12) | (GRID > 12)]
    assert np.allclose(curve(outside), quad_form([4.0, 12.0, 12.0], outside), rtol=1e-12, atol=0)
    # another table: the quadratic fitted to it, scaled to meet each end, so continuous there
    f2 = f * (1 + 0.02 * np.sin(g))
    c2 = GradeCurve(grade=g, f=f2)
    abc = fit_quad(g, f2)
    lo, hi = GRID[GRID < -12], GRID[GRID > 12]
    assert np.allclose(c2(lo), quad_form(abc, lo) * f2[0] / quad_form(abc, -12.0), rtol=1e-12, atol=0)
    assert np.allclose(c2(hi), quad_form(abc, hi) * f2[-1] / quad_form(abc, 12.0), rtol=1e-12, atol=0)
    for edge in (-12.0, 12.0):
        assert c2(np.array([edge - 1e-9, edge + 1e-9])) == pytest.approx(c2(np.array([edge, edge])), abs=1e-8)
    # minutes weight the fit
    w = np.where(g > 0, 1.0, 0.0)
    assert np.array_equal(GradeCurve(grade=g, f=f2, minutes=w).form(), fit_quad(g, f2, w))
    assert not np.allclose(fit_quad(g, f2, w), abc)


def test_a_fitted_curves_form_is_its_own_past_the_table(monkeypatch):
    no_strava(monkeypatch)
    g = np.arange(-20.0, 21.0)
    rng = np.random.default_rng(5)
    abc = np.array([3.5, 14.0, 12.0])
    draws_abc = abc * (1 + 0.05 * rng.standard_normal((30, 3)))
    meta = {"form": {"a": 3.5, "b": 14.0, "c": 12.0, "floor": 0.1, "draws": draws_abc.tolist()}}
    curve = GradeCurve(grade=g, f=quad_form(abc, g), draws=quad_form(draws_abc, g), meta=meta)
    past = GRID[np.abs(GRID) > 20]
    assert np.array_equal(curve(past), quad_form(abc, past))
    assert np.array_equal(curve.draws_at(past), quad_form(draws_abc, past))
    assert np.array_equal(curve.draws_at(GRID)[:, np.abs(GRID) <= 20], [np.interp(GRID[np.abs(GRID) <= 20], g, d)
                                                                        for d in curve.draws])  # fmt: skip


@pytest.mark.parametrize("which", ["imported", "fitted", "minetti", "garmin"])
def test_the_route_finders_table_is_the_curve_and_the_as_searched_plan_reads_it_alike(tmp_path, which, monkeypatch):
    vcore = pytest.importorskip("vertmaxxer.core")
    g = np.arange(-25.0, 31.0)
    abc = np.array([3.5, 14.0, 12.0])
    rng = np.random.default_rng(6)
    draws_abc = abc * (1 + 0.05 * rng.standard_normal((8, 3)))
    curve = {
        "imported": GradeCurve(grade=g, f=quad_form(abc, g) * (1 + 0.01 * np.cos(g))),
        "fitted": GradeCurve(grade=g, f=quad_form(abc, g), draws=quad_form(draws_abc, g),
                             meta={"form": {"a": 3.5, "b": 14.0, "c": 12.0, "floor": 0.1,
                                            "draws": draws_abc.tolist()}}),
    }.get(which) or GradeCurve.load(which)  # fmt: skip
    no_strava(monkeypatch)
    table = for_search(curve)
    assert table.grade[0] == -60 and table.grade[-1] == 60 and set(curve.grade) <= set(table.grade)
    assert np.array_equal(table.f, curve(table.grade)) and table.support == curve.support
    path = tmp_path / "t.dat"
    table.save(path)
    monkeypatch.undo()
    G, F = vcore.gap_table(str(path))
    assert np.array_equal(G, table.grade) and np.array_equal(F, table.f)  # nothing of Strava's added
    assert np.array_equal(table(GRID), vcore.gap_factor(GRID, (G, F)))
    if curve.draws is not None:
        assert np.array_equal(table.draws, curve.draws_at(table.grade))
        for k, d in enumerate(table.draws_at(GRID)):
            assert np.array_equal(d, vcore.gap_factor(GRID, (G, table.draws[k])))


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
        inside = GRID[(GRID >= curve.grade[0]) & (GRID <= curve.grade[-1])]
        assert np.array_equal(curve(inside), vcore.gap_factor(inside, vcore.gap_table(path))), path.name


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
    x = GRID[(GRID >= g[0]) & (GRID <= g[-1])]
    assert np.array_equal(back(x), vcore.gap_factor(x, vcore.gap_table(path)))

    bare = tmp_path / "bare.dat"
    GradeCurve(grade=g, f=f).save(bare)
    b = GradeCurve.load(bare)
    assert b.sd is None and b.minutes is None and b.draws is None and b.meta == {}


def test_builtin_save_round_trip(tmp_path):
    strava = GradeCurve.load("strava")
    strava.save(tmp_path / "strava.dat")
    back = GradeCurve.load(tmp_path / "strava.dat")
    inside = GRID[(GRID >= strava.grade[0]) & (GRID <= strava.grade[-1])]
    assert np.array_equal(back(inside), strava(inside))  # past them, a table carries on by its own form


def test_bad_tables_raise(tmp_path):
    with pytest.raises(ValueError, match="at least two distinct grades"):
        GradeCurve.load(_table(tmp_path / "one.dat", [1.0, 1.0], [1.0, 1.1]))
    with pytest.raises(ValueError, match="factors above 0"):
        GradeCurve.load(_table(tmp_path / "neg.dat", [0.0, 1.0], [1.0, -1.0]))
    with pytest.raises(ValueError, match="unknown built-in"):
        builtin("nope")


def test_garmin_tail_rises_to_its_cap_then_holds():
    from mikes_app.core.curves import GARMIN_CAP, GARMIN_F, GARMIN_TAIL_SLOPE

    c = GradeCurve.load("garmin")
    assert c(14.0) == pytest.approx(GARMIN_F[-1])
    assert c(20.0) == pytest.approx(GARMIN_F[-1] + 6 * GARMIN_TAIL_SLOPE)
    assert c(GARMIN_CAP) == c(30.0) == c(60.0)
    assert c(-30.0) == pytest.approx(GARMIN_F[0] - 6 * (GARMIN_F[1] - GARMIN_F[0]))  # downhill: the end segment
