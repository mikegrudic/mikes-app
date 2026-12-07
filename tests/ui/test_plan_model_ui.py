"""The Pacing Plan's Model list and its grade adjustment's default, "The model's": without a run fit, the current
road adjustment; with one, the current fit unless another is chosen, and its own curves unless a curve is."""

import importlib.util
from pathlib import Path

import httpx
from playwright.sync_api import expect

from mikes_app.jobs.kinds import fit as fit_kind
from mikes_app.store import fits as F

TESTS = Path(__file__).resolve().parents[1]
ESC = TESTS / "data" / "Escarpment_Race.gpx"
_spec = importlib.util.spec_from_file_location("joint_jobs", TESTS / "jobs" / "test_joint_surfaces.py")
jj = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jj)


def test_the_model_list_and_the_models_curves(app, import_route, tmp_path):
    import_route(ESC)
    rid = httpx.get(app.base + "/api/p/me/routes").json()["routes"][0]["id"]
    model, curve = app.locator("select.plan-model"), app.locator(".plan-curve")
    chosen, note = curve.locator("option:checked"), app.locator(".plan-model-note")
    tap = app.locator("input.plan-target[name=tap]")
    expect(model).to_be_disabled()
    expect(model.locator("option")).to_have_text(["No run fit"])
    expect(chosen).to_have_text("Current road (Strava)")
    expect(note).to_be_hidden()

    root = tmp_path / "data"
    jj.seed_joint(root)
    win = {"kind": "single", "until": jj.UNTIL}
    one = fit_kind.run(jj.Ctx(root, {**jj.FAST, "surface": "both", "window": win}))["fit_id"]
    joint = fit_kind.run(jj.Ctx(root, {**jj.FAST, **jj.SEPARATE, "window": win}))["fit_id"]
    F.set_current(root, "me", "run", joint)
    jn, on = (F.read_meta(root, "me", f)["name"] for f in (joint, one))
    app.evaluate("() => window.mikesApp.bus.emit('fits-changed')")
    expect(model).to_be_enabled()
    fits = httpx.get(f"{app.base}/api/p/me/predict/fits?sport=run").json()["fits"]
    d = {f["id"]: f["detail"] for f in fits}  # e.g. 12 runs (6 road, 6 trail) · held-out 0.6 bpm · made …
    assert "(6 road, 6 trail)" in d[joint] and "road" not in d[one]
    cur = f"Current: {jn} ★ · {d[joint]}"
    expect(model.locator("option")).to_have_text([cur, f"{jn} · {d[joint]}", f"{on} · {d[one]}"])  # newest first
    expect(app.locator(".plan-model-detail")).to_have_text(f"{jn}: {d[joint]}")  # the names alone are alike
    expect(chosen).to_have_text("The model's: road and trail curves by stretch")
    expect(note).to_have_text(f"GAP, TAP and heart rate: {jn}, its road curve.")  # no map labels here
    expect(tap).to_be_enabled()

    url = f"{app.base}/api/p/me/routes/{rid}/plan/settings"
    model.select_option(one)
    expect(note).to_have_text(f"GAP, TAP and heart rate: {on}.")
    expect(chosen).to_have_text("The model's")
    expect(tap).to_be_disabled()  # a one-curve fit has no trail offset
    assert httpx.get(url).json()["settings"]["fit"] == one

    curve.select_option("strava")
    expect(note).to_have_text(f"GAP: Strava; TAP and heart rate: {on}.")
    curve.select_option(label="The model's")
    expect(note).to_have_text(f"GAP, TAP and heart rate: {on}.")
    assert httpx.get(url).json()["settings"]["curve"] is None

    model.select_option(label=cur)
    expect(note).to_have_text(f"GAP, TAP and heart rate: {jn}, its road curve.")
    assert httpx.get(url).json()["settings"]["fit"] is None

    # the pinned fit deleted: back to the current one
    model.select_option(one)
    expect(note).to_have_text(f"GAP, TAP and heart rate: {on}.")
    assert httpx.delete(f"{app.base}/api/p/me/fits/{one}").status_code == 200
    app.evaluate("() => window.mikesApp.bus.emit('fits-changed')")
    expect(model.locator("option")).to_have_text([cur, f"{jn} · {d[joint]}"])
    expect(note).to_have_text(f"GAP, TAP and heart rate: {jn}, its road curve.")
