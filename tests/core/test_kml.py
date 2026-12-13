"""KML and KMZ routes: lines joined in document order, named points as waypoints, and elevation from the file or,
when it has none, from the DEM (mocked here)."""

import io
import zipfile
from datetime import UTC, datetime

import numpy as np
import pytest

from mikes_app.core import kml
from mikes_app.core.kml import FILL_STEP_M, is_kml, read_kml
from mikes_app.core.pacing import haversine, is_aid_station

KML = "http://www.opengis.net/kml/2.2"
GX = "http://www.google.com/kml/ext/2.2"


def doc(body, name="My map", ns=KML):
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="{ns}" xmlns:gx="{GX}"><Document>'
            f"<name>{name}</name>{body}</Document></kml>").encode()  # fmt: skip


def line(coords, name="Line", mode=None):
    text = " ".join(",".join(f"{v:.7f}" for v in c) for c in coords)
    am = f"<altitudeMode>{mode}</altitudeMode>" if mode else ""
    return f"<Placemark><name>{name}</name><LineString>{am}<coordinates>{text}</coordinates></LineString></Placemark>"


def point(lat, lon, name):
    return f"<Placemark><name>{name}</name><Point><coordinates>{lon},{lat},0</coordinates></Point></Placemark>"


def climb(n=50, lat0=41.44, lon0=-73.98, alt=True):
    k = np.arange(n)
    lat, lon = lat0 + k * 0.0002, lon0 + k * 0.0001
    ele = 10.0 + 6.0 * k
    return lat, lon, ele, [(a, b, c) if alt else (a, b) for b, a, c in zip(lat, lon, ele)]


def no_dem(lat, lon):
    raise AssertionError("the file's own altitudes should be used")


def test_line_string_with_altitude():
    lat, lon, ele, coords = climb()
    track, waypoints = read_kml(doc(line(coords, name="Breakneck")), elevation=no_dem)
    np.testing.assert_allclose(track.lat, lat, atol=1e-7)
    np.testing.assert_allclose(track.lon, lon, atol=1e-7)
    np.testing.assert_allclose(track.ele, ele, atol=1e-6)
    assert np.isnan(track.time).all()
    assert track.name == "Breakneck" and waypoints == []


def test_gx_track_with_times():
    lat, lon, ele, _ = climb(20)
    t0 = datetime(2026, 10, 3, 12, 0, tzinfo=UTC).timestamp()
    whens = "".join(f"<when>{datetime.fromtimestamp(t0 + 5 * i, UTC).isoformat().replace('+00:00', 'Z')}</when>"
                    for i in range(20))  # fmt: skip
    coords = "".join(f"<gx:coord>{b} {a} {c}</gx:coord>" for a, b, c in zip(lat, lon, ele))
    track_el = f"<gx:MultiTrack><gx:Track>{whens}{coords}</gx:Track></gx:MultiTrack>"
    body = f"<Placemark><name>Recorded</name>{track_el}</Placemark>"
    track, _ = read_kml(doc(body), elevation=no_dem)
    np.testing.assert_allclose(track.time, t0 + 5 * np.arange(20))
    np.testing.assert_allclose(track.ele, ele)
    np.testing.assert_allclose(track.lat, lat)
    assert track.name == "Recorded"


def test_multigeometry_and_several_lines_join_in_document_order():
    lat, _, ele, coords = climb(30)
    pieces = [coords[:10], coords[10:20], coords[20:]]
    multi = "".join(f"<LineString><coordinates>{' '.join(','.join(map(str, c)) for c in p)}</coordinates></LineString>"
                    for p in pieces[:2])  # fmt: skip
    body = (f"<Folder><Placemark><name>Day 1</name><MultiGeometry>{multi}</MultiGeometry></Placemark></Folder>"
            + point(41.0, -74.0, "Lunch") + line(pieces[2], name="Day 2"))  # fmt: skip
    track, waypoints = read_kml(doc(body, name="Two days"), elevation=no_dem)
    np.testing.assert_allclose(track.lat, lat)
    np.testing.assert_allclose(track.ele, ele)
    assert track.name == "Two days"  # several lines: the Document's name
    assert [w.name for w in waypoints] == ["Lunch"]
    # without a Document name, the first line's
    assert read_kml(doc(body, name=""), elevation=no_dem)[0].name == "Day 1"


