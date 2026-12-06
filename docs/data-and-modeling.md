# Data and Modeling

The left column holds the fit form, the result picker and your activity library; the selected fit's
[results](fit-results.md) fill the rest. What the model is, and what its parameters mean, is in
[The model](models.md).

```{image} images/parameters.png
:alt: Data and Modeling: the fit form and library on the left, the Parameters view with the model equations
```

## Bringing in activities

**Import FIT…**
: FIT files, or zips of them as Garmin Connect exports them. Files already in the library are skipped, and so
  are files that cannot be read; the message after the import lists them with the reason.

**Sync Garmin…** (also **Garmin > Sync…**)
: Downloads new runs and virtual rides with Garmin Connect's Personal API (the `garmin` extra). The first time,
  it asks for a key, which you create under Garmin Connect > Settings >
  [Personal API token](https://connect.garmin.com/app/settings/personalApiToken). If this computer already has a
  key for Garmin's own client (in `GARMIN_PERSONAL_API_KEY` or `~/.config/garmin/connect-personal-api-key`), **Use
  this computer's key** copies it. The same dialog replaces the stored key or removes it. The key is kept in the
  profile's `secrets/` folder and never sent back to the page.

  **How far back**: **New since my latest activity** (the default, with a week of overlap; with an empty
  library, a year of runs and every ride), **Since a date**, or **Everything**. Going far back downloads each
  missing activity at about a second apiece; **Stop** keeps what has arrived, and syncing again with the same
  choice carries on.

`mikes-app import-legacy`
: Copies a folder of FIT files, and optionally grade tables, into a profile. See [Command line](command-line.md).

When new sessions arrive while a fit of their sport is current, each gets its forecast error under that fit
(shown in [Calibration](fit-results.md#calibration)), and the message offers to refit the current fit's newest
window with them: a warm start, with bands from the jackknife. Sessions older than the current fit's newest get
no forecast and prompt no refit. After the first sync into an empty library, or one that brings more than 10
activities from the last 90 days, the summary suggests fitting the model, with a button that opens this tab.

## Places

The library names the town each activity starts in (a **Place** column, shown when the window is at least 1440
pixels wide and otherwise in the Date tooltip; the Sessions table; a session's Activity box), with the full
address in the tooltip. A FIT file holds positions, not names, so the app asks OpenStreetMap Nominatim, but only
after you agree. [Data and privacy](data-and-privacy.md#place-names) says exactly what is sent and when.

The first time a sync or an import brings activities with a GPS start, its message asks, with **Look up** and
**Not now**. Closing the message without either leaves the question for a later sync or import. **Garmin > Look
up places…** asks too, the first time, and then looks up every start not yet named. After you agree, new
activities are looked up after each sync or import; untick **Garmin > Look up places after imports** to stop that.

## Library

**Runs** / **Rides**
: The sport shown. Choosing one also picks a fit of that sport.

**Excluded**
: Shows activities you excluded, greyed; untick to hide them.

The columns:

Date, Type, Time, HR
: When the activity started, its sport and surface (road or trail, from the FIT file unless you set it), its
  duration and average heart rate.

Src
: The heart-rate source of a run: **strap** (the chest strap on at least 80 % of its heart-rate records),
  **wrist** (at most 20 %), **mixed**, or a dash when the file does not say (rides).

Place
: Where it started, once looked up.

hatched square
: Stretches of it are flagged as bad data (see [Sessions](fit-results.md#sessions)).

**!**
: **×** for an activity you excluded, **!** for one the selection rules leave out (no heart rate, no altitude,
  no power, shorter than 15 minutes); the tooltip says why.

A click on an activity opens it in [Sessions](fit-results.md#sessions). The tick box in the first column picks
activities for a fit by hand: the foot of the table says **Fit uses the N ticked** or **Fit uses the selection
rules**. **Clear ticks** clears them.

**Exclude…**
: Leaves the selected activity out of every fit, with a reason you give. **Include** takes it back.

**Surface…**
: Road or trail, overriding the FIT file, or back to **From the FIT file**.

**To routes**
: Sends the activity's GPS track, with its recorded times, to the route list on Routes and Planning, where the
  Pacing Plan can compare a plan with it (**Actual (GPX times)**).

The selection rules: a run needs heart rate, altitude, at least 15 minutes and the fit's surface; a ride needs
heart rate, power and at least 15 minutes; an excluded activity is never used.

## Fitting

**Model**
: **Built-in** (running GAP or cycling power), or a model file of your own (see
  [Writing your own model](models.md#writing-your-own-model)). A file with problems is greyed out, with the
  problems in its tooltip.

**Surface** (runs)
: **Road**, **Trail** or **Road + trail**.

**Cadence** (rides)
: The cadence term: **linear**, **quadratic**, **cubic** or **none**. **Threshold p_d** fits the slow stage's
  threshold, which is otherwise 0.

**Window**
: Which sessions count, and how much. **Boxcar**: every session in the last N days counts fully (91 days for
  runs, 120 for rides when empty). **Exponential**: a session's weight falls off with its age as
  exp(−age / τ), with τ of N days. **Every session**: all eligible sessions, equally.

**From**
: For a fit, no session before this date is used. For a rolling fit, the first window's end (blank: one window
  length after the first session); each window still weights the sessions its kernel covers, which may be
  earlier.

**Through**
: The last day of the window (for a rolling fit, the last window's end). Blank: today.

**Bootstrap**
: The number of bootstrap replicates, 200 by default (0 to 2000). With 0, the bands come from the jackknife
  instead. See [Uncertainty](models.md#uncertainty).

**Robust loss**
: Soft-L1 instead of least squares, so a few bad stretches pull the fit less.

**Hourly baselines**
: One baseline per hour of each session instead of one per session.

**Slow stage**
: Unticked holds d at 0: no slow stage.

**Chest strap only** (runs)
: Fits only runs whose heart rate is from the chest strap; the others are still scored out-of-sample, and the
  fit records the rule and how many runs it left out. Ticked by default when at least half the runs a fit could
  use are strap runs. Ticked activities are fitted whatever their source.

**Fit**
: Fits the window ending at **Through**, as a job shown in the status bar and under the form. After the fit
  come its checks: cross-validation, the comparison with fixed grade adjustments (runs) and the bootstrap.
  **Stop** in the status bar during the checks skips the rest and stores the fit (a stopped bootstrap keeps its
  replicates once it has 10, otherwise the bands come from the jackknife); during the fit itself, it stores
  nothing.

**Rolling fit** every N days
: The same fit on a series of window ends, N days apart, from **From** to **Through**, for
  [Trends](fit-results.md#trends). The newest window gets everything a fit gets (cross-validation, the comparison
  with fixed grade adjustments, the bootstrap), as a fit through that day with no From date. Windows already
  computed are reused, so a repeat recomputes only what changed. Needs a boxcar or exponential window.

## Results

**Result** lists the stored fits, newest first, each with its number of sessions, held-out error and date; ★
marks the current fit of its sport; a sport's first fit becomes current by itself. The current fit is the one
Predict and the Pacing Plan's heart-rate strip use by default, and the one new sessions are forecast with.

**Set as current**, **Rename…** (an empty name gives back the automatic one) and **Delete** act on the selected
fit. A fit made with another grade window or speed source than the profile's settings says so in the list (see
[Settings](settings.md)).
