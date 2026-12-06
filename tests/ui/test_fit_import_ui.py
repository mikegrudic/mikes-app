"""A FIT course through the route list's Import… dialog, listed as FIT."""

import httpx
import numpy as np
from playwright.sync_api import expect

from mikes_app.core.fit_course import course_fit


def test_import_a_fit_course(app, import_route, tmp_path):
    k = np.arange(300)
    lat, lon, ele = 42.0 + k * 0.0001, -74.0 + k * 0.00005, 300.0 + 100.0 * np.sin(k / 300 * np.pi)
    path = tmp_path / "upload.fit"
    path.write_bytes(course_fit("Moffat hill course", lat, lon, ele, k * 12.4, k * 5.0))

    # File > Import route… opens the same dialog, whose file filter takes both kinds
    app.locator("#menubar").get_by_text("File", exact=True).click()
    app.locator(".popup-menu").get_by_text("Import route…", exact=True).click()
    dialog = app.locator(".modal-layer")
    expect(dialog.locator(".title-bar-text")).to_have_text("Import route")
    assert set(dialog.locator('input[type="file"]').get_attribute("accept").split(",")) >= {".gpx", ".fit"}
    dialog.get_by_role("button", name="Cancel").click()

    import_route(path)  # through the route list's Import…
    selected = app.locator("#route-list tbody tr.highlighted")
    expect(selected).to_contain_text("Moffat hill course")  # the course's name, not the file's
    expect(selected.locator("td").last).to_have_text("FIT")  # Src
    (route,) = httpx.get(app.base + "/api/p/me/routes").json()["routes"]
    assert route["name"] == "Moffat hill course"
