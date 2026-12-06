"""Model > Best efforts: runs with bands and a comparison line, rides with the work plot, the tooltip naming the
session that set a point, and a click through to that stretch in Sessions."""

import importlib.util
import re
from pathlib import Path

import httpx
from playwright.sync_api import expect

TESTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("model_ui", TESTS / "ui" / "test_model_ui.py")
model_ui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(model_ui)
model = model_ui.model  # the fixture
_spec = importlib.util.spec_from_file_location("efforts_api", TESTS / "server" / "test_efforts_api.py")
efforts_api = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(efforts_api)

# 60 % of the way along the main line (the estimate takes the axis on past it)
POINT = """el => { const u = el.chart.u, i = Math.floor((u.data[1].findLastIndex((v) => v != null) + 1) * 0.6);
  return { i, x: u.valToPos(u.data[0][i], 'x'), y: u.valToPos(u.data[1][i], 'y') }; }"""
CAP_SERIES = 11  # the estimate's readout, 4 band edges in the runs' range and 4 past it, its tested and untested lines


def open_view(page):
    page.set_viewport_size({"width": 1400, "height": 900})
    page.get_by_role("tab", name="Best efforts").click()
    page.locator(".m-eff canvas").first.wait_for()
    page.wait_for_timeout(300)  # the chart follows its box on the next frame


def test_runs_tooltip_and_click_through_to_the_session(model):
    open_view(model)
    head = model.locator("[data-tab=efforts] .m-plothead").first
    expect(head).to_contain_text("Best grade-adjusted pace by duration")
    expect(head).to_contain_text("All (6 road runs)")
    expect(head).to_contain_text("68 %")
    assert "parameter draws" in model.locator("[data-tab=efforts] .m-note").last.inner_text()

    over = model.locator(".m-eff .u-over").bounding_box()
    p = model.locator(".m-eff").evaluate(POINT)
    model.mouse.move(over["x"] + p["x"], over["y"] + p["y"])
    tip = model.locator(".m-eff .chart-tip")
    expect(tip).to_contain_text(re.compile(r"All \(6 road runs\) \d+:\d\d /mi \(68 %: \d+:\d\d–\d+:\d\d, 95 %: "))
    expect(tip).to_contain_text("into it")

    # the point's session and stretch, as the server gave them
    line = httpx.get(f"{model.base}/api/p/me/fits/{model.fid}/efforts").json()["lines"][0]
    aid, lo, hi = line["aid"][p["i"]], line["from_min"][p["i"]], line["to_min"][p["i"]]
    assert line["notes"][p["i"]] in tip.inner_text()
    model.mouse.click(over["x"] + p["x"], over["y"] + p["y"])
    expect(model.locator(".m-views > menu > li", has_text="Sessions")).to_have_attribute("aria-selected", "true")
    model.locator(".m-hr canvas").first.wait_for()
    expect(model.locator(".m-sesshead")).to_contain_text(line["notes"][p["i"]].split(",")[0])
    model.wait_for_function(
        f"(() => {{ const r = document.querySelector('.m-hr').chart.xRange(); "
        f"return Math.abs(r[0] - {lo}) < 1e-6 && Math.abs(r[1] - {hi}) < 1e-6; }})()"
    )
    assert model.locator(".m-perf tbody tr.highlighted").count() == 1  # the session is the one selected
    assert aid in httpx.get(f"{model.base}/api/p/me/activities?sport=run").text


def test_comparison_line_and_rides_with_the_work_plot(model, tmp_path):
    open_view(model)
    model.locator("select[aria-label='Compare with']").select_option("dates")
    cmp_from = model.locator("input[aria-label='Compare from']")
    expect(cmp_from).to_be_visible()
    cmp_from.fill("2026-09-05")
    cmp_from.dispatch_event("change")
    head = model.locator("[data-tab=efforts] .m-plothead").first
    expect(head).to_contain_text("From 2026-09-05 (4 road runs)")
    # x, 2 monotone lines, 8 band edges, 2 observed lines; the estimate's readout, 8 band edges and 2 lines
    model.wait_for_function("document.querySelector('.m-eff').chart.u.series.length === 24")

    efforts_api.seed_rides(tmp_path / "data")
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.locator(".m-left select[name=sport]").select_option("ride")
    model.locator(".m-effwork canvas").first.wait_for()
    head = model.locator("[data-tab=efforts] .m-plothead")
    expect(head.first).to_contain_text("Best power by duration")
    expect(head.first).to_contain_text("Power = work / time")
    expect(head.nth(1)).to_contain_text("Work at best average power")
    expect(head.first).not_to_contain_text("68 %")  # recorded power: no band
    expect(model.locator("[data-tab=efforts] label", has_text="Capability estimate")).to_be_hidden()  # runs only
    model.wait_for_timeout(300)
    over = model.locator(".m-eff .u-over").bounding_box()
    p = model.locator(".m-eff").evaluate(POINT)
    model.mouse.move(over["x"] + p["x"], over["y"] + p["y"])
    expect(model.locator(".m-eff .chart-tip")).to_contain_text(re.compile(r"rides\) \d+ W\n .*into it"))
    expect(model.locator(".m-effwork .chart-tip")).to_contain_text(re.compile(r"\d kJ"))
    # the rides' table sits in a side column that folds, and saves as CSV
    side = model.locator(".m-effside .m-efftable")
    expect(side).to_contain_text("5 min")
    expect(model.locator(".m-effside")).to_contain_text("Best power at standard durations, from the monotone curve")
    with model.expect_download() as dl:
        model.locator(".m-effside").get_by_role("button", name="Save CSV…").click()
    assert dl.value.suggested_filename == "best efforts rides.csv"
    assert Path(dl.value.path()).read_text().startswith("Duration,Duration (s),Power (W),Set on,From,To,Held for")
    model.locator(".m-effpane .m-sidehandle").click()
    expect(model.locator(".m-effside")).to_have_count(0)


