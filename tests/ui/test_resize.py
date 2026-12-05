from pathlib import Path

GPX = Path(__file__).parent.parent / "data" / "Escarpment_Race.gpx"

OVERLAP = """() => {
  const side = document.querySelector('.side-col').getBoundingClientRect();
  const right = (sel) => Math.max(...[...document.querySelectorAll(sel)].map((e) => e.getBoundingClientRect().right));
  return {
    side: side.left,
    map: right('#route-map'),
    canvas: right('#route-map canvas'),
    profile: right('#route-profile'),
    strips: right('#route-strips, #route-strips canvas'),
    page: document.documentElement.scrollWidth - window.innerWidth,
  };
}"""


def test_narrowing_the_window_keeps_the_map_and_charts_inside_their_column(app, import_route):
    import_route(GPX)
    app.locator("#route-strips canvas").first.wait_for()
    for width in (1100, 900, 800):
        app.set_viewport_size({"width": width, "height": 900})
        app.wait_for_timeout(600)
        box = app.evaluate(OVERLAP)
        for part in ("map", "canvas", "profile", "strips"):
            assert box[part] <= box["side"] + 1, (width, part, box)
        assert box["page"] <= 0, (width, box)
