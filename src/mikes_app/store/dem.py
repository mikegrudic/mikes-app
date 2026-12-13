"""Elevation at points from vertmaxxer's DEM, the one route search and spurify use: with its ``dem="auto"``, USGS
3DEP in the US and AWS terrain tiles elsewhere. Tiles are cached in vertmaxxer's cache directory."""

import numpy as np

CHUNK_DEG = 0.1  # a path is sampled in pieces this size, so a long route does not load the DEM over its whole box
PAD_DEG = 0.002  # around each piece, as vertmaxxer pads its networks


def elevation(lat, lon) -> np.ndarray:
    """Elevation in metres at each (lat, lon). Raises ValueError without vertmaxxer, when the DEM cannot be
    reached, or where it has no data."""
    try:
        from vertmaxxer import api, core
    except ImportError:
        raise ValueError("This file has no elevation, and filling it in needs the route finder (vertmaxxer), "
                         "which is not installed.") from None  # fmt: skip
    lat, lon = np.asarray(lat, dtype=float), np.asarray(lon, dtype=float)
    source = api._dem_for(list(zip(lat, lon)), "auto")
    out = np.empty(len(lat))
    try:
        for a, b in _pieces(lat, lon):
            la, lo = lat[a:b], lon[a:b]
            dem = core.DEM(source, la.min() - PAD_DEG, la.max() + PAD_DEG, lo.min() - PAD_DEG, lo.max() + PAD_DEG)
            out[a:b] = dem(la, lo)
    except (core.VertmaxxerError, OSError) as e:
        why = str(e).splitlines()[0] if str(e) else type(e).__name__
        raise ValueError(f"This file has no elevation, and the elevation service ({source}) could not be reached "
                         f"to fill it in: {why}. Try again later.") from None  # fmt: skip
    if not np.isfinite(out).all():
        raise ValueError(f"The elevation service ({source}) has no data along part of this route.")
    return out


def _pieces(lat, lon):
    """(start, stop) index ranges along the path, each within a CHUNK_DEG box."""
    a = 0
    lo_la = hi_la = lat[0]
    lo_lo = hi_lo = lon[0]
    for k in range(1, len(lat)):
        lo_la, hi_la = min(lo_la, lat[k]), max(hi_la, lat[k])
        lo_lo, hi_lo = min(lo_lo, lon[k]), max(hi_lo, lon[k])
        if hi_la - lo_la > CHUNK_DEG or hi_lo - lo_lo > CHUNK_DEG:
            yield a, k
            a = k
            lo_la = hi_la = lat[k]
            lo_lo = hi_lo = lon[k]
    yield a, len(lat)
