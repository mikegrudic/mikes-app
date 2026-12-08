"""The Parameters view's Equations panel: the LaTeX and the parameter list of stored run and ride fits (each cadence
form, parameters held, the slow stage off, a model file's own LaTeX), and the one colour per parameter that every
view of a fit sends."""

import importlib.util
import json
import re
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from hrmodel.fit import Fit

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.jobs.kinds import rolling_fit
from mikes_app.server import fmt
from mikes_app.server.app import create_app
from mikes_app.server.equations import number
from mikes_app.store import fits as F
from mikes_app.store.profiles import create_profile, get_profile

_spec = importlib.util.spec_from_file_location("activity_fixtures", Path(__file__).with_name("test_activities_api.py"))
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

COLORS = {"h": "#907326", "k": "#0f64bf", "tau": "#602101", "d": "#0c02ac", "p_d": "#9b2f9d", "tau_w": "#34590d",
          "a": "#a82b40", "b": "#0f7f7b", "c": "#433a77", "c_cad": "#a82b40", "c_cad2": "#0f7f7b",
          "tau_dn": "#433a77"}  # fmt: skip
TEX = {"h": "h", "k": "k", "tau": r"\tau", "d": "d", "p_d": r"p_{\mathrm{d}}", "tau_w": r"\tau_{\mathrm{w}}", "a": "a",
       "b": "b", "c": "c", "c_cad": r"c_{\mathrm{cad}}", "c_cad2": r"c_{\mathrm{cad2}}",
       "tau_dn": r"\tau_{\downarrow}"}  # fmt: skip
RUN = ("k", "tau", "d", "p_d", "tau_w", "a", "b", "c")
RIDE = ("k", "tau", "d", "p_d", "tau_w", "c_cad", "c_cad2", "tau_dn")

HR = r"\mathrm{d}\mathrm{HR}/\mathrm{d}t &= (\mathrm{HR}_{\mathrm{eq}} - \mathrm{HR})\,/\,@tau"
# rides: the time constant while HR falls is tau_dn
HR_RIDE = (r"\mathrm{d}\mathrm{HR}/\mathrm{d}t &= \begin{cases} (\mathrm{HR}_{\mathrm{eq}} - \mathrm{HR})\,/\,@tau"
           r" & \mathrm{HR} \le \mathrm{HR}_{\mathrm{eq}} \\ (\mathrm{HR}_{\mathrm{eq}} - \mathrm{HR})\,/\,@tau_dn"
           r" & \mathrm{HR} > \mathrm{HR}_{\mathrm{eq}} \end{cases}")  # fmt: skip
GRADE = [
    r"P &= v\,f(g)",
    (
        r"f(g) &= \begin{cases} \max(0.1,\ 1 + @a\,g + @b\,g^2) & g \ge 0 \\"
        r" \max(0.1,\ 1 + @a\,g + @c\,g^2) & g < 0 \end{cases}"
    ),
]
CADENCE = {
    "linear": r"C &= @c_cad\,(\text{cad} - 80)",
    "quad": r"C &= @c_cad\,(\text{cad} - 80) + @c_cad2\,(\text{cad} - 80)^2",
    "cubic": r"C &= @c_cad\,(80/3)\,[(\text{cad}/80)^3 - 1]",
}


def tex(*lines):
    """The panel's aligned block with each @name of a parameter as its coloured, tagged symbol."""
    body = r"\begin{aligned}" + r" \\ ".join(lines) + r"\end{aligned}"
    sym = r"\htmlData{{param={0}}}{{\textcolor{{{1}}}{{{2}}}}}"
    return re.sub(r"@(\w+)", lambda m: sym.format(m[1], COLORS[m[1]], TEX[m[1]]) if m[1] in COLORS else m[0], body)


class Ctx:
    def __init__(self, root, params):
        self.data_root, self.pid, self.params = root, "me", params
        self.job_dir = root / "jobs-scratch"

    def emit(self, event):
        json.dumps(event, default=lambda x: x.tolist())

    def should_stop(self):
        return False

    def log(self, msg):
        pass


