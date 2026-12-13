"""A KML file through the route list's Import… dialog, listed as KML."""

import httpx
import numpy as np
from playwright.sync_api import expect


def test_import_a_kml_route(app, import_route, tmp_path):
    k = np.arange(300)
    lat, lon, ele = 42.0 + k * 0.0001, -74.0 + k * 0.00005, 300.0 + 100.0 * np.sin(k / 300 * np.pi)
    coords = " ".join(f"{b},{a},{c}" for a, b, c in zip(lat, lon, ele))
    path = tmp_path / "upload.kml"
    path.write_text(f'<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>Map</name><Placemark>'
                    f"<name>Moffat hill line</name><LineString><coordinates>{coords}</coordinates></LineString>"
                    "</Placemark></Document></kml>")  # fmt: skip

    app.locator(".list-pane").get_by_role("button", name="Import…").click()
    dialog = app.locator(".modal-layer")
    assert set(dialog.locator('input[type="file"]').get_attribute("accept").split(",")) >= {".kml", ".kmz"}
    dialog.get_by_role("button", name="Cancel").click()

    import_route(path)
    selected = app.locator("#route-list tbody tr.highlighted")
    expect(selected).to_contain_text("Moffat hill line")
    expect(selected.locator("td").last).to_have_text("KML")  # Src
    (route,) = httpx.get(app.base + "/api/p/me/routes").json()["routes"]
    assert route["format"] == "kml"