def test_race_table_monotone_line_and_row_click(model):
    open_view(model)
    head = model.locator("[data-tab=efforts] .m-plothead").first
    expect(head).to_contain_text("All, observed")
    # the thick line is monotone: pace never faster at a longer duration, and never slower than observed
    mono, obs = model.locator(".m-eff").evaluate("el => [el.chart.u.data[1], el.chart.u.data[6]]")
    pairs = [(a, b) for a, b in zip(mono, obs) if a is not None and b is not None]
    assert all(a <= b + 1e-9 for a, b in pairs)
    assert all(b >= a - 1e-9 for a, b in zip([p[0] for p in pairs], [p[0] for p in pairs][1:]))

    table = model.locator("[data-tab=efforts] .m-efftable")
    expect(model.locator("[data-tab=efforts] .m-efftablehead")).to_contain_text(
        "Grade-adjusted distance covered: records from the monotone curve"
    )
    expect(table.locator("thead")).to_contain_text("Record, 68 %")
    mile = table.locator("tbody tr", has_text="1 mile")
    expect(mile).to_have_class(re.compile("m-pickable"))
    expect(mile.locator("td").nth(1)).to_have_text(re.compile(r"^\d+:\d\d$"))
    expect(table.locator("tbody tr", has_text="Marathon").first).to_contain_text("not yet covered")

    row = httpx.get(f"{model.base}/api/p/me/fits/{model.fid}/efforts").json()["table"]["rows"][3]
    assert row["name"] == "1 mile"
    mile.click()
    expect(model.locator(".m-views > menu > li", has_text="Sessions")).to_have_attribute("aria-selected", "true")
    model.locator(".m-hr canvas").first.wait_for()
    expect(model.locator(".m-sesshead")).to_contain_text(row["set"].split(",")[0])
    model.wait_for_function(
        f"(() => {{ const r = document.querySelector('.m-hr').chart.xRange(); "
        f"return Math.abs(r[0] - {row['from_min']}) < 1e-6 && Math.abs(r[1] - {row['to_min']}) < 1e-6; }})()"
    )

    # the table folds away and stays folded
    model.get_by_role("tab", name="Best efforts").click()
    model.locator("[data-tab=efforts] .m-fold").click()
    expect(model.locator("[data-tab=efforts] .m-efftable")).to_have_count(0)
    expect(model.locator("[data-tab=efforts] .m-efftablehead")).to_be_visible()


def test_surface_choice_changes_the_curve_and_is_remembered(model, tmp_path):
    trail = efforts_api.add_trail_runs(tmp_path / "data")
    open_view(model)
    surface = model.locator("select[aria-label='Surface']")
    head = model.locator("[data-tab=efforts] .m-plothead").first
    expect(surface).to_have_value("road")  # the fit's surface
    expect(head).to_contain_text("Best grade-adjusted pace by duration, road runs")
    expect(head).to_contain_text("All (6 road runs)")
    mile = model.locator("[data-tab=efforts] .m-efftable tbody tr", has_text="1 mile")
    road_mile = mile.inner_text()
    model.locator(".m-eff").evaluate("el => { window.roadY = JSON.stringify(el.chart.u.data[1]); }")

    surface.select_option("all")
    expect(head).to_contain_text("Best grade-adjusted pace by duration, all runs")
    expect(head).to_contain_text("All (8 runs)")
    expect(mile).not_to_have_text(road_mile)
    trail_day = httpx.get(f"{model.base}/api/p/me/activities?sport=run").json()["activities"]
    trail_day = next(a["date_str"] for a in trail_day if a["id"] == trail[0])
    expect(mile).to_contain_text(trail_day)  # the trail record sets the mile now
    model.wait_for_function(  # the curve is redrawn with the trail record in it
        "() => { const c = document.querySelector('.m-eff')?.chart;"
        " return c && JSON.stringify(c.u.data[1]) !== window.roadY; }"
    )

    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.locator(".m-eff canvas").first.wait_for()
    expect(model.locator("select[aria-label='Surface']")).to_have_value("all")
    expect(model.locator("[data-tab=efforts] .m-plothead").first).to_contain_text("All (8 runs)")