def run_fit(root, **params):
    p = {"n_boot": 0, "cv": False, "compare": False, "workers": 1, "window": {"kind": "single"}, **params}
    return fit_kind.run(Ctx(root, p))["fit_id"]


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    """Runs and rides with jackknife fits (200 draws: a 68 % interval): runs with the slow stage off and on, a ride
    in each cadence form (quadratic with the threshold freed), a 12-draw bootstrap (no interval) and a rolling fit."""
    root = tmp_path_factory.mktemp("equations")
    create_profile(root, "Me", pid="me")
    ids = fx.seed_runs(root, "me", 6)
    fx.A.add_files(
        root, "me", [(f"{60 + i}_ACTIVITY.fit", fx.synth_ride(i, fx.T0 + timedelta(days=i))) for i in range(4)]
    )
    rides = ["60", "61", "62", "63"]
    fits = {
        "run_off": run_fit(root, ids=ids[:4], slow=False),
        "run_on": run_fit(root, ids=ids[:4], slow=True),
        "run_no_threshold": run_fit(root, ids=ids[:4], slow=True, fit_p_d=False),
        "boot12": run_fit(root, ids=ids[:4], slow=False, n_boot=12),
        **{
            f"ride_{f}": run_fit(root, sport="ride", ids=rides, slow=True, cad_form=f, threshold=f == "quad")
            for f in ("linear", "quad", "cubic", "none")
        },
    }
    p = {"slow": False, "window": {"kind": "boxcar", "days": 6, "until": "2026-09-12"},
         "grid": {"from": "2026-09-06", "step_days": 3}}  # fmt: skip
    fits["rolling"] = rolling_fit.run(Ctx(root, p))["fit_id"]
    return root, ids, fits


@pytest.fixture(scope="module")
def client(seeded):
    with TestClient(create_app(seeded[0])) as c:
        yield c


def stored(root, fid):
    return Fit.load(F.fit_dir(root, "me", fid))


def shown(names):
    """The display order: tau_dn right after tau, the rest as stored."""
    out = [n for n in names if n != "tau_dn"]
    if "tau_dn" in names:
        out.insert(out.index("tau") + 1, "tau_dn")
    return out


def check_list(e, fit, units, held=(), unidentified=()):
    """The parameter list against the stored fit: baseline first, then every parameter with its value, its 68 %
    interval from the ensemble (none when held), its unit and its colour."""
    ens = fit.ensemble
    lo, hi = ens.band(ens.draws, 0.68)
    assert [p["name"] for p in e["params"]] == ["h", *shown(fit.names)]
    h = e["params"][0]
    hlo, hhi = ens.band(ens.h_typ, 0.68)
    assert (h["value_str"], h["interval_str"], h["unit"]) == (f"{fit.h_typ:.1f}", f"{hlo:.1f} – {hhi:.1f}", "bpm")
    assert e["interval"] == "68 %"
    for p in e["params"]:
        assert p["color"] == COLORS[p["name"]] and p["symbol"] == TEX[p["name"]]
        assert p["tex"] == rf"\htmlData{{param={p['name']}}}{{\textcolor{{{COLORS[p['name']]}}}{{{TEX[p['name']]}}}}}"
    by_name = {p["name"]: p for p in e["params"]}
    for j, n in enumerate(fit.names):
        p = by_name[n]
        assert p["unit"].startswith(units[n]), (n, p["unit"])
        if n in unidentified:
            assert (p["value_str"], p["interval_str"], p["held"], p["note"]) == (
                fmt.MISSING,
                "",
                True,
                "not identified",
            )
        elif n in held:
            assert (p["value_str"], p["interval_str"], p["held"], p["note"]) == (number(fit.theta[j]), "", True, "held")
        else:
            assert p["value_str"] == number(fit.theta[j]) and not p["held"]
            assert p["interval_str"] == f"{number(lo[j])} – {number(hi[j])}"


RUN_UNITS = {"k": "bpm per m/s", "tau": "s", "d": "bpm per m", "p_d": "m/s", "tau_w": "s", "a": "", "b": "", "c": ""}
RIDE_UNITS = {"k": "bpm per 100 W", "tau": "s", "d": "bpm per 100 J", "p_d": "× 100 W", "tau_w": "s",
              "c_cad": "W per rpm", "c_cad2": "W per rpm²", "tau_dn": "s"}  # fmt: skip


