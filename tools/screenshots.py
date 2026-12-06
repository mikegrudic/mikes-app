"""Regenerate the screenshots in docs/images/ from synthetic and public data only.

Starts the app on a temporary data folder with synthetic runs (the tests' FIT writer), a rolling fit of them, the
public Escarpment race route from tests/data, and one short route search on OpenStreetMap data from the bandstand
on the Cold Spring, NY waterfront; then captures each panel with Playwright's Chromium at 1100 x 780 CSS pixels,
device scale 2, and saves optimised PNGs. Needs the test and finder extras, Chromium for Playwright and internet
access (map tiles, and the search's map and elevation data). Takes about a minute.

    env -u PYTHONPATH uv run python tools/screenshots.py [--out docs/images] [--only NAME ...] [--keep DIR]
"""

import argparse
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright
from scipy.signal import lfilter

REPO = Path(__file__).resolve().parents[1]
GPX = REPO / "tests" / "data" / "Escarpment_Race.gpx"
VIEWPORT = {"width": 1100, "height": 780}
SCALE = 2
SEARCH_START = "41.41602, -73.96122"  # the Cold Spring waterfront bandstand (OpenStreetMap way 181688703)
RUN_THETA = np.array([12.0, 45.0, 0.02, 2.3, 700.0, 4.0, 15.0, 14.0])  # k, tau, d, p_d, tau_w, a, b, c
SHOTS = ("window", "pacing-plan", "vertmaxxer", "parameters", "sessions", "best-efforts", "trends", "predict")


