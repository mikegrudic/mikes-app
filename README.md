# Mike's App

Heart-rate model fitting, HR prediction, pacing plans and max-gain route finding in one app on your own machine.
The compute runs in a local Python server. The interface is HTML, shown in the app's own window by the
operating system's web view (WKWebView on macOS, WebView2 on Windows, WebKitGTK or Qt on Linux), so no browser
application is involved; `mikes-app serve` offers the same pages to a browser or a phone instead.

- **Routes**: a map and linked elevation profile shared by two panels. **Pacing Plan** paces a route (target time,
  GAP or pace; fatigue, technical sections, a choice of grade adjustment) and gives confidence intervals on splits when
  the grade adjustment carries uncertainty. Its up/down bias shifts effort between climbs and descents without changing the
  grade model: GAP figures stay unbiased, so the bias shows as slower or faster GAP on the climbs than on the
  descents. **Vertmaxxer** runs [vertmaxxer](https://github.com/mikegrudic/vertmaxxer) searches for the route
  with the most climbing, drawn live, and puts the result in the route list; its pacing plan starts as the search
  scored it (the search's elevation, its road and trail grade adjustments, and the GAP or pace of a time budget).
- **Model**: fits a personal heart-rate model to your runs or rides, shows parameters and baseline trends with
  error bands, lets you inspect the model against any session, and publishes the fitted grade adjustment for the
  planner and the route finder. The library's **Src** column gives each run's heart-rate source: strap (the chest
  strap on at least 80 % of its heart-rate records), wrist (at most 20 %) or mixed, or a dash when the file does
  not say (rides); a session's statistics repeat it. **Chest strap only** fits strap runs alone; the others are still scored out-of-sample, and the
  fit records the rule and how many runs it left out; it is ticked by default when at least half the runs a fit
  could use are strap runs. A **Rolling fit** fits the same window at a series of end dates, and its newest window
  gets everything a fit gets (cross-validation, the comparison with fixed grade adjustments, the bootstrap), as a fit through
  that day with no From date: for a rolling fit, From is the first window's end. In **Sessions**, a drag across a session's plots selects a stretch to zoom to or
  to flag as bad data (a strap dropout, a GPS spike); flagged stretches are hatched, listed beside the plots and
  kept with the activity, and every fit made afterwards leaves them out, restarting the modeled heart rate at the
  measured value after each. A fit records the stretches it left out; a session whose flags have changed since is
  marked "flags differ" until you refit. Samples no person produces (a heart rate outside 30–250 bpm; on a run, a
  speed over 12.5 m/s or a grade steeper than 100 %) are found automatically and left out the same way, with 5 s
  either side; they are hatched in maroon and listed as automatic, with the value that gave them away. Beside the
  plots, above the fit's errors, the session's own numbers (distance, moving and elapsed time, pace and GAP under
  the selected fit, gain and loss, heart rate, cadence; for rides power and work) leave the flagged stretches out.
  **Best efforts** draws the best sustained effort against duration, from 5 s to hours: for rides the power curve, with
  a constant-work reference curve and work against duration; for runs the best grade-adjusted pace, under the selected
  fit's grade factor (past the grades the fit covers, Strava's grade adjustment scaled to meet it, as for a published one) and
  with bands from its parameter draws. It covers every session of the sport that is not excluded (for runs, of one
  surface: road, trail or all, starting from the fit's), over all dates, the selected fit's date range, typed dates, or
  exactly the sessions the fit used, with an optional second set to compare (for example the fit's sessions against
  everything). No window spans a pause, a recording gap or a flagged stretch, and a click on a point opens the session
  that set it, zoomed to that stretch, so a bogus record can be flagged. Each curve is drawn monotone (at each duration,
  the best effort held that long or longer) over the observed one; untick **Monotone** to draw the observed curve alone,
  with its own bands. From the monotone curve a table, saved as CSV, gives the time and pace in which runs covered
  standard race distances, grade-adjusted (flat-equivalent, not race results), or the best power at standard durations
  for rides.
- **Predict**: forecasts heart rate, with bands, for a workout you type or import, or for a route with its plan.

Under the map, **Plots** and **Splits** are tabs. Each plot has a checkbox that shows or hides it and a button that
fills the screen with it; for a route recorded with times, **Actual (GPX times)** draws the recorded pace over the
plan's and adds the recorded times and GAP to the splits. **Heart rate** (off until ticked, and computed only while
shown) is the Predict tab's forecast for the plan on screen, with its defaults: the current run fit and the trend
baseline for today. The split table sorts by any column and saves as CSV. The
thin bars under and beside the map fold the lower half and the side panel away, leaving the map.

**Profile → Settings…** holds the profile's smoothing lengths: the route elevation smoothing (planner and route
list), the vertmaxxer search smoothing, and the running model's grade window; and the running model's speed source,
the change in distance over ±2 s or the watch's own speed, which lags grade by a few seconds. A stored fit keeps the
grade window and speed source it was made with (fits from before the choice existed used the watch's speed). Every chart shows the values under its cursor in a tooltip beside it, with the
interval where the chart draws a band; on the Model and Predict charts a drag zooms (on a session's plots, from
the menu the drag opens) and a double-click shows everything again.

Running speed is always shown as pace, per mile or km by the profile's units, and grade-adjusted speed as GAP: the
Sessions plots of a run, the steady-state heart rate against flat-ground pace in **Parameters**, the plan, Best efforts
and the Predict preview. Pace axes put the faster pace at the top (on the right for the steady-state curve). A planned
pace is drawn however slow; a recorded one breaks only where the runner stopped: a pause in the recording, or a speed
under 0.2 m/s (134 min/mi, 83 min/km), within the noise of standing still. A pace axis fits the bulk of the values and
any stretch of more than 1 % of them; the rare values beyond it are joined over by the line, and the cursor still
reads them.

## Install

```
python -m venv .venv
.venv/bin/pip install -e ".[test]"
.venv/bin/pip install "vertmaxxer @ git+https://github.com/mikegrudic/vertmaxxer"   # route finder
.venv/bin/playwright install chromium                                              # only for the browser tests
```

The HR-model engine is the separate [hrmodel](https://github.com/mikegrudic/hrmodel) package, installed as a
dependency. To work on it or on vertmaxxer alongside the app, install your checkout over it:

```
.venv/bin/pip install -e ~/code/hrmodel -e ~/code/vertmaxxer
```

The window comes from [pywebview](https://pywebview.flowrl.com/), installed as a dependency. macOS needs nothing
more; Windows needs the WebView2 runtime (part of Windows 11); Linux needs `pip install "pywebview[gtk]"` with the
system's GTK and WebKit2GTK (Debian: `gir1.2-webkit2-4.1`), or `pip install "pywebview[qt]"`.

If your shell exports `PYTHONPATH`, run the commands below with `env -u PYTHONPATH` so the virtual environment
is the only source of packages.

## Run

```
.venv/bin/mikes-app
```

This starts the server on `127.0.0.1:8765` and opens the app in its own window, which keeps its size and position
from one run to the next. Closing the window (or quitting) stops the server; jobs already running, such as a fit or
a route search, carry on in their own processes, and the next start picks them up. If port 8765 is busy, the window
uses a free port; the web view keeps the app's preferences (map view and layers, typed workouts, panel layout) per
port, so there they start empty. `--port` chooses the port. Running `mikes-app` again while it is open opens a
second window on the same server.

In the window:

- **View > Reload** (Cmd+R) loads the pages afresh, e.g. after updating the app; a change to the Python code needs a
  restart instead.
- Saving a file (GPX, course, CSV) asks where, with the system's Save dialog; links to other sites open in your
  browser.
- **My location** is not available: the system gives the window no location. Use **Go to…** or **Pick on map**.

`.venv/bin/mikes-app serve` runs the server without a window and opens the app in your browser (`--no-browser` to
not); `--host` and `--port` choose where it listens.

Data lives in `~/mikes-app-data/` (override with `--data` or `MIKES_APP_HOME`), as plain files under
`profiles/<profile>/`; the window's size and position are kept in `window.json` there.

Bring in activities by any of:

- **Model > Import FIT…** in the app.
- **Garmin > Sync…** (or **Sync Garmin…** on the Model tab), which downloads new runs and virtual rides with
  Garmin Connect's Personal API (`pip install -e ".[garmin]"`). The first time, it asks for a key, created under
  Garmin Connect > Settings > [Personal API token](https://connect.garmin.com/app/settings/personalApiToken); if
  this computer already has one for Garmin's own client (`GARMIN_PERSONAL_API_KEY` or
  `~/.config/garmin/connect-personal-api-key`), one click copies it. The same dialog replaces or removes the key.
  The key is stored in the profile's `secrets/` folder and is never sent back to the browser.
  **How far back** is new since the latest activity in the library (the default: a week of overlap; with an
  empty library, a year of runs and every ride), since a date, or everything. Going far back downloads each missing
  activity at about a second apiece; Stop keeps what has arrived and syncing again with the same choice carries on.
  Sessions older than the current fit's newest get no forecast error and prompt no refit. After the first sync into
  an empty library, or one that brings more than 10 activities from the last 90 days, the summary suggests fitting
  the model in Data and Modeling and has a button that opens it.
- A folder of FIT files, and optionally existing grade tables:

  ```
  .venv/bin/mikes-app import-legacy --runs DIR --rides DIR [--road-table FILE] [--trail-table FILE]
  ```

**Places.** The Model tab names the town each activity starts in (a **Place** column in the library, shown when the
window is at least 1440 pixels wide and otherwise in the Date tooltip; in the Sessions table; and in a session's
Activity box), with the full address in the tooltip. A FIT file holds positions, not place names, so the app asks
[OpenStreetMap Nominatim](https://nominatim.org/release-docs/latest/api/Reverse/) (nominatim.openstreetmap.org):

- **What is sent**: the activity's first GPS position, rounded to 3 decimals (about 100 m), with fixed parameters
  (format, zoom level, language) and the app's name and version as User-Agent. Nothing else: no activity id, name,
  time or profile detail. Indoor and virtual activities have no start position and send nothing.
- **When**: only after you agree once. The first time a Garmin sync or FIT import brings activities with a GPS
  start, its message asks, with **Look up** and **Not now**; closing the message without either leaves the question
  for a later sync or import (at most once per page load). **Garmin > Look up places…** asks too, the first time.
  Agreeing runs a lookup job (Stop keeps what has arrived; running it again carries on), and from then on the starts of new
  activities are looked up after each Garmin sync or FIT import. Requests go one per second at most, together with
  the map's **Go to** search. Listing activities never sends anything.
- **Kept**: `profiles/<profile>/places.json`, one entry per rounded start with its short label, full name and the
  date looked up, so no start is asked about twice. A start with no place there is asked again after 90 days, a
  failed one after 7. If Nominatim refuses (HTTP 429 or 403), errs or cannot be reached, the job stops with a message
  and places stay blank until the next run.
- **Leaving it off**: answer **Not now** (the question is then never asked again; the menu item still works, after
  its explanation), or never agree, and nothing is sent; untick **Garmin > Look up places after imports** to stop the
  automatic lookups (the next **Look up places…** asks again). `MIKES_APP_NOMINATIM` points the app at another
  Nominatim server, such as a self-hosted one, for both lookups and **Go to**.

## On a phone

The same pages work in a phone's browser. To reach your machine from one, and to use **My location** in the route
finder (browsers release location only to HTTPS pages), put both devices on a private network that provides HTTPS,
such as Tailscale's `serve` feature pointed at port 8765, and run `mikes-app serve` on the machine; while the window
is open on port 8765, its server answers the phone too. There are no logins: anyone who can reach the address can
use the app, so do not expose it to the open internet.

## Models

The built-in models are hrmodel's running (speed and grade) and cycling (power and cadence) models. To try your
own, put a `.py` file defining `MODEL` (an `hrmodel.models.HRModel`) in `~/mikes-app-data/models/`; it then
appears in the Model tab. `hrmodel.models.check_model` reports what a model is missing. To name the parameters
and derived quantities in the app's tables and charts, give `MODEL` an attribute `labels`, a dict mapping each name to
`(label, unit)`, e.g. `{"recovery": ("Recovery rate", "bpm/min")}`; names without one show the app's own label or
the bare name. For a fit made with a built-in model, the Parameters view shows the model's equations (rendered with
KaTeX), each parameter's fitted value, 68 % interval and unit, and the typical per-session baseline; every parameter
keeps one colour in the equations, the tables and the Trends plots. A model file gets the panel by giving `MODEL` an
attribute `latex`, a list of equation lines in which `@name` stands for parameter `name` (`@h` for the baseline),
e.g. `[r"\mathrm{HR}_{\mathrm{eq}} &= @h + @k\,v"]`.

## Test

```
.venv/bin/pytest                             # everything that needs no private data and no internet
.venv/bin/pytest -m "local or not local"     # also tests that read private fixtures in tests/local/, and slow ones
```

Fixtures derived from real activities live only in `tests/local/`, which git ignores.
`tests/tools/make_pacing_goldens.py` and `make_model_goldens.py` regenerate regression fixtures from the scripts
this app replaced.
