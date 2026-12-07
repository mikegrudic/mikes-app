"""The Routes centre: each plot can be hidden, splits have a tab of their own, the lower half and the side panel
fold away, and a scrolling panel says when it holds more below."""

import csv
import io
from pathlib import Path

import httpx
from playwright.sync_api import expect

DATA = Path(__file__).parent.parent / "data"
ESC = DATA / "Escarpment_Race.gpx"
TIMED = DATA / "gpx_timed_outback.gpx"

HEIGHT = "s => Math.round(document.querySelector(s).getBoundingClientRect().height)"


def planned(app, import_route, path=ESC):
    import_route(path)
    app.locator(".plan-metric").first.wait_for()
    app.locator("#route-strips canvas").first.wait_for()


def show_box(app, name):
    return app.locator("#route-show").get_by_text(name, exact=True)


def settled_height(app, selector, differs_from=None):
    """The element's height once it has changed from ``differs_from`` (when given)."""
    if differs_from is not None:
        app.wait_for_function(f"([s, h]) => ({HEIGHT})(s) !== h", arg=[selector, differs_from])
    return app.evaluate(HEIGHT, selector)


def test_each_plot_can_be_hidden_and_the_map_takes_the_room(app, import_route):
    planned(app, import_route)
    full = settled_height(app, "#route-map")
    show_box(app, "Pace").click()
    show_box(app, "Elapsed").click()
    expect(app.locator("#route-strips .strip")).to_have_count(0)
    taller = settled_height(app, "#route-map", full)
    assert taller > full
    show_box(app, "Elevation").click()  # with nothing else shown, the whole of the profile's height goes to the map
    expect(app.locator("#route-profile")).to_be_hidden()
    assert settled_height(app, "#route-map", taller) > taller + 140

    app.reload()  # the choice is kept
    app.locator(".plan-metric").first.wait_for()
    expect(app.locator("#route-profile")).to_be_hidden()
    expect(app.locator("#route-strips .strip")).to_have_count(0)
    show_box(app, "Elevation").click()
    show_box(app, "Pace").click()
    expect(app.locator("#route-profile canvas").first).to_be_visible()
    # a chart shown again fills the column
    app.wait_for_function(
        """() => {
          const w = (s) => document.querySelector(s).getBoundingClientRect().width;
          return w('#route-profile canvas') > 0.9 * w('.centre') && w('#route-strips canvas') > 0.9 * w('.centre');
        }"""
    )


def test_splits_tab_sorts_shows_and_saves(app, import_route):
    planned(app, import_route)
    rid = httpx.get(app.base + "/api/p/me/routes").json()["routes"][0]["id"]
    want = httpx.post(f"{app.base}/api/p/me/routes/{rid}/plan", json={}).json()["splits"]["rows"]
    rows = app.locator(".plan-splits-table tbody tr")
    expect(rows.first).to_be_hidden()  # the plots show first
    app.get_by_role("tab", name="Splits", exact=True).click()
    expect(rows).to_have_count(len(want))
    expect(rows.first).to_be_visible()
    first_cells = lambda: [r.split("\t")[0] for r in rows.all_inner_texts()]
    along = [r["label"] for r in want]
    assert first_cells() == along

    pace = app.locator(".plan-splits-table th[data-key=pace]")
    by_pace = [r["label"] for r in sorted(want, key=lambda r: r["num"]["pace"])]
    pace.click()
    assert first_cells() == by_pace and by_pace != along
    expect(pace).to_have_attribute("aria-sort", "ascending")
    pace.click()
    assert first_cells() == by_pace[::-1]
    pace.click()
    assert first_cells() == along

    rows.nth(4).click()  # a row marks its place on the map
    expect(app.locator(".map-cursor")).to_have_count(1)
    expect(rows.nth(4)).to_have_class("highlighted")

    with app.expect_download() as dl:
        app.get_by_role("button", name="Save as CSV").click()
    assert dl.value.suggested_filename == "Escarpment Race Route splits.csv"
    saved = list(csv.reader(io.StringIO(Path(dl.value.path()).read_text())))
    assert saved[0][0] == "Mile" and len(saved) == len(want) + 1
    assert [r[0] for r in saved[1:]] == along

    app.reload()  # the tab is kept, and the plots still size themselves when shown
    app.locator(".plan-metric").first.wait_for()
    expect(rows.first).to_be_visible()
    app.get_by_role("tab", name="Plots", exact=True).click()
    app.wait_for_function(
        "() => document.querySelector('#route-strips canvas')?.getBoundingClientRect().width"
        " > 0.9 * document.querySelector('.centre').getBoundingClientRect().width"
    )


