"""Thinning of per-point arrays for the browser.

Every number is computed on the full track. Only what is drawn is thinned: a map line or a chart gains nothing
from more points than pixels, and the map does not draw a single line of some tens of thousands of points at all.
"""

import numpy as np

MAX_POINTS = 8000


def thin_index(n: int):
    """Indices of at most MAX_POINTS points spread evenly over ``n``, both ends included; None if ``n`` is small."""
    if n <= MAX_POINTS:
        return None
    return np.unique(np.round(np.linspace(0, n - 1, MAX_POINTS)).astype(int))


def thin(arrays: dict, n: int) -> dict:
    """``arrays`` with every array of length ``n`` thinned alike; anything else passes through."""
    idx = thin_index(n)
    if idx is None:
        return arrays
    return {k: v[idx] if isinstance(v, np.ndarray) and v.shape[:1] == (n,) else v for k, v in arrays.items()}
