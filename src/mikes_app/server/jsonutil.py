"""JSON for numpy data: arrays become lists, numpy scalars become Python numbers, NaN and inf become null."""

import json
import math

import numpy as np
from starlette.responses import JSONResponse


def to_jsonable(obj):
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, np.ndarray):
        if obj.dtype.kind == "f":
            bad = ~np.isfinite(obj)
            if bad.any():
                obj = obj.astype(object)
                obj[bad] = None
        elif obj.dtype.kind == "O":
            return [to_jsonable(v) for v in obj.tolist()]
        return obj.tolist()
    if isinstance(obj, np.generic):
        obj = obj.item()
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def dumps(obj, **kw) -> str:
    return json.dumps(to_jsonable(obj), allow_nan=False, **kw)


class NumpyJSONResponse(JSONResponse):
    """JSON response that accepts numpy arrays and scalars and sends NaN as null.

    Endpoints returning arrays should return ``NumpyJSONResponse(obj)`` directly: FastAPI's own encoder, which
    runs on plain return values, rejects numpy arrays."""

    def render(self, content) -> bytes:
        return dumps(content, separators=(",", ":")).encode()
