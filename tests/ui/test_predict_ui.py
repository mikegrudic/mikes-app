"""Predict tab smoke tests: the live workout preview, errors by line, import, and a prediction drawn from a fit made
from synthetic runs and stored in the data root."""

import importlib.util
import json
import math
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import numpy as np
import pytest
from hrmodel.fit import fit, jackknife
from hrmodel.models import RunGapModel, quad_f
from playwright.sync_api import expect

from mikes_app.server import fmt

DATA = Path(__file__).parent.parent / "data"
FID = "20261201-070000-000001"
_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).parent / "test_model_ui.py")
model_ui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(model_ui)
OLIVE = "rgb(128, 128, 0)"


def seed_fit(root):
    """A current run fit for profile ``me``, in the layout the fits store reads."""
    fits = pytest.importorskip("mikes_app.store.fits")
    from hrmodel.sessions import make_session

    model = RunGapModel()
    theta = np.array([12.0, 45.0, 0.02, 2.3, 700.0, 4.0, 15.0, 14.0])
    rng = np.random.default_rng(0)
    sessions = []
    for i in range(8):
        t = np.arange(1200.0)
        v = np.repeat(rng.uniform(2.0, 3.8, 6), 200)
        g = 5 * np.sin(2 * np.pi * t / 400 + rng.uniform(0, 6))
        s = make_session(t, np.r_[110.0, np.full(1199, np.nan)], {"v": v, "g": g}, id=f"a{i}",
                         start=datetime(2026, 11, 1, 7, tzinfo=UTC) + timedelta(days=2 * i))  # fmt: skip
        s.hr = model.predict(theta, np.full(1200, rng.normal(60, 2)), s) + rng.normal(0, 1, 1200)
        sessions.append(s)
    f = fit(model, sessions, fix={"d": 0.02, "p_d": 2.3, "tau_w": 700.0})
    f.ensemble = jackknife(f, n_draws=200)
    d = fits.fits_dir(root, "me") / FID
    f.save(d)
    meta = {"id": FID, "sport": "run", "created": "2026-12-01T07:00:00-05:00", "name": "Synthetic",
            "window": {"kind": "single"}, "surface": "road", "heldout_rms": 3.0, "n_sessions": 8}  # fmt: skip
    (d / "meta.json").write_text(json.dumps(meta))
    fits.set_current(root, "me", "run", FID)


def open_tab(app):
    app.get_by_role("tab", name="Predict", exact=True).click()
    app.locator(".pred-text").wait_for()


def type_workout(app, text):
    app.locator(".pred-text").fill(text)


def test_typing_a_workout_shows_the_preview(app):
    open_tab(app)
    type_workout(app, "10min easy\n4x\n  3min @ 6:30/mi\n  2min jog\n")
    totals = app.locator(".pred-totals")
    totals.filter(has_text="· 9 steps").wait_for()
    assert totals.inner_text().startswith("30:00")
    assert app.locator(".pred-preview-plot canvas").count() >= 1
    assert app.locator(".pred-errors li").count() == 0


def test_run_preview_is_in_pace(app):
    open_tab(app)
    type_workout(app, "10min easy\n2min rest\n3min @ 6:30/mi\n")
    app.locator(".pred-totals").filter(has_text="· 3 steps").wait_for()
    assert app.locator(".pred-preview-label").inner_text() == "Pace (/mi)"
    plot = app.locator(".pred-preview-plot")
    plot.locator(".u-over").wait_for()
    labels = plot.evaluate(
        """el => { const u = el.chart.u, a = u.axes[1];
            return a._splits.map((v, i) => ({ text: a._values[i], y: u.valToPos(v, 'y') })).filter((t) => t.text !== ''); }"""
    )
    labels.sort(key=lambda t: t["y"])
    assert len(labels) >= 2 and all(re.fullmatch(r"\d+:\d\d", t["text"]) for t in labels), labels
    secs = [int(t["text"].split(":")[0]) * 60 + int(t["text"].split(":")[1]) for t in labels]
    assert secs == sorted(secs), labels  # the faster at the top
    y = plot.evaluate("el => el.chart.u.data[1]")
    t = plot.evaluate("el => el.chart.u.data[0]")
    assert all(v is None for x, v in zip(t, y) if 10.5 < x < 11.5)  # standing at rest: a gap, not a spike
    box = plot.locator(".u-over").bounding_box()
    app.mouse.move(box["x"] + box["width"] * 13.5 / 15, box["y"] + box["height"] / 2)
    expect(plot.locator(".chart-tip")).to_have_text(re.compile(r"^13:\d\d\nPace \(/mi\) 6:30 /mi$"))