def test_run_with_the_slow_stage_off(client, seeded):
    root, _, fits = seeded
    e = client.get(f"/api/p/me/fits/{fits['run_off']}").json()["equations"]
    assert e["latex"] == tex(HR, r"\mathrm{HR}_{\mathrm{eq}} &= @h + @k\,P", *GRADE)
    fit = stored(root, fits["run_off"])
    assert fit.names == RUN and set(fit.free) == {"k", "tau", "a", "b", "c"}
    check_list(e, fit, RUN_UNITS, held=("d",), unidentified=("p_d", "tau_w"))
    assert e["params"][3]["value_str"] == "0"  # d
    assert e["notes"][0].startswith("Model units: speed v in m/s")
    assert "h: one baseline per session, 4 in all" in e["notes"][1]
    assert (
        e["notes"][2]
        == "Held, not fitted: d = 0 (slow stage off); p_d and τ_w then have no effect and are not identified."
    )


def test_run_with_the_slow_stage_on(client, seeded):
    root, _, fits = seeded
    e = client.get(f"/api/p/me/fits/{fits['run_on']}").json()["equations"]
    assert e["latex"] == tex(HR, r"\mathrm{HR}_{\mathrm{eq}} &= @h + @k\,P + @d\,W",
                             r"\mathrm{d}W/\mathrm{d}t &= \max(0,\ P - @p_d) - W/@tau_w", *GRADE)  # fmt: skip
    fit = stored(root, fits["run_on"])
    check_list(e, fit, RUN_UNITS)
    # the threshold speed also as the pace the app shows, in the profile's units
    v = fit.theta[fit.names.index("p_d")]
    assert e["params"][4]["unit"] == f"m/s ({fmt.pace(1 / v, get_profile(root, 'me')['units'])})"
    assert len(e["notes"]) == 2  # nothing held


def test_run_without_a_threshold_has_no_clip(client, seeded):
    """A run's effort is never negative, so with p_d held at 0 the slow stage is driven by P itself."""
    root, _, fits = seeded
    e = client.get(f"/api/p/me/fits/{fits['run_no_threshold']}").json()["equations"]
    assert e["latex"] == tex(HR, r"\mathrm{HR}_{\mathrm{eq}} &= @h + @k\,P + @d\,W",
                             r"\mathrm{d}W/\mathrm{d}t &= P - W/@tau_w", *GRADE)  # fmt: skip
    fit = stored(root, fits["run_no_threshold"])
    assert "p_d" not in fit.free and fit.theta[fit.names.index("p_d")] == 0.0


@pytest.mark.parametrize("form", ["linear", "quad", "cubic", "none"])
def test_ride_in_each_cadence_form(client, seeded, form):
    root, _, fits = seeded
    e = client.get(f"/api/p/me/fits/{fits[f'ride_{form}']}").json()["equations"]
    threshold = form == "quad"
    effort = (r"P &= \text{power}\,/\,100\ \mathrm{W}",) if form == "none" else (
        r"P &= (\text{power} + C)\,/\,100\ \mathrm{W}", CADENCE[form])  # fmt: skip
    # the clip stays while something can take P below it: the threshold, or with none the cadence term
    drive = r"\max(0,\ P - @p_d)" if threshold else "P" if form == "none" else r"\max(0,\ P)"
    assert e["latex"] == tex(HR_RIDE, r"\mathrm{HR}_{\mathrm{eq}} &= @h + @k\,P + @d\,W",
                             rf"\mathrm{{d}}W/\mathrm{{d}}t &= {drive} - W/@tau_w", *effort)  # fmt: skip
    fit = stored(root, fits[f"ride_{form}"])
    held = {"linear": ("p_d", "c_cad2"), "quad": (), "cubic": ("p_d", "c_cad2"), "none": ("p_d", "c_cad", "c_cad2")}
    assert fit.names == RIDE and set(fit.free) == set(RIDE) - set(held[form])
    check_list(e, fit, RIDE_UNITS, held=held[form])
    assert [p["name"] for p in e["params"]][1:4] == ["k", "tau", "tau_dn"]  # the falling one beside tau
    table = client.get(f"/api/p/me/fits/{fits[f'ride_{form}']}").json()["params"]
    assert [p["name"] for p in table][:3] == ["k", "tau", "tau_dn"]  # likewise in the Parameters table
    if threshold:
        assert next(p for p in e["params"] if p["name"] == "p_d")["unit"] == f"× 100 W ({100 * fit.theta[3]:.0f} W)"
    assert e["notes"][0].endswith("C is 0 while coasting.") == (form != "none")
    why = {"linear": "p_d = 0 (no threshold); c_cad2 = 0 (not in the linear cadence term)",
           "cubic": "p_d = 0 (no threshold); c_cad2 = 0 (not in the cubic cadence term)",
           "none": "p_d = 0 (no threshold); c_cad = 0 (no cadence term); c_cad2 = 0 (no cadence term)"}  # fmt: skip
    assert (e["notes"][-1] == f"Held, not fitted: {why[form]}.") if held[form] else len(e["notes"]) == 2


