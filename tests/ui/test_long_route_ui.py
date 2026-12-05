import io

import httpx
import numpy as np
import pytest

Image = pytest.importorskip("PIL.Image")


def dense_gpx(n):
    """A track of ``n`` points one metre apart, as some route builders export."""
    s = np.arange(n, dtype=float)
    lat = 44.0 + s * 6.0e-6 + 2.0e-4 * np.sin(s / 900.0)
    lon = -73.0 + s * 9.0e-6
    ele = 300.0 + 120.0 * np.sin(s / 2500.0)
    pts = "".join(f'<trkpt lat="{a:.7f}" lon="{b:.7f}"><ele>{z:.1f}</ele></trkpt>' for a, b, z in zip(lat, lon, ele))
    return f'<?xml version="1.0"?><gpx version="1.1" creator="test"><trk><name>Dense</name><trkseg>{pts}</trkseg></trk></gpx>'


def route_pixels(app):
    """Pixels of the route's own colour in the map. Tiles are blank in these tests, so nothing else is that colour."""
    im = np.asarray(Image.open(io.BytesIO(app.locator("#route-map").screenshot())).convert("RGB")).astype(int)
    return int(((im[..., 0] > 200) & (im[..., 1] < 90) & (im[..., 2] > 200)).sum())


@pytest.mark.parametrize("n", [3_000, 70_000])
def test_a_track_recorded_a_metre_at_a_time_is_drawn(app, n):
    r = httpx.post(f"{app.base}/api/p/me/routes", files={"file": ("dense.gpx", dense_gpx(n).encode())}, timeout=120)
    assert r.status_code == 200, r.text
    app.evaluate("rid => window.mikesApp.refreshRoutes(rid)", r.json()["id"])
    app.wait_for_function("() => window.mikesApp.route && window.mikesApp.route.name === 'Dense'")
    app.locator("#route-strips canvas").first.wait_for()
    app.wait_for_timeout(2500)
    assert route_pixels(app) > 300