def test_a_bad_line_shows_its_error(app):
    open_tab(app)
    type_workout(app, "10min easy\n2mi @ 250W\n5min tempo\n")
    app.locator(".pred-errors li").nth(1).wait_for()
    errors = app.locator(".pred-errors li").all_inner_texts()
    assert errors[0].startswith("Line 2:") and "watts" in errors[0]
    assert errors[1].startswith("Line 3:") and "tempo" in errors[1]
    assert app.locator(".pred-gutter .bad").all_inner_texts() == ["!2", "!3"]
    assert app.locator(".pred-preview").is_hidden()
    type_workout(app, "10min easy\n")
    app.locator(".pred-totals").filter(has_text="1 steps").wait_for()
    assert app.locator(".pred-gutter .bad").count() == 0


def test_every_pace_shows_its_unit_and_recovery_defaults_to_easy(app):
    open_tab(app)
    for name in ("easy_pace", "recovery_pace", "threshold_pace", "pace_3k", "pace_5k", "pace_10k"):
        expect(app.locator(f'.pred-side .pred-row:has(input[name="{name}"]) .pred-unit')).to_have_text("/mi")
    recovery = app.locator('.pred-side input[name="recovery_pace"]')
    expect(recovery).to_have_value("")
    expect(recovery).to_have_attribute("placeholder", "10:00")


def test_race_paces_are_kept_and_used(app):
    open_tab(app)
    fields = {k: app.locator(f'.pred-side input[name="pace_{k}"]') for k in ("3k", "5k", "10k")}
    for k, derived in (("3k", "6:52"), ("5k", "7:05"), ("10k", "7:23")):
        expect(fields[k]).to_have_attribute("placeholder", derived)
        expect(fields[k]).to_have_value("")
        why = f"Default {derived} /mi: {k} pace from threshold pace (Riegel 1.06); no current run fit"
        expect(fields[k]).to_have_attribute("title", why)
    with app.expect_response(lambda r: r.url.endswith("/predict/settings") and r.request.method == "PUT"):
        fields["5k"].fill("6:45")
        fields["5k"].press("Tab")
    app.reload()
    app.wait_for_selector("#route-list")
    open_tab(app)
    expect(fields["5k"]).to_have_value("6:45")
    expect(fields["3k"]).to_have_value("")
    expect(fields["3k"]).to_have_attribute("placeholder", "6:52")
    type_workout(app, "6x\n  1:30 @ 5k\n  1:30 jog\n")
    app.locator(".pred-totals").filter(has_text="· 12 steps").wait_for()
    assert app.locator(".pred-totals").inner_text().startswith("18:00")
    assert app.locator(".pred-errors li").count() == 0
    paces = app.locator(".pred-preview-plot").evaluate("el => el.chart.u.data[1]")
    assert min(paces) == pytest.approx(6.75)  # 6:45 /mi, the pace set for 5k


def test_import_zwo(app):
    open_tab(app)
    app.get_by_role("button", name="Import…").click()
    app.locator('.dialog input[type="file"]').set_input_files(str(DATA / "workout_sample.zwo"))
    app.get_by_role("button", name="Import", exact=True).click()
    app.locator(".pred-notes").filter(has_text="Imported Sample over-unders").wait_for()
    assert app.locator(".pred-text").input_value().startswith("10min @ 40% -> 75% 85rpm\n")
    assert app.locator(".pred-notes li").count() == 3
    app.locator(".pred-preview-label").filter(has_text="Power (W)").wait_for()


def test_predict_draws_bands_and_the_step_table(app, app_url, tmp_path):
    seed_fit(tmp_path / "data")
    app.reload()
    app.wait_for_selector("#route-list")
    open_tab(app)
    type_workout(app, "10min easy\n3x\n  3min @ 6:30/mi\n  2min jog\n5min easy\n")
    app.locator(".pred-totals").filter(has_text="8 steps").wait_for()
    app.locator(".pred-base-value").filter(has_text="±").wait_for()
    app.get_by_role("button", name="Predict", exact=True).click()
    app.locator(".pred-hr-plot canvas").first.wait_for()
    assert app.locator(".pred-steps tbody tr").count() == 8
    assert app.locator(".pred-keys .pred-key.band").all_inner_texts() == ["68 %", "95 %"]
    expect(app.locator(".pred-record-key")).to_be_hidden()  # nothing would break a record
    assert app.locator(".pred-hr-plot").evaluate("el => el.chart.spans()") == []
    assert "heat, altitude" in app.locator(".pred-excluded").inner_text()
    first = app.locator(".pred-steps tbody tr").first.locator("td").all_inner_texts()
    assert first[1] == "10min easy" and "(" in first[-2] and "–" in first[-1]
    app.locator(".pred-threshold input").fill("100")
    app.locator(".pred-threshold input").press("Enter")
    app.locator(".pred-threshold-out").filter(has_text=":").wait_for()
    assert app.locator(".pred-result-error").is_hidden()

    # the heading's grade-adjusted distance: the distance when flat, more on an incline
    title = app.locator(".pred-title")
    m = re.fullmatch(
        r"Workout · 30:00 · ([\d.]+) mi · ([\d.]+) mi grade-adjusted · average GAP (\d+:\d\d) /mi", title.inner_text()
    )
    assert m and m[1] == m[2], title.inner_text()
    theta = pytest.importorskip("mikes_app.store.fits").load_fit(tmp_path / "data", "me", FID).theta
    type_workout(app, "2mi @ 7:00/mi +4%\n")
    app.locator(".pred-totals").filter(has_text="1 steps").wait_for()
    app.get_by_role("button", name="Predict", exact=True).click()
    f4 = quad_f(*theta[5:8], 4.0)
    gap = fmt.pace(14 * 60 / (2 * 1609.344 * f4), "imperial")
    expect(title).to_have_text(f"Workout · 14:00 · 2.00 mi · {2 * f4:.2f} mi grade-adjusted · average GAP {gap}")


