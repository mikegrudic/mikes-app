from collections import Counter
from pathlib import Path

import httpx

DATA = Path(__file__).parent.parent / "data"
ROWS = "#route-list tbody tr:not(.empty)"


def names(app):
    return [r.split("\t")[0].strip() for r in app.locator(ROWS).all_inner_texts()]


def highlighted(app):
    return app.locator(ROWS + ".highlighted").inner_text().split("\t")[0].strip()


def two_routes(app, import_route):
    import_route(DATA / "Escarpment_Race.gpx")
    import_route(DATA / "gpx_timed_outback.gpx")
    app.wait_for_function("sel => document.querySelectorAll(sel).length === 2", arg=ROWS)
    return names(app)


def route_id(app, name):
    return next(r["id"] for r in httpx.get(app.base + "/api/p/me/routes").json()["routes"] if r["name"] == name)


def hold_detail(app, rid):
    """Hold the page's requests for route rid's detail until released; returns them."""
    held = []
    app.route(
        f"**/api/p/me/routes/{rid}",
        lambda route: held.append(route) if route.request.method == "GET" else route.continue_(),
    )
    return held


def wait_held(app, held, n=1):
    """The first n held requests, once held: a route handler runs a little after the page sends its request."""
    for _ in range(500):
        if len(held) >= n:
            return held[:n]
        app.wait_for_timeout(20)
    raise AssertionError(f"{len(held)} of {n} requests held")


def confirm_delete(app):
    app.locator(".modal-layer").get_by_role("button", name="Delete", exact=True).click()


def test_arrow_keys_move_through_the_routes_and_delete_removes_one(app, import_route):
    first, second = two_routes(app, import_route)
    app.locator(ROWS).first.click()
    assert highlighted(app) == first
    app.keyboard.press("ArrowDown")
    app.wait_for_function("name => window.mikesApp.route && window.mikesApp.route.name === name", arg=second)
    assert highlighted(app) == second
    app.keyboard.press("ArrowUp")
    app.wait_for_function("name => window.mikesApp.route && window.mikesApp.route.name === name", arg=first)
    assert highlighted(app) == first

    app.keyboard.press("Delete")
    confirm_delete(app)
    app.wait_for_function("sel => document.querySelectorAll(sel).length === 1", arg=ROWS)
    assert names(app) == [second]
    # The list keeps the keyboard after a delete.
    app.keyboard.press("Delete")
    confirm_delete(app)
    app.locator("#route-list tr.empty").wait_for()


def test_delete_key_acts_before_the_next_route_has_loaded(app, import_route):
    first, second = two_routes(app, import_route)
    app.locator(ROWS).first.click()
    app.wait_for_function("name => window.mikesApp.route && window.mikesApp.route.name === name", arg=first)
    held = hold_detail(app, route_id(app, second))
    app.keyboard.press("Delete")
    confirm_delete(app)
    app.wait_for_function("sel => document.querySelectorAll(sel).length === 1", arg=ROWS)
    (detail,) = wait_held(app, held)  # the remaining route is selected but its detail has not arrived
    app.keyboard.press("Delete")
    confirm_delete(app)
    detail.continue_()  # the delete goes ahead once the route's requests have been answered
    app.locator("#route-list tr.empty").wait_for()


def test_a_route_is_deleted_only_once_its_requests_have_been_answered(app, import_route):
    first, second = two_routes(app, import_route)
    gone, kept = route_id(app, second), route_id(app, first)
    url = f"{app.base}/api/p/me/routes/{gone}"
    plans = []  # its plan request, held until the delete has been confirmed
    app.route(f"**/api/p/me/routes/{gone}/plan", lambda route: plans.append(route))
    held = hold_detail(app, kept)  # the next selection waits until the plan's reply has been handled
    log = []
    app.on("request", lambda r: log.append(("sent", r.method, r.url)))
    app.on("requestfinished", lambda r: log.append(("answered", r.method, r.url)))
    app.locator(ROWS).nth(1).click()
    (plan,) = wait_held(app, plans)
    app.keyboard.press("Delete")
    confirm_delete(app)
    plan.continue_()
    app.wait_for_function("sel => document.querySelectorAll(sel).length === 1", arg=ROWS)
    with app.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(f"/routes/{kept}/plan")):
        wait_held(app, held)[0].continue_()

    def of_route(kind, part):
        return Counter((m, u) for k, m, u in part if k == kind and u.startswith(url))

    i = log.index(("sent", "DELETE", url))
    unanswered = of_route("sent", log[:i]) - of_route("answered", log[:i])
    assert not unanswered  # when the delete was sent
    assert not of_route("sent", log[i + 1 :])  # nothing asked for after it
    assert app.evaluate("() => window.mikesApp.route.name") == first


def test_a_late_detail_does_not_replace_a_newer_selection(app, import_route):
    first, second = two_routes(app, import_route)
    held = hold_detail(app, route_id(app, first))
    app.locator(ROWS).first.click()
    second_id = route_id(app, second)
    with app.expect_response(lambda r: r.url.endswith("/routes/" + second_id)):
        app.keyboard.press("ArrowDown")
    (late,) = held
    with app.expect_event("requestfinished", lambda r: r.url == late.request.url):
        late.continue_()
    app.wait_for_timeout(200)  # time for a stale reply to be drawn, were it going to be
    assert app.evaluate("() => window.mikesApp.route.name") == second
    assert highlighted(app) == second
