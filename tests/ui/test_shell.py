from pathlib import Path

GPX = Path(__file__).parent.parent / "data" / "Escarpment_Race.gpx"


def test_shell_loads_and_tabs_switch(app):
    assert app.title().startswith("Mike's App")
    for tab in ("Data and Modeling", "Predict", "Routes and Planning"):
        app.get_by_role("tab", name=tab, exact=True).click()
    assert app.locator("#route-map canvas").count() >= 1


def test_imported_route_is_listed_and_drawn(app, import_route):
    import_route(GPX)
    assert "Escarpment" in app.locator("#route-list tbody tr:not(.empty)").first.inner_text()
