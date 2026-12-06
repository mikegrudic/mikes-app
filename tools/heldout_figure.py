"""Draw one run's held-out prediction, as the Sessions view computes it, for the README and the docs.

Starts the app on the data folder given (the server writes caches into it, so give it a copy), finds the run on the
date given and the fit (by default the current fit of its sport), checks the run is in the fit and the fit was
cross-validated, and draws the measured heart rate with the fit's held-out line, their difference, and the run's
pace and grade, with the app's own charts. Needs the test extra and Chromium for Playwright.

    env -u PYTHONPATH uv run python tools/heldout_figure.py --data COPY --date 2026-11-11 [--fit ID] [--out PNG]
"""

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

import httpx
from PIL import Image
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from screenshots import free_port, start_server, wait_up

REPO = Path(__file__).resolve().parents[1]
WIDTH = 1100  # CSS pixels, captured at device scale 2 like the other screenshots

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="vendor/98css/98.css"><link rel="stylesheet" href="vendor/uplot/uPlot.min.css">
<link rel="stylesheet" href="css/app.css"><link rel="stylesheet" href="css/model.css">
<style>
  body { overflow: visible; background: #008080; padding: 0; }
  #fig { width: %(width)dpx; }
  #fig .window-body { margin: 6px 8px 8px; }
  .strip { margin-top: 4px; } .m-plothead { margin-bottom: 1px; }
</style></head><body>
<div class="window" id="fig">
  <div class="title-bar"><div class="title-bar-text">%(title)s</div></div>
  <div class="window-body">
    <div class="strip"><div class="m-plothead"><span class="m-plottitle">Heart rate, bpm</span><span class="m-keys">
      <span class="m-key"><i class="m-swatch line" style="--c:#000"></i>Measured</span>
      <span class="m-key"><i class="m-swatch line" style="--c:#000080"></i>Held out</span></span></div><div id="hr"></div></div>
    <div class="strip"><div class="m-plothead"><span class="m-plottitle">Held out − measured, bpm</span></div>
      <div id="res"></div></div>
    <div class="strip"><div class="m-plothead"><span class="m-plottitle">%(pace_label)s</span></div><div id="pace"></div></div>
    <div class="strip"><div class="m-plothead"><span class="m-plottitle">%(grade_label)s</span></div><div id="grade"></div></div>
  </div>
</div>
<script type="application/json" id="data">%(data)s</script>
<script type="module">
  import { chart, VGA } from './js/chart.js';
  const s = JSON.parse(document.getElementById('data').textContent);
  const x = { format: s.t_format, bare: true };
  const t = s.t_min;
  chart(document.getElementById('hr'), { height: 300, x, y: { format: s.hr_format },
    series: [{ label: 'Measured', color: VGA.black }, { label: 'Held out', color: VGA.navy, width: 2 }],
    data: [t, s.hr, s.heldout] });
  chart(document.getElementById('res'), { height: 100, x, y: { format: s.residual_format, minTicks: 3 },
    series: [{ label: 'Held out − measured', color: VGA.maroon }, { label: 'zero', color: VGA.gray, dash: [2, 2] }],
    data: [t, s.residual_heldout, t.map(() => 0)] });
  chart(document.getElementById('pace'), { height: 110, x, y: { minTicks: 3, ...s.inputs_axis },
    series: [{ label: s.pace.label, color: VGA.gray, format: s.pace.format }], data: [t, s.pace.values] });
  chart(document.getElementById('grade'), { height: 110, x: { label: 'minutes', format: s.t_format },
    y: { minTicks: 3 }, series: [{ label: s.grade.label, color: VGA.olive, format: s.grade.format }],
    data: [t, s.grade.values] });
  document.body.dataset.ready = '1';
</script></body></html>"""


def find_run(api: httpx.Client, pid: str, day: str) -> dict:
    runs = [a for a in api.get(f"/p/{pid}/activities?sport=run").json()["activities"] if a["date_str"][:10] == day]
    if len(runs) != 1:
        raise SystemExit(f"{len(runs)} runs on {day}; expected one: {[a['id'] for a in runs]}")
    return runs[0]


def numbers(s: dict) -> dict:
    return {r["label"]: r["value"] for r in s["numbers"]}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data", type=Path, required=True, help="a data folder; the server writes caches into it")
    ap.add_argument("--profile", default="me")
    ap.add_argument("--date", required=True, help="the run's local date, YYYY-MM-DD")
    ap.add_argument("--fit", help="fit id (default: the current run fit)")
    ap.add_argument("--out", type=Path, default=REPO / "docs" / "images" / "heldout.png")
    args = ap.parse_args(argv)
    port = free_port()
    proc = start_server(args.data, port)
    url = f"http://127.0.0.1:{port}"
    try:
        wait_up(url, proc)
        api = httpx.Client(base_url=url + "/api", timeout=600)
        pid = args.profile
        run = find_run(api, pid, args.date)
        fid = args.fit or api.get(f"/p/{pid}/fits").json()["current"]["run"]
        fit = api.get(f"/p/{pid}/fits/{fid}").raise_for_status().json()
        s = api.get(f"/p/{pid}/fits/{fid}/sessions/{run['id']}").raise_for_status().json()
        if s["status"] != "in-sample" or s["heldout"] is None:
            raise SystemExit(
                f"run {run['id']} is {s['status']} under fit {fid}, held-out line: {s['heldout'] is not None}"
            )
        rms = numbers(s)["Held-out RMS error"]
        inputs = {i["key"]: i for i in s["inputs"]}
        kind = re.fullmatch(r"(\w+) \((\w+)\)", run["type_str"])  # "Run (road)"
        what = f"{kind[2].capitalize()} {kind[1].lower()}" if kind else run["type_str"]
        title = f"{what} of {date.fromisoformat(args.date):%-d %B %Y}, held out: error {rms} RMS"
        data = {k: s[k] for k in ("t_min", "hr", "heldout", "residual_heldout", "t_format", "hr_format",
                                  "residual_format", "inputs_axis")}  # fmt: skip
        data |= {"pace": inputs["pace"], "grade": inputs["grade"]}
        html = PAGE % {"width": WIDTH, "title": title, "data": json.dumps(data).replace("</", "<\\/"),
                       "pace_label": inputs["pace"]["label"], "grade_label": inputs["grade"]["label"]}  # fmt: skip
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": WIDTH + 40, "height": 900}, device_scale_factor=2)
            page.route(url + "/__heldout.html", lambda r: r.fulfill(status=200, content_type="text/html", body=html))
            page.goto(url + "/__heldout.html")
            page.wait_for_selector("body[data-ready='1']")
            page.wait_for_timeout(500)
            raw = args.out.with_suffix(".raw.png")
            page.locator("#fig").screenshot(path=str(raw))
            browser.close()
        Image.open(raw).convert("RGB").quantize(256, method=Image.Quantize.FASTOCTREE).save(args.out, optimize=True)
        raw.unlink()
        print(f"fit {fid}: {fit['meta']['name']}; run {run['id']} ({run['date_str']}, {run['type_str']})")
        print(
            f"held-out RMS {rms}; wrote {args.out} ({Image.open(args.out).size}, {args.out.stat().st_size // 1024} KB)"
        )
    finally:
        proc.terminate()
        proc.wait(10)


if __name__ == "__main__":
    main()