def test_waypoint_rows_line_up_and_respond(app, import_route):
    planned(app, import_route)
    mode = app.locator("select", has=app.locator("option", has_text="Distance + waypoints"))
    mode.select_option("distance-waypoints")
    app.get_by_role("tab", name="Splits", exact=True).click()
    wpt = app.locator(".plan-splits-table tbody tr.split-waypoint")
    wpt.first.wait_for()
    heads = app.locator(".plan-splits-table thead th")
    cells = wpt.first.locator("td")
    assert cells.count() == heads.count()
    for i in range(heads.count()):  # each cell under its column, not flowed together
        h, c = heads.nth(i).bounding_box(), cells.nth(i).bounding_box()
        assert abs(h["x"] - c["x"]) < 1 and abs(h["width"] - c["width"]) < 1, (i, h, c)
    wpt.first.click()  # a waypoint row takes clicks like the others
    expect(wpt.first).to_have_class("split-waypoint highlighted")
    expect(app.locator(".map-cursor")).to_have_count(1)


def test_lower_half_and_side_panel_fold_away(app, import_route):
    planned(app, import_route)
    width = "() => Math.round(document.querySelector('#route-map').getBoundingClientRect().width)"
    h0, w0 = settled_height(app, "#route-map"), app.evaluate(width)
    app.locator(".pane-handle[data-pane=lower]").click()
    expect(app.locator(".view-tabs")).to_be_hidden()
    expect(app.locator("#route-metrics")).to_be_hidden()
    h1 = settled_height(app, "#route-map", h0)
    assert h1 > 0.9 * app.evaluate(HEIGHT, ".centre")
    app.locator(".pane-handle[data-pane=side]").click()
    expect(app.locator(".side-col")).to_be_hidden()
    app.wait_for_function(f"w => ({width})() > w + 250", arg=w0)

    app.reload()  # folded parts stay folded
    app.wait_for_selector("#route-map canvas")
    expect(app.locator(".view-tabs")).to_be_hidden()
    expect(app.locator(".side-col")).to_be_hidden()
    app.locator(".pane-handle[data-pane=side]").click()
    app.locator(".pane-handle[data-pane=lower]").click()
    expect(app.locator(".side-col")).to_be_visible()
    expect(app.locator("#route-profile canvas").first).to_be_visible()
    expect(app.locator(".plan-metric").first).to_be_visible()


def drag(app, selector, dy):
    box = app.locator(selector).bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    app.mouse.move(x, y)
    app.mouse.down()
    app.mouse.move(x, y + dy / 2, steps=4)
    app.mouse.move(x, y + dy, steps=4)
    app.mouse.up()


def test_dragging_the_bar_under_the_map_sizes_it(app, import_route):
    planned(app, import_route)
    lower = ".pane-handle[data-pane=lower]"
    h0 = settled_height(app, "#route-map")
    drag(app, lower, 150)
    h1 = settled_height(app, "#route-map", h0)
    assert abs(h1 - (h0 + 150)) <= 2
    expect(app.locator(".view-tabs")).to_be_visible()  # a drag is not a click: nothing folds
    drag(app, lower, -80)
    h2 = settled_height(app, "#route-map", h1)
    assert abs(h2 - (h1 - 80)) <= 2
    # the plots and splits keep room for themselves however far it goes
    drag(app, lower, 2000)
    centre = app.evaluate(HEIGHT, ".centre")
    h3 = settled_height(app, "#route-map", h2)
    assert h3 < centre - 120 and app.evaluate(HEIGHT, ".view-tabs") > 60

    app.reload()  # the height is kept
    app.locator(".plan-metric").first.wait_for()
    assert abs(settled_height(app, "#route-map") - h3) <= 2
    # folding still gives the map everything, and unfolding brings the height back
    app.locator(lower).click()
    expect(app.locator(".view-tabs")).to_be_hidden()
    assert settled_height(app, "#route-map", h3) > 0.9 * app.evaluate(HEIGHT, ".centre")
    app.locator(lower).click()
    expect(app.locator(".view-tabs")).to_be_visible()
    assert abs(settled_height(app, "#route-map") - h3) <= 2