def efforts_curve(app, fid):
    q = {"sessions": "all", "capability": "false"}
    out = httpx.get(f"{app.base}/api/p/me/fits/{fid}/efforts", params=q).json()
    return {d: y * 60 for d, y in zip(out["x"], out["lines"][0]["y"]) if y is not None}  # s per mi


def mmss(s):
    return f"{s // 60}:{s % 60:02d}"


def test_a_step_that_would_break_a_record_is_highlighted(app, tmp_path):
    _, fid = model_ui.seed(tmp_path / "data")
    record = math.floor(efforts_curve(app, fid)[300])  # s per mi, the best for 5 min
    app.reload()
    app.wait_for_selector("#route-list")
    open_tab(app)
    # a rest around each repetition, so that no longer window joining them beats a best
    type_workout(app, f"2x\n  5min @ {mmss(record - 10)}/mi\n  5min rest\n10min easy\n")
    gutter = app.locator(".pred-gutter .warn")
    expect(gutter).to_have_text(["*2"])
    expect(gutter).to_have_css("background-color", OLIVE)
    text = re.compile(r"5:00 from 0:00 to 5:00 \(line 2\) at \d+:\d\d /mi GAP: faster than your best 5:00 GAP "
                      r"\(\d+:\d\d /mi, \d{4}-\d\d-\d\d\)$")  # fmt: skip
    expect(gutter).to_have_attribute("title", text)
    warnings = app.locator(".pred-warnings")
    longer = re.compile(r"^\* Longer than any effort on record \(\d+:\d\d\): windows past that are checked against "
                        r"the men's world records only$")  # fmt: skip
    expect(warnings.locator("li")).to_have_text([re.compile(r"^\* " + text.pattern), longer])
    expect(warnings.locator("li b").first).to_have_css("background-color", OLIVE)
    expect(warnings).to_have_attribute("title", re.compile("Best efforts under fit"))

    app.locator(".pred-base-value").filter(has_text="±").wait_for()
    app.get_by_role("button", name="Predict", exact=True).click()
    rows = app.locator(".pred-steps tbody tr")
    expect(rows).to_have_count(5)
    assert [rows.nth(i).evaluate("el => el.classList.contains('record')") for i in range(5)] == [
        True, False, True, False, False]  # fmt: skip
    cell = rows.nth(0).locator("td").nth(1)
    expect(cell).to_have_css("color", OLIVE)
    expect(cell).to_have_attribute("title", re.compile(r"^5min @ \d+:\d\d/mi: " + text.pattern))
    # both repetitions hatched on the result's charts
    for plot in (".pred-intensity-plot", ".pred-hr-plot"):
        assert app.locator(plot).evaluate("el => el.chart.spans()") == [[0, 5, "#808000"], [10, 15, "#808000"]]
    expect(app.locator(".pred-record-key")).to_be_visible()

    # a slower step: nothing flagged
    type_workout(app, "5min easy\n2x\n  5min @ 9:00/mi\n  2min jog\n")
    app.locator(".pred-totals").filter(has_text="19:00").wait_for()
    expect(gutter).to_have_count(0)
    expect(warnings).to_be_hidden()
    assert app.locator(".pred-preview-plot").evaluate("el => el.chart.spans()") == []


