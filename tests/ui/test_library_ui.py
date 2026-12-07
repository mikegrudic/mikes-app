"""The Model tab's activity library: a header click sorts it, the Filter box hides rows but keeps their ticks."""

import importlib.util
import os
import re
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import serve
from playwright.sync_api import expect

_spec = importlib.util.spec_from_file_location("model_ui", Path(__file__).with_name("test_model_ui.py"))
mu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mu)
fx = mu.fx

DEVILS, NYC, PARIS = (44.59049, -104.71463), (40.68925, -74.04451), (48.85837, 2.29448)
PLACES = {DEVILS: ("Devils Tower, WY", "Devils Tower, Crook County, Wyoming, United States"),
          NYC: ("New York, NY", "Liberty Island, Manhattan, New York, United States"),
          PARIS: ("Paris, France", "Tour Eiffel, Paris, Île-de-France, France")}  # fmt: skip
# (id, day, minutes, start, surface, strap share); 1004 is excluded, 1002 too short for a fit
RUNS = [("1000", 0, 24, DEVILS, "road", 1.0), ("1001", 2, 33, NYC, "trail", 0.0), ("1002", 4, 12, None, "road", None),
        ("1003", 6, 27, DEVILS, "trail", 1.0), ("1004", 8, 21, PARIS, "road", 0.0), ("1005", 10, 30, NYC, "road", 1.0)]  # fmt: skip
NEWEST = [r[0] for r in reversed(RUNS)]
LONGEST = [r[0] for r in sorted(RUNS, key=lambda r: -r[2])]


def seed(root, fit=False):
    """The runs, their places as if looked up, the trail ones and the exclusion; with a small fit if asked."""
    from mikes_app.store import places as P

    files = [(f"{a}_ACTIVITY.fit", fx.synth_run(k, fx.T0 + timedelta(days=d), minutes=m, start_ll=ll, strap_frac=f))
             for k, (a, d, m, ll, _, f) in enumerate(RUNS)]  # fmt: skip
    assert not fx.A.add_files(root, "me", files)["skipped"]
    for ll, (label, name) in PLACES.items():
        P.save(root, "me", P.cell(*ll), {"label": label, "name": name})
    for a, *_, surface, _ in RUNS:
        if surface == "trail":
            fx.A.annotate(root, "me", a, surface="trail")
    fx.A.annotate(root, "me", "1004", exclude=True, reason="fell in a creek")
    if fit:
        from mikes_app.jobs.kinds import fit as fit_kind

        params = {"ids": ["1000", "1003", "1005"], "slow": False, "n_boot": 0, "window": {"kind": "single"}}
        fit_kind.run(mu.Ctx(root, params))


@pytest.fixture
def app_url(tmp_path):
    # no place is looked up here; a lookup by mistake would find nothing listening
    yield from serve(tmp_path, {**os.environ, "MIKES_APP_NOMINATIM": "http://127.0.0.1:9"})


def open_model(page):
    page.get_by_role("tab", name="Data and Modeling", exact=True).click()
    page.locator(".m-left tbody tr:not(.empty)").first.wait_for()


def _open(app, root, fit=False):
    seed(root, fit)
    app.set_viewport_size({"width": 1100, "height": 700})
    open_model(app)
    return app


@pytest.fixture
def lib(app, tmp_path):
    return _open(app, tmp_path / "data")


@pytest.fixture
def lib_fit(app, tmp_path):
    return _open(app, tmp_path / "data", fit=True)


def order(page):
    """The ids of the library's rows, top to bottom."""
    return page.locator(".m-left tbody tr input[type=checkbox]").evaluate_all("els => els.map((e) => e.id.split('-')[2])")


def head(page, title):
    return page.locator(".m-left thead th", has_text=re.compile(f"^{re.escape(title)}"))


def row(page, aid):
    return page.locator(".m-left tbody tr", has=page.locator(f"input[id^='m-cb-{aid}-']"))


def day(aid):
    d = next(r[1] for r in RUNS if r[0] == aid)
    return (fx.T0 + timedelta(days=d)).astimezone().strftime("%Y-%m-%d")


