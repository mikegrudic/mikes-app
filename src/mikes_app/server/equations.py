"""The fitted model's equations for the Parameters view, as LaTeX, with each parameter's symbol, value, 68 %
interval, unit and colour; and the one colour each parameter has wherever the Data and Modeling tab shows it.

Built-in models only, or a model file that gives its own ``latex``: equation lines, aligned on ``&``, in which
``@name`` stands for parameter ``name`` (``@h`` for the baseline), e.g.
``[r"\\mathrm{HR}_{\\mathrm{eq}} &= @h + @k\\,v"]``.
"""

import re

import numpy as np
from hrmodel.models import CAD_REF

from mikes_app.server import fmt

# One colour per parameter name. Each reads as text on white (contrast 4.5:1 or more) and stands apart from black
# text; the nine are spread as far as such colours go under protanopia and deuteranopia. Runs and rides never share
# a view, so the rides' cadence terms and falling time constant take the grade terms' colours. The trail terms
# are lighter or darker shades of the road ones'; beta_tau, which scales tau, a lighter one of tau's.
PARAM_COLORS = {
    "h": "#907326",
    "k": "#0f64bf",
    "tau": "#602101",
    "d": "#0c02ac",
    "p_d": "#9b2f9d",
    "tau_w": "#34590d",
    "a": "#a82b40",
    "b": "#0f7f7b",
    "c": "#433a77",
    "a_t": "#cc3a52",
    "b_t": "#0b5b58",
    "c_t": "#5e51a7",
    "c_cad": "#a82b40",
    "c_cad2": "#0f7f7b",
    "tau_dn": "#433a77",
    "beta_tau": "#a84a12",
    "delta_t": "#6b551c",  # a darker shade of the baseline's, which it raises on trail
}
SPARE = list(dict.fromkeys(PARAM_COLORS.values()))  # for other models' parameters, in this order

SYMBOLS = {
    "h": "h",
    "k": "k",
    "tau": r"\tau",
    "d": "d",
    "p_d": r"p_{\mathrm{d}}",
    "tau_w": r"\tau_{\mathrm{w}}",
    "a": "a",
    "b": "b",
    "c": "c",
    "a_t": r"a_{\mathrm{t}}",
    "b_t": r"b_{\mathrm{t}}",
    "c_t": r"c_{\mathrm{t}}",
    "c_cad": r"c_{\mathrm{cad}}",
    "c_cad2": r"c_{\mathrm{cad2}}",
    "tau_dn": r"\tau_{\downarrow}",
    "beta_tau": r"\beta_{\tau}",
    "delta_t": r"\Delta_{\mathrm{t}}",
}
UNITS = {
    "run_gap": {"k": "bpm per m/s", "tau": "s", "d": "bpm per m", "p_d": "m/s", "tau_w": "s",
                "a": "", "b": "", "c": "", "beta_tau": "per 10 bpm"},
    "run_gap_surfaces": {"k": "bpm per m/s", "tau": "s", "d": "bpm per m", "p_d": "m/s", "tau_w": "s",
                         "a": "", "b": "", "c": "", "a_t": "", "b_t": "", "c_t": "", "beta_tau": "per 10 bpm",
                         "delta_t": "bpm"},
    "ride_power": {"k": "bpm per 100 W", "tau": "s", "d": "bpm per 100 J", "p_d": "× 100 W", "tau_w": "s",
                   "c_cad": "W per rpm", "c_cad2": "W per rpm²", "tau_dn": "s", "beta_tau": "per 10 bpm"},
}  # fmt: skip
WHERE = {
    "run_gap": "Model units: speed v in m/s, grade g as a fraction (5 % = 0.05), so P is in m/s and W (P × s) in m. "
    "The plots show pace instead.",
    "run_gap_surfaces": "Model units: speed v in m/s, grade g as a fraction (5 % = 0.05), so P is in m/s and W "
    "(P × s) in m. The plots show pace instead. Road runs take the grade curve f, trail runs f_t; the rest is shared.",
    "ride_power": "Model units: power in W, cadence cad in rpm, so P is in units of 100 W and W (P × s) in units of "
    "100 J.",
}