def test_recorded_times_compare_with_the_plan(app):
    for path in (ESC, TIMED):
        httpx.post(app.base + "/api/p/me/routes", files={"file": (path.name, path.read_bytes())})
    app.reload()
    routes = app.locator("#route-list tbody tr")
    distance = app.locator(".plan-metric[data-key=distance] .plan-metric-value")
    actual = show_box(app, "Actual (GPX times)")
    routes.filter(has_text="Escarpment").click()
    expect(distance).to_have_text("17.32 mi")
    expect(actual).to_be_hidden()  # this route has no times

    routes.filter(has_text="Synthetic").click()
    expect(distance).to_have_text("3.73 mi")
    expect(actual).to_be_visible()
    keys = app.locator("[data-strip=pace] .plan-keys")
    expect(keys).not_to_contain_text("Actual")
    actual.click()
    expect(keys).to_contain_text("Actual (GPX)")
    app.get_by_role("tab", name="Splits", exact=True).click()
    head = app.locator(".plan-splits-table thead").inner_text().split("\t")
    assert [h.strip() for h in head][-4:] == ["Actual split", "vs plan", "Actual GAP", "Actual cumulative"]
    last = app.locator(".plan-splits-table tbody tr").last.inner_text().split("\t")
    assert last[head.index("Cumulative")] == last[-1]  # so plan and recording agree at the finish


def test_a_panel_with_content_below_says_so(app, import_route):
    app.set_viewport_size({"width": 1280, "height": 620})
    planned(app, import_route)
    panel = app.locator(".side-tabs .tab-panel[data-tab=plan]")
    expect(panel).to_have_class("tab-panel scroll-hint more-below")
    mark = "e => getComputedStyle(e, '::after').visibility"
    assert panel.evaluate(mark) == "visible"
    panel.evaluate("e => e.scrollTo(0, e.scrollHeight)")
    expect(panel).to_have_class("tab-panel scroll-hint")
    assert panel.evaluate(mark) == "hidden"


def test_a_plot_fills_the_screen_and_returns(app, import_route):
    planned(app, import_route)
    for strip, plot in (
        (".strip:has(#route-profile)", "#route-profile"),
        (".strip[data-strip=pace]", ".plan-strip-plot"),
    ):
        chart = f"{strip} {plot}" if plot.startswith(".") else plot
        small = app.locator(chart).bounding_box()["height"]
        button = app.locator(f"{strip} .fs-button")
        button.click()
        app.wait_for_function("s => document.fullscreenElement === document.querySelector(s)", arg=strip)
        # the chart, not just its frame, takes the height
        app.wait_for_function(
            "s => document.querySelector(s + ' canvas').getBoundingClientRect().height > 0.7 * innerHeight", arg=chart
        )
        button.click()  # the button again returns; so does Esc
        app.wait_for_function("() => !document.fullscreenElement")
        app.wait_for_function(
            "([s, h]) => Math.abs(document.querySelector(s).getBoundingClientRect().height - h) < 1", arg=[chart, small]
        )


def test_a_scrolling_panel_does_not_cover_the_fill_buttons(app, import_route):
    app.set_viewport_size({"width": 1100, "height": 620})
    planned(app, import_route)
    for name in ("Grade", "Effort", "Vert. speed", "GAP"):
        show_box(app, name).click()
    expect(app.locator("#route-strips .strip")).to_have_count(6)
    buttons = app.locator(".view-tabs .fs-button")
    assert buttons.count() == 7  # the profile and six strips
    # Each button lies inside the client area of the panel that scrolls, short of the 16 px a 98.css scrollbar takes.
    # (Headless Chromium hides scrollbars, so clientWidth alone would not show the overlap.)
    out = buttons.evaluate_all(
        """bs => bs.map(b => {
          let p = b.parentElement;
          while (p && !(/(auto|scroll)/.test(getComputedStyle(p).overflowY) && p.scrollHeight > p.clientHeight)) {
            p = p.parentElement;
          }
          if (!p) return 'no scrolling panel';
          const r = b.getBoundingClientRect(), q = p.getBoundingClientRect();
          const left = q.left + p.clientLeft, right = left + Math.min(p.clientWidth, p.offsetWidth - 16);
          return r.left >= left && r.right <= right ? null : `${r.left}-${r.right} outside ${left}-${right}`;
        })"""
    )
    assert out == [None] * 7, out
