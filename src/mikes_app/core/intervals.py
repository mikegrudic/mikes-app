"""Intervals on quantities computed from a fit's parameters (the derived quantities, the steady-state response),
over the fit's ensemble.

A bootstrap's draws are refits, so a quantity's percentiles over them are its interval. A jackknife's draws (by
session, or by block within one session) are Gaussian about the estimate (the linearized delete-one covariance),
clipped to the parameter bounds. Pushed
through a quantity that is curved over their spread, their percentiles need not contain the estimate: the slow
stage's d * tau_w * (P - p_d), with d and p_d poorly determined and correlated, falls away from the estimate on both
sides, while refits on the same sessions stay centred on it. So a jackknife's interval is the delta method on its
covariance: the estimate +- z * SE, SE the sd over the draws of the quantity's linearized change.

A joint road + trail fit whose ensemble carries both surfaces' typical baselines reports its derived quantities
per surface (``model.surface_derived``): the two baselines then go through the same machinery as parameters. Given
the time-matched trail offset (``core.offset``), trail's baseline is road's plus the offset, under each draw road's
plus a bootstrap replicate of it, and the offset's own interval is its bootstrap's.
"""

import dataclasses

import numpy as np

Z = {68: 1.0, 95: 1.959964}
STEP = 1e-4  # central-difference step, as a fraction of each coordinate's sd over the draws
BANDS_VERSION = 2  # of the derived bands a rolling fit stores: 1 the draws' percentiles, 2 these


def supported(ens, level: int) -> bool:
    """Whether the ensemble has the draws a level needs (``Ensemble.band``'s rule, for either method)."""
    try:
        ens.band(np.zeros((len(ens.draws), 1)), level / 100)
        return True
    except ValueError:
        return False


def intervals(ens, q, levels=(68, 95)):
    """(sd, {level: (lo, hi)}) of ``q(theta, h_typ) -> 1-D array`` over ``ens``, for the levels it supports.

    Bootstrap: the sd and percentiles of q over the draws. Jackknife: q at the estimate +- Z[level] * sd, sd that
    of grad q . (x_k - x_hat) over the draws, x = (theta, h_typ). Central differences, each coordinate's step
    STEP times its sd over the draws; a coordinate the draws leave in place (held, or at a bound) adds nothing.
    Draws clipped to a bound are taken as they are."""
    levels = [lv for lv in levels if supported(ens, lv)]
    hs = ens.h_typ if ens.h_typ is not None else np.full(len(ens.draws), ens.h_typ_hat)
    if not ens.method.endswith("jackknife"):
        S = np.array([np.atleast_1d(np.asarray(q(th, h), float)) for th, h in zip(ens.draws, hs)])
        sd = np.array([S[:, i].std() for i in range(S.shape[1])])
        return sd, {lv: tuple(ens.band(S, lv / 100)) for lv in levels}

    def qx(x):
        return np.atleast_1d(np.asarray(q(x[:-1], x[-1]), float))

    x0 = np.r_[np.asarray(ens.theta_hat, float), float(ens.h_typ_hat)]
    dev = np.column_stack([ens.draws - ens.theta_hat, hs - ens.h_typ_hat])
    mid = qx(x0)
    lin = np.zeros((len(dev), len(mid)))
    for j, s in enumerate(dev.std(0)):
        if s > 0:
            e = np.zeros_like(x0)
            e[j] = STEP * s
            lin += np.outer(dev[:, j], (qx(x0 + e) - qx(x0 - e)) / (2 * e[j]))
    sd = lin.std(0)
    return sd, {lv: (mid - Z[lv] * sd, mid + Z[lv] * sd) for lv in levels}


def by_surface(model, ens) -> bool:
    """Whether the derived quantities are per surface: a joint model, both surfaces' typical baselines in ens."""
    return hasattr(model, "surface_derived") and set(getattr(ens, "h_typ_by", None) or {}) >= {"road", "trail"}


def _baselines(ens, offset=None):
    """(road, trail) typical baselines and their draws: trail's road's plus the offset, when given."""
    by, hat = ens.h_typ_by, ens.h_typ_by_hat
    if offset is None:
        return (hat["road"], by["road"]), (hat["trail"], by["trail"])
    n = len(offset.draws)
    d = offset.draws[np.arange(len(by["road"])) % n] if n else offset.value  # no draws: only the value is used
    return (hat["road"], by["road"]), (hat["road"] + offset.value, by["road"] + d)


def derived_values(model, ens, own: dict, offset=None) -> dict:
    """The derived quantities as reported: per surface (``by_surface``) at road's typical baseline and trail's,
    else the fit's ``own``."""
    if ens is None or not by_surface(model, ens):
        return own
    (road, _), (trail, _) = _baselines(ens, offset)
    return {k: float(v) for k, v in model.surface_derived(ens.theta_hat, road, trail).items()}


def _with_surfaces(ens, offset=None):
    """ens with the two typical baselines appended to theta, without draws that lack one (a bootstrap replicate
    that drew no session of a surface)."""
    (rh, rd), (th, td) = _baselines(ens, offset)
    ok = np.isfinite(rd) & np.isfinite(td)
    return dataclasses.replace(
        ens,
        theta_hat=np.r_[ens.theta_hat, rh, th],
        draws=np.column_stack([ens.draws, rd, td])[ok],
        h_typ=None if ens.h_typ is None else np.asarray(ens.h_typ)[ok],
    )


def derived_intervals(model, ens, levels=(68, 95), offset=None) -> dict:
    """``intervals`` of each quantity ``derived_values`` reports: {name: (sd, {level: (lo, hi)})}, as floats."""
    if by_surface(model, ens):
        ens = _with_surfaces(ens, offset)

        def der(th, h):
            return model.surface_derived(th[:-2], th[-2], th[-1])
    else:
        der = model.derived
        offset = None
    keys = list(der(ens.theta_hat, ens.h_typ_hat))
    sd, b = intervals(ens, lambda th, h: [der(th, h)[k] for k in keys], levels)
    out = {
        k: (float(sd[i]), {lv: (float(lo[i]), float(hi[i])) for lv, (lo, hi) in b.items()}) for i, k in enumerate(keys)
    }
    if offset is not None and "trail_offset" in out:
        out["trail_offset"] = (float(offset.draws.std()), {lv: offset.interval(lv) for lv in b})
    return out
