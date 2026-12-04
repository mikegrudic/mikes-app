import json
import math

import numpy as np

from mikes_app.server import fmt
from mikes_app.server.jsonutil import dumps, to_jsonable


def test_distance_and_elevation():
    assert fmt.distance(18.56 * 1609.344, "imperial") == "18.56 mi"
    assert fmt.distance(29871.2, "metric") == "29.87 km"
    assert fmt.elevation(8123 * 0.3048, "imperial") == "8,123 ft"
    assert fmt.elevation(2476.4, "metric") == "2,476 m"
    assert fmt.distance(math.nan, "metric") == fmt.MISSING


def test_duration_and_pace():
    assert fmt.duration(1 * 3600 + 42 * 60 + 10) == "1:42:10"
    assert fmt.duration(42 * 60 + 9.6) == "42:10"
    assert fmt.duration(59.6) == "1:00"
    assert fmt.duration(3600 + 42 * 60 + 40, seconds=False) == "1:43"
    assert fmt.pace(552 / 1609.344, "imperial") == "9:12 /mi"
    assert fmt.pace(343 / 1000, "metric") == "5:43 /km"
    assert fmt.pace(59.7 / 1000, "metric") == "1:00 /km"


def test_intervals():
    assert fmt.duration_interval(6130, 1 * 3600 + 39 * 60, 1 * 3600 + 46 * 60) == "1:42:10 (1:39–1:46)"
    assert fmt.duration_interval(600, 590, 615) == "10:00 (9:50–10:15)"
    assert fmt.duration_interval(600, math.nan, math.nan) == "10:00"
    mi = 1609.344
    assert fmt.pace_interval(552 / mi, 541 / mi, 565 / mi, "imperial") == "9:12 /mi (9:01–9:25)"


def test_jsonutil():
    obj = {
        "a": np.array([1.0, np.nan, np.inf]),
        "b": np.float32(2.5),
        "c": np.int64(3),
        "d": [math.nan, (1, np.bool_(True))],
        "e": np.arange(3),
        "f": np.array([[1.0, np.nan]]),
    }
    assert to_jsonable(obj) == {
        "a": [1.0, None, None],
        "b": 2.5,
        "c": 3,
        "d": [None, [1, True]],
        "e": [0, 1, 2],
        "f": [[1.0, None]],
    }
    assert json.loads(dumps(obj))["a"] == [1.0, None, None]
