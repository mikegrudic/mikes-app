from pathlib import Path

DATA = Path(__file__).parent.parent / "data"
ROWS = "#route-list tbody tr:not(.empty)"


def names(app):
    return [r.split("\t")[0].strip() for r in app.locator(ROWS).all_inner_texts()]


def highlighted(app):
    return app.locator(ROWS + ".highlighted").inner_text().split("\t")[0].strip()


def test_arrow_keys_move_through_the_routes_and_delete_removes_one(app, import_route):
    import_route(DATA / "Escarpment_Race.gpx")
    import_route(DATA / "gpx_timed_outback.gpx")
    app.wait_for_function("sel => document.querySelectorAll(sel).length === 2", arg=ROWS)
    first, second = names(app)
    app.locator(ROWS).first.click()
    assert highlighted(app) == first
    app.keyboard.press("ArrowDown")
    app.wait_for_function("name => window.mikesApp.route && window.mikesApp.route.name === name", arg=second)
    assert highlighted(app) == second
    app.keyboard.press("ArrowUp")
    app.wait_for_function("name => window.mikesApp.route && window.mikesApp.route.name === name", arg=first)
    assert highlighted(app) == first

    app.keyboard.press("Delete")
    app.get_by_role("button", name="Delete", exact=True).last.click()  # the confirmation
    app.wait_for_function("sel => document.querySelectorAll(sel).length === 1", arg=ROWS)
    assert names(app) == [second]
    # The list keeps the keyboard after a delete.
    app.keyboard.press("Delete")
    app.get_by_role("button", name="Delete", exact=True).last.click()
    app.locator("#route-list tr.empty").wait_for()