def test_a_header_click_sorts_and_is_remembered(lib):
    assert order(lib) == NEWEST
    expect(head(lib, "Date")).to_have_text("Date ▼")
    head(lib, "Time").click()
    expect(head(lib, "Time")).to_have_text("Time ▼")
    expect(head(lib, "Date")).to_have_text("Date")
    assert order(lib) == LONGEST
    head(lib, "Time").click()
    expect(head(lib, "Time")).to_have_text("Time ▲")
    assert order(lib) == LONGEST[::-1]
    # the arrow keys follow the order shown
    row(lib, LONGEST[-1]).click()
    lib.keyboard.press("ArrowDown")
    expect(row(lib, LONGEST[-2])).to_have_class(re.compile("highlighted"))
    # ties keep the newest first, whichever way; the type alphabetically
    head(lib, "Type").click()
    assert order(lib) == ["1005", "1004", "1002", "1000", "1003", "1001"]
    head(lib, "Type").click()
    assert order(lib) == ["1003", "1001", "1005", "1004", "1002", "1000"]
    # the flag column: the excluded run, then the flagged one; those with no mark last either way
    head(lib, "!").click()
    assert order(lib) == ["1004", "1002", "1005", "1003", "1001", "1000"]
    head(lib, "!").click()
    assert order(lib) == ["1002", "1004", "1005", "1003", "1001", "1000"]
    head(lib, "Time").click()
    head(lib, "Time").click()
    lib.reload()
    open_model(lib)
    expect(head(lib, "Time")).to_have_text("Time ▲")
    assert order(lib) == LONGEST[::-1]


def test_rows_without_a_place_sort_last_either_way(lib):
    lib.set_viewport_size({"width": 1500, "height": 700})  # room for the Place column
    head(lib, "Place").click()
    assert order(lib) == ["1003", "1000", "1005", "1001", "1004", "1002"]
    head(lib, "Place").click()
    assert order(lib) == ["1004", "1005", "1001", "1003", "1000", "1002"]


def test_the_filter_matches_what_the_row_says(lib):
    box = lib.get_by_placeholder("Filter")
    count = lib.locator(".m-left .m-count")
    assert "date, type, place, heart-rate source or exclusion reason" in box.get_attribute("title")
    expect(count).to_have_text("6 runs")
    cases = {
        "trail": ["1003", "1001"],  # the type
        "devils": ["1003", "1000"],  # the place as shown
        "wyoming": ["1003", "1000"],  # the place's full name, in its tooltip
        "Trail  WY": ["1003"],  # every word, in any case
        day("1002"): ["1002"],  # the date
        "strap": ["1005", "1003", "1000"],  # the heart-rate source
        "creek": ["1004"],  # the exclusion's reason
    }
    for text, want in cases.items():
        box.fill(text)
        expect(count).to_have_text(f"{len(want)} of 6 runs")
        assert order(lib) == want, text
    box.fill("zzz")
    expect(lib.locator(".m-left tbody tr.empty")).to_have_text("No runs match the filter.")
    expect(count).to_have_text("0 of 6 runs")
    box.fill("road")
    lib.locator(".m-left label", has_text="Excluded").click()
    expect(count).to_have_text("3 of 5 runs (1 excluded hidden)")
    assert order(lib) == ["1005", "1002", "1000"]
    box.press("Escape")
    expect(box).to_have_value("")
    expect(count).to_have_text("5 runs (1 excluded hidden)")


def test_ticks_outlast_the_filter_and_the_fit_uses_them_all(lib_fit):
    lib = lib_fit
    note = lib.locator(".m-left .m-checked")
    ticked = ["1000", "1001", "1003", "1005"]
    for aid in ticked:
        row(lib, aid).locator(".m-cb label").click()
    expect(note).to_have_text("Fit uses the 4 ticked")
    # an open session stays open when the filter hides its row
    row(lib, "1005").click()
    head_line = lib.locator(".m-sesshead")
    expect(head_line).to_contain_text(day("1005"))
    box = lib.get_by_placeholder("Filter")
    box.fill("devils")
    assert order(lib) == ["1003", "1000"]
    expect(note).to_have_text("Fit uses the 4 ticked (2 hidden by the filter)")
    expect(head_line).to_contain_text(day("1005"))
    lib.locator(".m-form input[type=number]").nth(1).fill("0")  # bootstrap replicates
    lib.locator(".m-form select[name=kind]").select_option("single")  # the fixture's runs are from Sept 2026
    with lib.expect_request(lambda r: r.method == "POST" and r.url.endswith("/jobs")) as req:
        lib.get_by_role("button", name="Fit", exact=True).click()
    assert sorted(req.value.post_data_json["params"]["ids"]) == ticked
    lib.wait_for_function("document.querySelectorAll('.m-fitsel option').length === 2", timeout=120_000)
    box.press("Escape")
    for aid in ticked:
        expect(row(lib, aid).locator("input[type=checkbox]")).to_be_checked()
    expect(note).to_have_text("Fit uses the 4 ticked")