def test_monotone_toggle(model):
    open_view(model)
    head = model.locator("[data-tab=efforts] .m-plothead").first
    table = model.locator("[data-tab=efforts] .m-efftable")
    before = table.inner_text()
    expect(head).to_contain_text("All, observed")
    n_on = model.locator(".m-eff").evaluate("el => el.chart.u.series.length")
    assert n_on == 7 + CAP_SERIES  # x, the monotone line, 4 band edges, the observed line, and the estimate's

    model.locator("[data-tab=efforts] label", has_text="Monotone").click()  # 98.css hides the box itself
    expect(head).not_to_contain_text("observed")
    model.wait_for_function(f"document.querySelector('.m-eff')?.chart?.u.series.length === {6 + CAP_SERIES}")
    labels = model.locator(".m-eff").evaluate("el => el.chart.u.series.map((s) => s.label)")
    assert labels[1] == "All (6 road runs)" and not any("observed" in x for x in labels)
    note = model.locator("[data-tab=efforts] .m-note").last.inner_text()
    assert "thick line is monotone" not in note and "observed bests" in note
    expect(head).to_contain_text("68 %")  # the observed line has the bands now
    assert table.inner_text() == before  # the table is the monotone curve's either way

    # its tooltip names the session and stretch, and a click opens it
    over = model.locator(".m-eff .u-over").bounding_box()
    p = model.locator(".m-eff").evaluate(POINT)
    model.mouse.move(over["x"] + p["x"], over["y"] + p["y"])
    tip = model.locator(".m-eff .chart-tip")
    expect(tip).to_contain_text(re.compile(r"All \(6 road runs\) \d+:\d\d /mi \(68 %: "))
    line = httpx.get(f"{model.base}/api/p/me/fits/{model.fid}/efforts", params={"monotone": "false"}).json()["lines"][0]
    assert line["notes"][p["i"]] in tip.inner_text() and "held" not in tip.inner_text()
    model.mouse.click(over["x"] + p["x"], over["y"] + p["y"])
    expect(model.locator(".m-views > menu > li", has_text="Sessions")).to_have_attribute("aria-selected", "true")
    model.wait_for_function(
        "([lo, hi]) => { const r = document.querySelector('.m-hr')?.chart?.xRange();"
        " return r && Math.abs(r[0] - lo) < 1e-6 && Math.abs(r[1] - hi) < 1e-6; }",
        arg=[line["from_min"][p["i"]], line["to_min"][p["i"]]],
    )

    # the choice survives a reload
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.get_by_role("tab", name="Best efforts").click()
    model.locator(".m-eff canvas").first.wait_for()
    expect(model.locator("[data-tab=efforts] .m-plothead").first).not_to_contain_text("observed")
    assert not model.locator("[data-tab=efforts] .m-check", has_text="Monotone").locator("input").is_checked()