def test_no_interval_from_a_small_ensemble(client, seeded):
    e = client.get(f"/api/p/me/fits/{seeded[2]['boot12']}").json()["equations"]
    assert e["interval"] is None and all(p["interval_str"] == "" for p in e["params"])


def endpoints(client, fid, aid):
    """The colour mapping of every view of a fit that sends one."""
    base = f"/api/p/me/fits/{fid}"
    return {
        "summary": client.get(base).json()["colors"],
        "trends": client.get(f"{base}/trends").json()["colors"],
        "sessions": client.get(f"{base}/sessions").json()["colors"],
        "session": client.get(f"{base}/sessions/{aid}").json()["colors"],
        "calibration": client.get(f"{base}/calibration").json()["colors"],
    }


@pytest.mark.parametrize("key, names", [("run_on", RUN), ("ride_quad", RIDE), ("rolling", RUN)])
def test_one_colour_per_parameter_the_same_everywhere(client, seeded, key, names):
    _, ids, fits = seeded
    fid = fits[key]
    every = endpoints(client, fid, "60" if key.startswith("ride") else ids[0])
    colors = every["summary"]
    assert list(colors) == ["h", *names] and colors == {n: COLORS[n] for n in colors}
    assert len(set(colors.values())) == len(colors)  # distinct within a fit
    assert all(c == colors for c in every.values()), every
    s = client.get(f"/api/p/me/fits/{fid}").json()
    assert {p["name"]: p["color"] for p in s["params"]} == {n: colors[n] for n in names}
    assert {p["name"]: p["color"] for p in s["equations"]["params"]} == colors
    one = client.get(f"/api/p/me/fits/{fid}/sessions/{'60' if key.startswith('ride') else ids[0]}").json()
    assert next(r for r in one["numbers"] if r["label"].startswith("Baseline"))["color"] == colors["h"]
    r = client.get(f"/api/p/me/fits/{fid}/trends").json()["rolling"]
    if key == "rolling":
        assert {q["key"]: q["color"] for q in r["params"]} == {n: colors[n] for n in names}


USER_MODEL = """
from hrmodel.models import RunGapModel


class Mine(RunGapModel):
    def __init__(self):
        super().__init__()
        self.name = "mine"
{latex}

MODEL = Mine()
"""
LATEX = r"""    latex = [r"\mathrm{HR}_{\mathrm{eq}} &= @h + @k\,v\,f(g)", r"\tau_{\mathrm{lag}} &= @tau + @nope"]
    labels = {"tau": ("Lag", "s")}
"""


@pytest.mark.parametrize("with_latex", [True, False])
def test_a_model_file_has_a_panel_only_with_its_own_latex(tmp_path, with_latex):
    create_profile(tmp_path, "Me", pid="me")
    (tmp_path / "models").mkdir()
    (tmp_path / "models/mine.py").write_text(USER_MODEL.format(latex=LATEX if with_latex else ""))
    ids = fx.seed_runs(tmp_path, "me", 3)
    fid = run_fit(tmp_path, ids=ids, slow=False, model="mine.py")
    with TestClient(create_app(tmp_path)) as c:
        s = c.get(f"/api/p/me/fits/{fid}").json()
    assert s["colors"] == {n: COLORS[n] for n in ("h", *RUN)}  # the built-in names keep their colours
    if not with_latex:
        assert s["equations"] is None
        return
    e = s["equations"]
    # a name that is no parameter is left as written
    assert e["latex"] == tex(r"\mathrm{HR}_{\mathrm{eq}} &= @h + @k\,v\,f(g)", r"\tau_{\mathrm{lag}} &= @tau + @nope")
    assert "@nope" in e["latex"]
    tau = next(p for p in e["params"] if p["name"] == "tau")
    assert (tau["label"], tau["unit"]) == ("Lag", "s")
    assert not any(n.startswith("Model units") for n in e["notes"])