def kmz(kml_bytes, name="doc.kml", other=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        if other:
            z.writestr("aaa.kml", other)
        z.writestr(name, kml_bytes)
        z.writestr("files/icon.png", b"\x89PNG")
    return buf.getvalue()


def test_kmz():
    _, _, ele, coords = climb()
    data = doc(line(coords, name="Zipped"))
    decoy = doc(line(climb(5)[3], name="Not this"))
    assert read_kml(kmz(data, other=decoy), elevation=no_dem)[0].name == "Zipped"  # doc.kml first
    track, _ = read_kml(kmz(data, name="route.kml"), elevation=no_dem)  # else the only KML
    assert track.name == "Zipped" and np.allclose(track.ele, ele)
    with pytest.raises(ValueError, match="no KML file"):
        read_kml(kmz(b"x", name="route.gpx"))
    with pytest.raises(ValueError, match="not a readable KMZ"):
        read_kml(kmz(data)[:200])


def test_points_become_waypoints():
    _, _, _, coords = climb()
    body = point(41.45, -73.97, "AID 3") + point(41.46, -73.96, "Summit") + line(coords)
    body += "<Placemark><Point><coordinates>-73.9,41.4,0</coordinates></Point></Placemark>"  # no name: skipped
    _, waypoints = read_kml(doc(body), elevation=no_dem)
    assert [(w.lat, w.lon, w.name) for w in waypoints] == [(41.45, -73.97, "AID 3"), (41.46, -73.96, "Summit")]
    assert [is_aid_station(w.name) for w in waypoints] == [True, False]


@pytest.mark.parametrize("alt, mode", [("zero", None), ("none", None), ("some", None), ("set", "relativeToGround")])
def test_without_usable_altitudes_the_dem_fills_them(alt, mode):
    lat, _, _, coords = climb()
    if alt == "zero":
        coords = [(a, b, 0.0) for a, b, _ in coords]
    elif alt == "none":
        coords = [(a, b) for a, b, _ in coords]
    elif alt == "some":
        coords = [c[:2] if i % 2 else c for i, c in enumerate(coords)]
    calls = []

    def dem(la, lo):
        calls.append(len(la))
        return 100.0 + (la - 41.44) * 1e4

    track, _ = read_kml(doc(line(coords, mode=mode)), elevation=dem)
    assert calls == [len(track.lat)]
    np.testing.assert_allclose(track.ele, 100.0 + (track.lat - 41.44) * 1e4)
    step = haversine(track.lat[:-1], track.lon[:-1], track.lat[1:], track.lon[1:])
    assert step.max() <= FILL_STEP_M + 1e-6  # resampled, so the DEM is read between the file's points
    np.testing.assert_allclose(track.lat[[0, -1]], lat[[0, -1]])
    assert len(track.lat) > 2 * len(lat)


def test_no_elevation_without_a_dem():
    _, _, _, coords = climb(alt=False)
    with pytest.raises(ValueError, match="no elevation"):
        read_kml(doc(line(coords)))


def test_densify_keeps_the_points_and_interpolates_times():
    from mikes_app.core.gpx import Track

    lat = np.array([42.0, 42.0005, 42.0005, 42.0006])
    track = Track(lat=lat, lon=np.zeros(4), ele=np.zeros(4), time=np.array([0.0, 100.0, 101.0, np.nan]))
    d = kml.densify(track, 10.0)
    assert all(np.isclose(d.lat, x).any() for x in lat)
    assert len(d.lat) == 1 + 6 + 1 + 2  # 55.6 m in 6 pieces, a repeat, 11.1 m in 2
    np.testing.assert_allclose(d.time[:7], np.linspace(0, 100, 7))
    assert d.time[7] == 101.0 and np.isnan(d.time[8:]).all()


@pytest.mark.parametrize(
    "data, error",
    [
        (doc(point(41.4, -73.9, "AID 1") + point(41.5, -73.9, "AID 2")), "no line"),
        (b"<kml><Document><Placemark>", "not a readable KML"),
        (doc(line([(1.0, 2.0), (3.0, 4.0)]).replace("2.0000000", "x")), "cannot be read"),
    ],
    ids=["points-only", "truncated", "bad-coordinate"],
)
def test_refused(data, error):
    with pytest.raises(ValueError, match=error):
        read_kml(data, elevation=no_dem)


def test_old_namespace_and_detection():
    _, _, ele, coords = climb()
    data = doc(line(coords), ns="http://earth.google.com/kml/2.1")
    assert np.allclose(read_kml(data, elevation=no_dem)[0].ele, ele)
    assert is_kml(data) and is_kml(kmz(data)) and is_kml(b"", "Route.KMZ")
    assert not is_kml(b'<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1"/>', "r.gpx")


class TestDEM:
    """``store.dem.elevation``: vertmaxxer's DEM over pieces of the path, its failures as ValueError."""

    @pytest.fixture
    def vm(self, monkeypatch):
        core = pytest.importorskip("vertmaxxer.core")
        boxes = []

        class FakeDEM:
            def __init__(self, source, *box):
                boxes.append((source, *box))

            def __call__(self, lat, lon):
                return 500.0 + 0 * lat

        monkeypatch.setattr(core, "DEM", FakeDEM)
        return core, boxes

    def test_a_long_path_is_read_in_pieces(self, vm):
        from mikes_app.store import dem

        _, boxes = vm
        lat = np.linspace(41.0, 42.0, 2000)
        lon = -74.0 + 0.3 * np.sin(np.linspace(0, 3, 2000))
        assert np.array_equal(dem.elevation(lat, lon), np.full(2000, 500.0))
        assert len(boxes) >= 10 and {b[0] for b in boxes} == {"3dep"}
        for _, la0, la1, lo0, lo1 in boxes:
            assert la1 - la0 <= dem.CHUNK_DEG + 2 * dem.PAD_DEG and lo1 - lo0 <= dem.CHUNK_DEG + 2 * dem.PAD_DEG
        assert dem.elevation([46.5], [8.0]).shape == (1,) and boxes[-1][0] == "terrarium"  # outside the US

    def test_failures(self, vm, monkeypatch):
        from mikes_app.store import dem

        core, _ = vm

        def down(*a):
            raise core.VertmaxxerError("Elevation request failed: 504 Server Error\nThe USGS service ...")

        monkeypatch.setattr(core, "DEM", down)
        with pytest.raises(ValueError, match=r"could not be reached to fill it in: Elevation request failed: 504"):
            dem.elevation([41.4, 41.5], [-74.0, -74.0])

        monkeypatch.setattr(core, "DEM", lambda *a: lambda la, lo: np.where(la > 41.45, np.nan, 3.0))
        with pytest.raises(ValueError, match="no data along part"):
            dem.elevation([41.4, 41.5], [-74.0, -74.0])