def test_sessions_choice_follows_the_fit(model, tmp_path):
    from mikes_app.jobs.kinds import fit as fit_kind

    params = {"ids": model.ids[:2], "slow": False, "n_boot": 0, "compare": False, "cv": False,
              "window": {"kind": "boxcar", "days": 10, "until": "2026-09-06"}}  # fmt: skip
    fid2 = fit_kind.run(model_ui.Ctx(tmp_path / "data", params))["fit_id"]
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.locator(".m-fitsel").select_option(model.fid)
    open_view(model)
    sess = model.locator("select[aria-label='Sessions']")
    lo, hi = model.locator("input[aria-label='Sessions from']"), model.locator("input[aria-label='Sessions through']")
    surface = model.locator("select[aria-label='Surface']")
    head = model.locator("[data-tab=efforts] .m-plothead").first
    expect(sess).to_have_value("all")
    expect(head).to_contain_text("All (6 road runs)")

    # exactly the fit's sessions: the dates and surface do not apply, and say what is in force
    sess.select_option("fit")
    expect(head).to_contain_text("The fit's 4 road runs")
    expect(head).to_contain_text("Best grade-adjusted pace by duration, the fit's road runs")
    expect(lo).to_be_disabled()
    expect(hi).to_be_disabled()
    expect(surface).to_be_disabled()
    expect(surface).to_have_value("road")

    # the fit's date range fills the fields, which stay editable; editing one makes the dates custom
    sess.select_option("range")
    expect(lo).to_be_enabled()
    rng = httpx.get(f"{model.base}/api/p/me/fits/{model.fid}/efforts", params={"sessions": "range"}).json()
    expect(hi).to_have_value(rng["in_force"]["through"])
    expect(lo).to_have_value(rng["in_force"]["from"] or "")
    expect(head).to_contain_text("Fit's dates, ")

    # another fit in the Result list: its dates
    model.locator(".m-fitsel").select_option(fid2)
    expect(lo).to_have_value("2026-08-28")
    expect(hi).to_have_value("2026-09-06")
    expect(head).to_contain_text("Fit's dates, 2026-08-28 to 2026-09-06 (")
    sess.select_option("fit")
    expect(head).to_contain_text("The fit's 2 road runs")
    sess.select_option("range")
    expect(lo).to_have_value("2026-08-28")
    lo.fill("2026-09-01")
    lo.dispatch_event("change")
    expect(sess).to_have_value("custom")
    expect(head).to_contain_text("2026-09-01 to 2026-09-06 (")

    # remembered
    sess.select_option("fit")
    expect(head).to_contain_text("The fit's 2 road runs")
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.locator(".m-fitsel").select_option(fid2)
    model.get_by_role("tab", name="Best efforts").click()
    expect(model.locator("select[aria-label='Sessions']")).to_have_value("fit")
    expect(model.locator("[data-tab=efforts] .m-plothead").first).to_contain_text("The fit's 2 road runs")


def test_capability_estimate_its_regimes_anchor_column_and_toggle(model):
    open_view(model)
    head = model.locator("[data-tab=efforts] .m-plothead").first
    table = model.locator("[data-tab=efforts] .m-efftable")
    cap = httpx.get(f"{model.base}/api/p/me/fits/{model.fid}/efforts").json()["capability"]
    expect(head).to_contain_text("Capability estimate")
    expect(head).to_contain_text("population shape only")
    expect(head).to_contain_text(cap["anchor"]["note"])  # "Level set by <date>, <stretch> into it"
    expect(table.locator("thead")).to_contain_text("Estimate, 68 %")
    expect(table.locator("tbody tr", has_text="10 km")).to_contain_text(re.compile(r"\d+:\d\d–\d+:\d\d"))

    # solid where tested, dashed elsewhere: the dashes join the solid pieces at their ends
    u = model.locator(".m-eff").evaluate(
        "el => { const u = el.chart.u; return u.series.map((s, k) => ({ label: s.label, dash: s.dash || null,"
        " data: u.data[k] })); }"
    )
    by = {s["label"]: s for s in u}
    solid, dashed = by["Capability estimate, tested"], by["Capability estimate, untested"]
    reg = cap["regime"]
    assert solid["dash"] is None and dashed["dash"]
    assert [v is not None for v in solid["data"]] == [r == "tested" for r in reg]
    assert all((v is not None) == (r in ("untested", "beyond")) for v, r in zip(dashed["data"], reg, strict=True)
               if r != "tested")  # fmt: skip

    # the cursor readout past the longest run: the estimate and its band
    i = len(reg) - 10
    assert reg[i] == "beyond"
    over = model.locator(".m-eff .u-over").bounding_box()
    px = model.locator(".m-eff").evaluate(f"el => el.chart.u.valToPos(el.chart.u.data[0][{i}], 'x')")
    model.mouse.move(over["x"] + px, over["y"] + over["height"] / 2)
    expect(model.locator(".m-eff .chart-tip")).to_contain_text(
        re.compile(r"Capability estimate \d+:\d\d /mi \(68 %: \d+:\d\d–\d+:\d\d, 95 %: \d+:\d\d–\d+:\d\d\)")
    )

    # off: no series, key, column or anchor, and it stays off
    n = len(u)
    model.locator("[data-tab=efforts] label", has_text="Capability estimate").click()
    model.wait_for_function(f"document.querySelector('.m-eff')?.chart?.u.series.length === {n - CAP_SERIES}")
    expect(head).not_to_contain_text("Level set by")
    expect(head).not_to_contain_text("Capability estimate")
    expect(table.locator("thead")).not_to_contain_text("Estimate")
    model.reload()
    model.get_by_role("tab", name="Data and Modeling", exact=True).click()
    model.get_by_role("tab", name="Best efforts").click()
    model.locator(".m-eff canvas").first.wait_for()
    expect(model.locator("[data-tab=efforts] .m-plothead").first).not_to_contain_text("Capability estimate")
    box = model.locator("[data-tab=efforts] .m-check", has_text="Capability estimate").locator("input")
    assert not box.is_checked()