def test_intervals_that_together_beat_a_best_are_hatched_on_the_preview(app, tmp_path):
    _, fid = model_ui.seed(tmp_path / "data")
    best = efforts_curve(app, fid)
    # two minutes, each slower than the best for a minute, with a float between: together, faster than the best
    # for about 2:30
    rep = math.ceil(best[60]) + 2
    target = 1609.344 / (math.floor(best[149]) - 6)  # m/s over the 2:30, a few seconds per mile inside the best
    flt = math.floor(1609.344 / ((150 * target - 120 * 1609.344 / rep) / 30))
    app.reload()
    app.wait_for_selector("#route-list")
    open_tab(app)
    type_workout(app, f"10min easy\n1min @ {mmss(rep)}/mi\n30s @ {mmss(flt)}/mi\n1min @ {mmss(rep)}/mi\n5min easy\n")
    gutter = app.locator(".pred-gutter .warn")
    expect(gutter).to_have_text(["*2", "*3", "*4"])
    what = re.compile(
        r"^2:\d\d from 10:00 to 12:\d\d \(lines 2–4\) at \d:\d\d /mi GAP: faster than your best 2:\d\d GAP "
    )
    for k in range(3):
        expect(gutter.nth(k)).to_have_attribute("title", what)
    expect(app.locator(".pred-warnings li")).to_have_text([re.compile(r"^\* " + what.pattern[1:])])

    # the window hatched in olive on the pace preview, from 10:00 to 12:30
    plot = app.locator(".pred-preview-plot")
    plot.locator(".u-over").wait_for()
    assert plot.evaluate("el => el.chart.spans()") == [[10, 12.5, "#808000"]]
    olive = plot.evaluate(
        """el => { const u = el.chart.u, c = u.ctx, b = u.bbox, y = Math.round(b.top + b.height / 2);
            const share = (x0, x1) => { let n = 0, k = 0;
              for (let x = Math.round(u.valToPos(x0, 'x', true)) + 3; x < u.valToPos(x1, 'x', true) - 3; x++, k++) {
                const [r, g, bl] = c.getImageData(x, y, 1, 1).data; if (r === 128 && g === 128 && bl === 0) n++; }
              return n / k; };
            return [share(10.05, 12.45), share(1, 9)]; }"""
    )
    assert olive[0] > 0.05 and olive[1] == 0, olive  # hatched inside the window only
    # the cursor's tooltip names the record there, and not outside the window
    box = plot.locator(".u-over").bounding_box()
    tip = plot.locator(".chart-tip")
    app.mouse.move(box["x"] + box["width"] * 11.25 / 17.5, box["y"] + box["height"] / 2)
    name = r"2:\d\d at \d:\d\d /mi GAP: faster than your best 2:\d\d GAP, \d:\d\d /mi"
    expect(tip).to_have_text(re.compile(rf"^11:\d\d\nPace \(/mi\) \d:\d\d /mi\n  {name}$"))
    app.mouse.move(box["x"] + box["width"] * 5 / 17.5, box["y"] + box["height"] / 2)
    expect(tip).to_have_text(re.compile(r"^\d:\d\d\nPace \(/mi\) 10:00 /mi$"))

    # and on the heart-rate forecast's timeline, with a note under it
    app.locator(".pred-base-value").filter(has_text="±").wait_for()
    app.get_by_role("button", name="Predict", exact=True).click()
    hr = app.locator(".pred-hr-plot")
    hr.locator(".u-over").wait_for()
    assert hr.evaluate("el => el.chart.spans()") == [[10, 12.5, "#808000"]]
    expect(app.locator(".pred-record-key")).to_be_visible()
    expect(app.locator(".pred-record-key")).to_have_text(re.compile("windows that would break a record"))
    box = hr.locator(".u-over").bounding_box()
    tip = hr.locator(".chart-tip")
    app.mouse.move(box["x"] + box["width"] * 11.25 / 17.5, box["y"] + box["height"] / 2)
    expect(tip).to_have_text(re.compile(rf"^11:\d\d\nMedian \d+ bpm \(.*\)\n  {name}$"))
    app.mouse.move(box["x"] + box["width"] * 14 / 17.5, box["y"] + box["height"] / 2)
    expect(tip).not_to_have_text(re.compile("faster than"))


def test_the_workout_is_drawn_against_the_all_time_best(app, tmp_path):
    model_ui.seed(tmp_path / "data")
    app.reload()
    app.wait_for_selector("#route-list")
    open_tab(app)
    type_workout(app, "10min easy\n3x\n  3min @ 6:30/mi\n  2min jog\n")
    keys = app.locator(".pred-compare-keys .pred-key")
    expect(keys).to_have_text(["This workout", "All-time best"])
    expect(app.locator(".pred-compare-title")).to_have_text("Best GAP by duration")
    assert app.locator(".pred-compare-plot canvas").count() >= 1
    app.locator(".pred-workout").screenshot(path=str(tmp_path / "compare.png"))
    # a ride, with no ride fit: the workout alone, and why
    app.locator(".pred-workout label", has_text="Ride").click()
    type_workout(app, "10min @ 150W\n3x\n  1min @ 400W\n  1min @ 100W\n")
    expect(app.locator(".pred-compare-title")).to_have_text("Best power by duration")
    expect(keys).to_have_text(["This workout"])
    expect(app.locator(".pred-compare-keys")).to_contain_text("No Best efforts to compare with.")