STEEP_LABEL = "Linear on steep grades"  # the Fit form's name for hrmodel's grade form "quad_linear"
STEEP_Q = r"\begin{cases} g^2 & |g| < 0.25 \\ 0.5\,|g| - 0.0625 & |g| \ge 0.25 \end{cases}"  # in place of g^2
STEEP_NOTE = (
    "Linear on steep grades: the grade factor is the quadratic up to ±25 % and its tangent line beyond. "
    "Past ±25 % it rises by a + 0.5 b per unit of grade uphill and by 0.5 c − a per unit of descent, "
    "instead of ever faster. b and c are its curvature on the flat, as without the option."
)

DELTA_NOTE = (
    "Δ_t raises the equilibrium on trail. [trail] is 1 where the map labels put the run on trail (on a trail "
    "run, also where the map shows no way) and 0 on road, so a trail run's road stretches take the road curve "
    "f and no Δ_t."
)
TAU_HR_NOTE = ("τ is the fast time constant at 145 bpm, β_τ its change per 10 bpm on a log scale: τ(HR) = τ · "
               "exp(β_τ (HR − 145) / 10), for rising and falling heart rate alike, with HR the modeled heart rate.")

# Parameters listed next to their kin rather than in the model's stored order, in this order
NEXT_TO = {"tau_dn": "tau", "beta_tau": "tau"}


def display_order(names) -> list[int]:
    """Indices into ``names`` in display order: each NEXT_TO name right after its kin, the rest as stored."""
    names = list(names)
    moved = {n for n in NEXT_TO if n in names and NEXT_TO[n] in names}
    out = []
    for j, n in enumerate(names):
        if n in moved:
            continue
        out.append(j)
        out += [names.index(m) for m in NEXT_TO if m in moved and NEXT_TO[m] == n]
    return out


def param_colors(names) -> dict:
    """{name: colour} for the baseline h and a fit's parameters: a built-in name's own colour, any other the next
    colour no other parameter of the fit has; none once the nine run out."""
    names = ("h", *names)
    out = {}
    for n in names:
        if n in PARAM_COLORS and PARAM_COLORS[n] not in out.values():
            out[n] = PARAM_COLORS[n]
    spare = iter([c for c in SPARE if c not in out.values()])
    for n in names:
        if n not in out and (c := next(spare, None)):
            out[n] = c
    return {n: out[n] for n in names if n in out}


def symbol(name: str) -> str:
    """A parameter's symbol in LaTeX, uncoloured."""
    return SYMBOLS.get(name) or r"\mathit{" + re.sub(r"[^A-Za-z0-9_]", "", name).replace("_", r"\_") + "}"


def colored(name: str, colors: dict) -> str:
    """A parameter's symbol in its colour, tagged with its name (``data-param`` in the rendered HTML)."""
    s, c = symbol(name), colors.get(name)
    return rf"\htmlData{{param={name}}}{{\textcolor{{{c}}}{{{s}}}}}" if c else s


def number(v) -> str:
    """Three significant figures, whole numbers from 100 up: ``12.0``, ``0.0213``, ``612``."""
    if v is None or not np.isfinite(v):
        return fmt.MISSING
    if v == 0:
        return "0"
    if abs(v) >= 100:
        return f"{v:.0f}"
    s = f"{v:#.3g}"
    return f"{v:.2g}" if "e" in s else s.rstrip(".")


