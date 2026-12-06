import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

GPX = Path(__file__).parent.parent / "data" / "Escarpment_Race.gpx"


def test_shell_loads_and_tabs_switch(app):
    assert app.title().startswith("Mike's App")
    for tab in ("Data and Modeling", "Predict", "Routes and Planning"):
        app.get_by_role("tab", name=tab, exact=True).click()
    assert app.locator("#route-map canvas").count() >= 1


def test_imported_route_is_listed_and_drawn(app, import_route):
    import_route(GPX)
    assert "Escarpment" in app.locator("#route-list tbody tr:not(.empty)").first.inner_text()


def inside(inner, outer, slack=0.5):
    return (inner["x"] >= outer["x"] - slack and inner["y"] >= outer["y"] - slack
            and inner["x"] + inner["width"] <= outer["x"] + outer["width"] + slack
            and inner["y"] + inner["height"] <= outer["y"] + outer["height"] + slack)  # fmt: skip


@pytest.mark.parametrize("width", [761, 1100])
def test_running_job_gets_most_of_the_status_bar(app, width):
    app.set_viewport_size({"width": width, "height": 700})
    bar, msg, field = app.locator(".app > .status-bar"), app.locator("#status-msg"), app.locator("#status-job")
    assert field.is_hidden()
    assert abs(msg.bounding_box()["width"] - bar.bounding_box()["width"]) <= 1

    message = "downloading trails and elevation for the Catskill Park, the Shawangunk Ridge and the towns around them"
    started = (datetime.now(UTC) - timedelta(hours=2)).isoformat(timespec="seconds")
    job = {"id": "20261204-120000-000001", "kind": "route_search", "status": "running", "created": started,
           "started": started, "finished": None, "error": None, "n_events": 0,
           "progress": {"fraction": 0.4, "message": message}}  # fmt: skip
    queued = {**job, "id": "20261204-120000-000002", "status": "queued", "started": None}
    body = json.dumps({"jobs": [job, queued]})
    app.route(
        re.compile(r".*/api/p/me/jobs\?active=1$"), lambda r: r.fulfill(content_type="application/json", body=body)
    )
    app.evaluate("window.mikesApp.jobs.refresh()")
    field.wait_for()

    field_box = field.bounding_box()
    assert field_box["width"] > msg.bounding_box()["width"]
    assert inside(field_box, bar.bounding_box())
    label = field.locator(".job-label")
    assert label.get_attribute("title") == f"route_search: {message} (+1 queued)"
    assert label.evaluate("e => e.scrollWidth > e.clientWidth")  # cut short, so the tooltip is needed
    for part in (field.locator(".job-elapsed"), field.get_by_role("button", name="Stop")):
        assert inside(part.bounding_box(), field_box)
        assert part.evaluate("e => e.scrollWidth <= e.clientWidth")
    assert re.fullmatch(r"120:\d\d", field.locator(".job-elapsed").inner_text())
