from pathlib import Path

import numpy as np
import pytest

from mikes_app.core.gpx import Track, Waypoint, fill_zero_elevation, read_gpx, write_gpx

DATA = Path(__file__).parent.parent / "data"
ESCARPMENT = DATA / "Escarpment_Race.gpx"
TIMED = DATA / "gpx_timed_outback.gpx"


def test_escarpment():
    track, wps = read_gpx(ESCARPMENT)
    assert track.name == "Escarpment Race Route"
    assert len(track.lat) == len(track.lon) == len(track.ele) == len(track.time) == 1055
    assert np.all(np.isnan(track.time))
    assert track.ele[0] == 539.0 and track.lat[0] == 42.312734525091706
    assert [w.name for w in wps][:2] == ["Batavia Kill", "Blackhead Summit"] and len(wps) == 7


def test_bytes_and_path_agree():
    a, wa = read_gpx(TIMED)
    b, wb = read_gpx(TIMED.read_bytes())
    for attr in ("lat", "lon", "ele", "time"):
        assert np.array_equal(getattr(a, attr), getattr(b, attr), equal_nan=True)
    assert wa == wb


def test_points_without_elevation_and_unnamed_waypoints_are_skipped():
    track, wps = read_gpx(TIMED)
    assert len(track.lat) == 799 - 2
    assert [w.name for w in wps] == ["Bridge", "Summit", "Elsewhere"]
    assert np.all(np.isfinite(track.time)) and np.all(np.diff(track.time) >= 0)
    assert track.time[0] == 1_780_000_000.0


def test_no_namespace_and_naive_times():
    xml = b"""<gpx><trk><trkseg>
      <trkpt lat="1.0" lon="2.0"><ele>10</ele><time>2026-01-01T00:00:00</time></trkpt>
      <trkpt lat="1.001" lon="2.0"><ele>11</ele><time>2026-01-01T00:01:00.5+01:00</time></trkpt>
      <trkpt lat="1.002" lon="2.0"><ele>12</ele><time>garbage</time></trkpt>
    </trkseg></trk><wpt lat="1" lon="2"><name> A </name></wpt></gpx>"""
    track, wps = read_gpx(xml)
    assert track.name is None
    assert track.time[0] == 1767225600.0  # naive times are UTC
    assert track.time[1] == 1767225600.0 - 3600 + 60.5
    assert np.isnan(track.time[2])
    assert wps == [Waypoint(1.0, 2.0, "A")]


def test_no_elevation_is_a_clear_error():
    xml = b'<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg><trkpt lat="1" lon="2"/>'
    xml += b'<trkpt lat="1.1" lon="2"/></trkseg></trk></gpx>'
    with pytest.raises(ValueError, match="no elevation data"):
        read_gpx(xml)
    with pytest.raises(ValueError, match="no track points"):
        read_gpx(b'<gpx xmlns="http://www.topografix.com/GPX/1/1"></gpx>')


@pytest.mark.parametrize("path", [ESCARPMENT, TIMED])
def test_write_read_round_trip(path):
    track, wps = read_gpx(path)
    back, back_wps = read_gpx(write_gpx(track, wps))
    for attr in ("lat", "lon", "ele", "time"):
        assert np.array_equal(getattr(back, attr), getattr(track, attr), equal_nan=True), attr
    assert back.name == track.name and back_wps == wps


def test_write_fractional_times_and_xml_escaping():
    track = Track(
        lat=np.array([1.0, 1.0001]),
        lon=np.array([2.0, 2.0]),
        ele=np.array([5.25, np.pi]),
        time=np.array([1.7e9 + 0.25, np.nan]),
        name="Fish & <Chips>",
    )
    back, wps = read_gpx(write_gpx(track, [Waypoint(1.0, 2.0, "A & B")]))
    assert back.name == "Fish & <Chips>" and wps[0].name == "A & B"
    assert back.ele[1] == np.pi and back.time[0] == 1.7e9 + 0.25 and np.isnan(back.time[1])


def _line(ele):
    """lat, lon, ele of points 111 m apart due north."""
    ele = np.array(ele, dtype=float)
    return 42.0 + 0.001 * np.arange(len(ele)), np.full(len(ele), -74.0), ele


def test_zero_run_between_high_points_is_interpolated():
    lat, lon, ele = _line([800, 0, 0, 0, 900, 0, 0, 0, 0, 0, 0, 0, 0])
    lat[2] = lat[1]  # a repeated point
    out = fill_zero_elevation(lat, lon, ele)
    np.testing.assert_allclose(out[:5], [800, 825, 825, 875, 900], rtol=1e-9)  # along distance
    assert np.all(out[5:] == 900)  # a run at the end takes its neighbour
    assert np.all(ele[1:4] == 0)  # the input is left as it was


def test_zero_run_at_start_takes_its_neighbour():
    lat, lon, ele = _line([0, 0, 600, 610])
    np.testing.assert_array_equal(fill_zero_elevation(lat, lon, ele), [600, 600, 600, 610])


@pytest.mark.parametrize("ele", [
    [3.0, 0, 0, 2.5, 4.0],  # sea level
    [0, 0, 1.0, 120.0],  # starts at sea level
    [600, 0, 0, 30.0, 200],  # a neighbour near sea level
    [0, 0, 0],  # no elevation at all
    [500, 510, 520],  # no zeros
])  # fmt: skip
def test_zeros_near_sea_level_are_kept(ele):
    lat, lon, ele = _line(ele)
    np.testing.assert_array_equal(fill_zero_elevation(lat, lon, ele), ele)


def test_read_gpx_fills_zero_elevation():
    pts = "".join(f'<trkpt lat="{42 + 0.001 * k}" lon="-74"><ele>{e}</ele></trkpt>'
                  for k, e in enumerate([894, 0.0, 0.0, 886]))  # fmt: skip
    track, _ = read_gpx(
        f'<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>{pts}</trkseg></trk></gpx>'.encode()
    )
    np.testing.assert_allclose(track.ele, [894, 891.33, 888.67, 886], atol=0.01)