def fixtures():
    """The tests' synthetic FIT writer (tests/server/test_activities_api.py)."""
    spec = importlib.util.spec_from_file_location("activity_fixtures", REPO / "tests/server/test_activities_api.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(data: Path, port: int) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    argv = ["serve", "--port", str(port), "--data", str(data), "--no-browser"]
    return subprocess.Popen(
        [sys.executable, "-c", "from mikes_app.cli import main; main()", *argv],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )


def wait_up(url: str, proc: subprocess.Popen) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            if httpx.get(url + "/api/meta", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    raise RuntimeError("the server did not start")


def wait_job(api: httpx.Client, jid: str, timeout: float = 1800) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = api.get(f"/p/me/jobs/{jid}").raise_for_status().json()
        if job["status"] not in ("queued", "running"):
            if job["status"] != "done":
                raise RuntimeError(f"{job['kind']} {job['status']}: {job.get('error')}")
            return api.get(f"/p/me/jobs/{jid}/result").raise_for_status().json()
        time.sleep(1)
    raise TimeoutError(f"job {jid} did not finish")


def wobble(seed: int):
    """Recording noise as a strap gives it: a slow drift of about 2.5 bpm and a little jitter, so that errors and
    bands look like a real fit's."""
    rng = np.random.default_rng(100 + seed)

    def corrupt(t, hr, v):
        a = np.exp(-np.median(np.diff(t)) / 40.0)  # 40 s memory
        drift = lfilter([np.sqrt(1 - a * a)], [1, -a], rng.normal(0, 1, len(t)))
        return hr + 2.5 * drift + rng.normal(0, 0.8, len(t)), v

    return corrupt


def seed(api: httpx.Client) -> None:
    """Synthetic runs every other day for ten weeks, the baseline easing down as fitness grows; a rolling fit of
    them, current, with its grade adjustment published as the trail one; the Escarpment route with a plan."""
    fx = fixtures()
    rng = np.random.default_rng(1)
    first = datetime.combine(date.today() - timedelta(days=70), datetime.min.time(), UTC) + timedelta(hours=11)
    files = []
    for i in range(35):
        minutes = float(rng.choice([25, 35, 45, 60, 75, 95]))
        h = 104 - 6 * i / 34 + rng.normal(0, 1.2)
        fit = fx.synth_run(
            i, first + timedelta(days=2 * i), minutes=minutes, h=h, theta=RUN_THETA, strap_frac=1.0, corrupt=wobble(i)
        )
        files.append(("files", (f"{1000 + i}_ACTIVITY.fit", fit, "application/octet-stream")))
    out = api.post("/p/me/activities", files=files).raise_for_status().json()
    assert not out["skipped"], out["skipped"]

    params = {"sport": "run", "surface": "road", "window": {"kind": "boxcar", "days": 28}, "slow": True,
              "n_boot": 50, "grid": {"step_days": 7}}  # fmt: skip
    job = api.post("/p/me/jobs", json={"kind": "rolling_fit", "params": params}).raise_for_status().json()
    fid = wait_job(api, job["id"])["fit_id"]
    api.put("/p/me/fits/current", json={"sport": "run", "fid": fid}).raise_for_status()
    curve = api.post(f"/p/me/fits/{fid}/publish", json={"name": "My grade adjustment", "surface": "trail",
                                                         "make_current": True}).raise_for_status().json()  # fmt: skip

    with GPX.open("rb") as f:
        route = api.post("/p/me/routes", files={"file": (GPX.name, f, "application/gpx+xml")}).raise_for_status()
    rid = route.json()["id"]
    plan = {"target": {"field": "time", "text": "5:15:00"}, "fatigue_pct": 3, "curve": curve["curve"]["id"],
            "split_mode": "distance-waypoints", "colour": "grade"}  # fmt: skip
    api.put(f"/p/me/routes/{rid}/plan/settings", json=plan).raise_for_status()


# ---- capture ----------------------------------------------------------------------------------------------

PREFS = {"plan-strips": {"pace": True, "gap": True, "hr": True}, "route-view": "plots"}


def settle(page, ms=600):
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(ms)


def map_ready(page):
    page.wait_for_function(
        "() => { const m = window.mikesApp?.map?.map; return m && m.loaded() && !m.isMoving() && m.areTilesLoaded(); }",
        timeout=60000,
    )
    page.wait_for_timeout(800)  # tiles fade in


def top_tab(page, name):
    page.get_by_role("tab", name=name, exact=True).click()


def view(page, name):
    page.locator(".m-views").get_by_role("tab", name=name, exact=True).click()


def save(page, out: Path, name: str, where=None) -> None:
    """Screenshot the page, or the part ``where`` covers (a locator, or a clip rectangle), as an optimised PNG:
    256 colours, which the interface needs and the map tiles survive."""
    clip = where.bounding_box() if hasattr(where, "bounding_box") else where
    raw = out / f".{name}.raw.png"
    page.screenshot(path=str(raw), clip=clip, animations="disabled")
    img = Image.open(raw).convert("RGB")
    img.quantize(colors=256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE).save(
        out / f"{name}.png", optimize=True
    )
    raw.unlink()
    print(f"{name}.png {img.size[0]}x{img.size[1]}, {(out / f'{name}.png').stat().st_size // 1024} KB", flush=True)


def capture(url: str, out: Path, only: set) -> None:
    want = lambda n: not only or n in only
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=VIEWPORT, device_scale_factor=SCALE)
        page.add_init_script(
            "".join(f"localStorage.setItem('mikes-app:{k}', {json.dumps(json.dumps(v))});" for k, v in PREFS.items())
        )
        page.goto(url)
        page.wait_for_selector("#route-list tbody tr")

        body = page.locator(".top-tabs > .tab-body")  # everything but the title, menu and status bars

        # Routes and Planning: the Escarpment route and its plan
        page.locator(".plan-strips .strip[data-strip=hr] canvas").wait_for(timeout=120000)
        page.evaluate("window.mikesApp.map.fit()")
        map_ready(page)
        settle(page)
        if want("window"):
            save(page, out, "window")
        if want("pacing-plan"):
            # taller, so that the plots under the map (half the height at most) show every strip
            page.set_viewport_size({"width": VIEWPORT["width"], "height": 1180})
            page.evaluate("window.mikesApp.map.fit()")
            map_ready(page)
            settle(page)
            top = page.locator("#route-metrics").bounding_box()
            centre = page.locator(".routes > .centre").bounding_box()
            y = top["y"] - 4
            save(page, out, "pacing-plan", {"x": centre["x"], "y": y, "width": centre["width"],
                                            "height": centre["y"] + centre["height"] - y})  # fmt: skip
            page.set_viewport_size(VIEWPORT)
            settle(page)

        if want("vertmaxxer"):
            top_tab(page, "Routes and Planning")
            page.get_by_role("tab", name="Vertmaxxer", exact=True).click()
            find = page.locator("#route-find")
            find.locator("input[name=start]").first.fill(SEARCH_START)
            find.get_by_label("Distance", exact=True).fill("8")
            find.get_by_label("Shape").select_option("loop")
            find.get_by_label("Time limit").fill("90")
            find.locator(".finder-search").click()
            find.locator(".finder-status", has_text="Added").wait_for(timeout=15 * 60000)
            page.wait_for_function("() => !document.querySelector('#route-plan')?.classList.contains('busy')")
            # the found route on the map, and the search's progress at the end of the side panel
            page.evaluate("window.mikesApp.map.fit()")
            page.evaluate("() => { const p = document.querySelector('#route-find').closest('.tab-panel');"
                          " p.scrollTop = p.scrollHeight; }")  # fmt: skip
            map_ready(page)
            settle(page)
            save(page, out, "vertmaxxer", body)

        top_tab(page, "Data and Modeling")
        page.locator(".m-left tbody tr:not(.empty)").first.wait_for()
        if want("parameters"):
            view(page, "Parameters")
            page.locator(".m-eqmath .katex").wait_for()
            settle(page)
            save(page, out, "parameters", body)
        if want("sessions"):
            view(page, "Sessions")
            page.locator(".m-perf tbody tr", has_text="in-sample").nth(1).click()
            page.locator(".m-hr canvas").first.wait_for()
            page.locator(".m-sessstats table").wait_for()
            settle(page)
            save(page, out, "sessions", page.locator(".m-views"))
        if want("trends"):
            view(page, "Trends")
            page.locator(".m-roll canvas").first.wait_for()
            page.locator(".m-base canvas").first.wait_for()
            settle(page)
            save(page, out, "trends", page.locator(".m-views"))
        if want("best-efforts"):
            view(page, "Best efforts")
            page.locator(".m-eff canvas").first.wait_for(timeout=120000)
            page.locator(".m-efftable").wait_for()
            settle(page)
            save(page, out, "best-efforts", page.locator(".m-views"))

        if want("predict"):
            top_tab(page, "Predict")
            page.locator(".pred-fit option").first.wait_for(state="attached")
            page.locator(".pred-go").click()
            page.locator(".pred-hr-plot canvas").first.wait_for()
            settle(page)
            save(page, out, "predict", body)
        browser.close()


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=REPO / "docs" / "images", help="where the PNGs go")
    ap.add_argument("--only", nargs="*", choices=SHOTS, default=[], help="capture only these")
    ap.add_argument("--keep", type=Path, help="seed this data folder once and reuse it on later runs")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mikes-app-shots-") as tmp:
        data = args.keep or Path(tmp) / "data"
        fresh = not (data / "profiles" / "me" / "fits").is_dir()
        port = free_port()
        proc = start_server(data, port)
        url = f"http://127.0.0.1:{port}"
        try:
            wait_up(url, proc)
            if fresh:
                with httpx.Client(base_url=url + "/api", timeout=300) as api:
                    seed(api)
            capture(url, args.out, set(args.only))
        finally:
            proc.terminate()
            proc.wait(10)


if __name__ == "__main__":
    main()