def _builtin(name: str, opts: dict, held: dict) -> str:
    """hrmodel's run_gap, run_gap_surfaces or ride_power equations as the fit used them, aligned on "=", with
    ``@name`` for each parameter. A parameter held at 0 drops its term."""
    slow = held.get("d") != 0.0
    relax = r"(\mathrm{HR}_{\mathrm{eq}} - \mathrm{HR})\,/\,"
    rate = relax + "@tau"
    if opts.get("tau_hr"):  # one time constant, a function of HR, both ways
        rate = (relax + r"\tau(\mathrm{HR}),\quad \tau(\mathrm{HR}) = @tau\,"
                r"\exp[@beta_tau\,(\mathrm{HR} - 145\ \mathrm{bpm})\,/\,10\ \mathrm{bpm}]")  # fmt: skip
    elif opts.get("slow_fall"):  # rides: HR falls with its own time constant
        eq = r"\mathrm{HR}_{\mathrm{eq}}"
        rate = (rf"\begin{{cases}} {relax}@tau & \mathrm{{HR}} \le {eq} \\"
                rf" {relax}@tau_dn & \mathrm{{HR}} > {eq} \end{{cases}}")  # fmt: skip
    lines = [
        r"\mathrm{d}\mathrm{HR}/\mathrm{d}t &= " + rate,
        r"\mathrm{HR}_{\mathrm{eq}} &= @h"
        + (r" + @delta_t\,[\text{trail}]" if opts.get("trail_delta") else "")
        + r" + @k\,P"
        + (r" + @d\,W" if slow else ""),
    ]
    if slow:
        # With no threshold the clip acts only where a ride's cadence term takes P below zero.
        if held.get("p_d") != 0.0:
            drive = r"\max(0,\ P - @p_d)"
        elif name == "ride_power" and opts.get("cad_form") is not None:
            drive = r"\max(0,\ P)"
        else:
            drive = "P"
        lines.append(rf"\mathrm{{d}}W/\mathrm{{d}}t &= {drive} - W/@tau_w")
    if name in ("run_gap", "run_gap_surfaces"):
        steep = opts.get("grade_form", "quad") != "quad"
        q = r"\,q(g)" if steep else r"\,g^2"

        def curve(f, a, b, c):
            return (rf"{f}(g) &= \begin{{cases}} \max(0.1,\ 1 + {a}\,g + {b}{q}) & g \ge 0 \\"
                    rf" \max(0.1,\ 1 + {a}\,g + {c}{q}) & g < 0 \end{{cases}}")  # fmt: skip

        if name == "run_gap":
            lines += [r"P &= v\,f(g)", curve("f", "@a", "@b", "@c")]
        else:
            ft = r"f_{\mathrm{t}}"
            lines += [
                rf"P &= \begin{{cases}} v\,f(g) & \text{{road}} \\ v\,{ft}(g) & \text{{trail}} \end{{cases}}",
                curve("f", "@a", "@b", "@c"),
                curve(ft, "@a_t", "@b_t", "@c_t"),
            ]
        if steep:
            lines.append(r"q(g) &= " + STEEP_Q)
        return r"\begin{aligned}" + r" \\ ".join(lines) + r"\end{aligned}"
    ref = f"{CAD_REF:g}"
    form = opts.get("cad_form")
    if form is None:
        lines.append(r"P &= \text{power}\,/\,100\ \mathrm{W}")
    else:
        lines.append(r"P &= (\text{power} + C)\,/\,100\ \mathrm{W}")
        x = rf"(\text{{cad}} - {ref})"
        lines.append(r"C &= " + {
            "linear": rf"@c_cad\,{x}",
            "quad": rf"@c_cad\,{x} + @c_cad2\,{x}^2",
            "cubic": rf"@c_cad\,({ref}/3)\,[(\text{{cad}}/{ref})^3 - 1]",
        }[form])  # fmt: skip
    return r"\begin{aligned}" + r" \\ ".join(lines) + r"\end{aligned}"


def _substitute(tex: str, names, colors: dict) -> str:
    """``@name`` -> the coloured symbol, for the baseline and the fit's parameters; anything else is left."""
    known = {"h", *names}
    return re.sub(r"@(\w+)", lambda m: colored(m[1], colors) if m[1] in known else m[0], tex)


def equations(fit, model, lo, hi, h_band, units: str, colors: dict, label_unit) -> dict | None:
    """The Equations panel of a fit, or None when its model has no equations: ``latex`` (one aligned block),
    ``params`` (the baseline, then each parameter: name, symbol, tex (the coloured symbol), label, tip, value,
    value_str, interval_str, unit, color, held, note), ``notes`` and ``interval`` (the interval's heading, None
    without one). ``lo``/``hi`` are the 68 % interval of each parameter (None without one), ``h_band`` that of the
    typical baseline; ``label_unit(name)`` gives a parameter's label and, for a model file, its unit."""
    builtin = fit.model_name in UNITS
    own = getattr(model, "latex", None)
    if not builtin and not (isinstance(own, (list, tuple)) and all(isinstance(x, str) for x in own) and own):
        return None
    held = {n: float(v) for n, v in zip(fit.names, fit.theta) if n not in fit.free}
    slow_off = builtin and held.get("d") == 0.0
    if builtin:
        tex = _builtin(fit.model_name, fit.model_options, held)
    else:
        tex = r"\begin{aligned}" + r" \\ ".join(own) + r"\end{aligned}"
    units_of = UNITS.get(fit.model_name, {})

    def row(name, value, value_str, interval, unit, held_note=None):
        label = "Baseline, typical" if name == "h" else label_unit(name)[0]
        more = f" ({interval})" if interval else f" ({held_note})" if held_note else ""
        return {
            "name": name,
            "symbol": symbol(name),
            "tex": colored(name, colors),
            "label": label,
            "tip": f"{name}: {label}, {value_str}{more}" + (f" {unit}" if unit else ""),
            "value": value,
            "value_str": value_str,
            "interval_str": interval,
            "unit": unit,
            "color": colors.get(name),
            "held": held_note is not None,
            "note": held_note or "",
        }

    def bpm(v):
        return f"{v:.1f}"

    hb = h_band if h_band is not None and np.all(np.isfinite(h_band)) else None
    rows = [row("h", fit.h_typ, bpm(fit.h_typ), f"{bpm(hb[0])} – {bpm(hb[1])}" if hb is not None else "", "bpm")]
    for j in display_order(fit.names):
        n = fit.names[j]
        unit = units_of.get(n, "") if builtin else label_unit(n)[1]
        v = float(fit.theta[j])
        if n not in held:
            if n == "p_d" and fit.model_name in ("run_gap", "run_gap_surfaces") and v > 0:
                unit += f" ({fmt.pace(1 / v, units)})"
            elif n == "p_d" and fit.model_name == "ride_power":
                unit += f" ({100 * v:.0f} W)"
            rows.append(row(n, v, number(v), f"{number(lo[j])} – {number(hi[j])}" if lo is not None else "", unit))
        elif slow_off and n in ("p_d", "tau_w"):
            rows.append(row(n, v, fmt.MISSING, "", unit, "not identified"))
        else:
            rows.append(row(n, v, number(v), "", unit, "held"))
    hs = [float(np.mean(h)) for h in fit.h]
    n_seg = sum(len(h) for h in fit.h)
    per = "session" if n_seg == len(hs) else "hour of each session"
    notes = [
        (
            f"h: one baseline per {per}, {n_seg} in all ({bpm(min(hs))} to {bpm(max(hs))} bpm by session). Listed is "
            "the typical one, their weighted median, which the derived quantities and the response use. Trends "
            "plots them all, with their trend."
            + (
                " Trail runs' baselines run higher. The derived quantities are given on road at the road runs' "
                "typical baseline, and on trail at the trail offset above it; the offset measures each trail run "
                "against the road trend at its date."
                if fit.model_name == "run_gap_surfaces"
                else ""
            )
        )
    ]
    why = {}
    if builtin:
        form = fit.model_options.get("cad_form")
        notes.insert(
            0,
            WHERE[fit.model_name] + (" C is 0 while coasting." if form else ""),
        )
        if fit.model_options.get("grade_form", "quad") != "quad":
            notes.insert(1, STEEP_NOTE)
        if fit.model_options.get("trail_delta"):
            notes.insert(1, DELTA_NOTE)
        if fit.model_options.get("tau_hr"):
            notes.insert(1, TAU_HR_NOTE + (" It replaces τ↓, a time constant of its own for falling heart rate."
                                           if fit.model_name == "ride_power" else ""))  # fmt: skip
        why = {"d": "slow stage off" if slow_off else "", "p_d": "no threshold", "c_cad": "no cadence term",
               "c_cad2": f"not in the {form} cadence term" if form else "no cadence term"}  # fmt: skip
    held_str = [f"{symbol_text(n)} = {number(v)}" + (f" ({why[n]})" if why.get(n) else "") for n, v in held.items()
                if not (slow_off and n in ("p_d", "tau_w"))]  # fmt: skip
    if slow_off:
        held_str.append("p_d and τ_w then have no effect and are not identified")
    if held_str:
        notes.append("Held, not fitted: " + "; ".join(held_str) + ".")
    return {"latex": _substitute(tex, fit.names, colors), "params": rows, "notes": notes,
            "interval": "68 %" if lo is not None else None}  # fmt: skip


def symbol_text(name: str) -> str:
    """A parameter's symbol in plain text, for notes: ``τ_w``."""
    return {"tau": "τ", "tau_w": "τ_w", "tau_dn": "τ↓", "beta_tau": "β_τ", "delta_t": "Δ_t"}.get(name, name)
