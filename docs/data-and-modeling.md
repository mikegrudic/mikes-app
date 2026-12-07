# Data and Modeling

The left column holds the fit form, the result picker and your activity library; the selected fit's
[results](fit-results.md) fill the rest. What the model is, and what its parameters mean, is in
[The model](models.md).

```{image} images/parameters.png
:alt: Data and Modeling: the fit form and library on the left, the Parameters view with the model equations
```

## Bringing in activities

**Import FIT…**
: FIT files, or zips of them as Garmin Connect exports them. Files already in the library, duplicates and files
  that cannot be read are skipped; the message after the import lists them with the reason.

**Other watches (COROS, Polar, Suunto, …)**
: Only Garmin syncs. Export FIT files and import them: on COROS, the Training Hub website's Activity List has
  **Export Data**, which emails your activities as FIT files (choose FIT, not TCX). Import the files, or a zip of
  them, as they come.
  Runs need heart rate, distance or speed, and altitude; rides need heart rate and power. Road or trail comes from
  the file's sport type; correct it with **Surface…**. The Src column (chest strap or wrist) reads fields Garmin
  writes, so it stays empty for other watches. Leave **Chest strap only** unticked, or such runs are left out.

**Sync Garmin…** (also **Garmin > Sync…**)
: Downloads new runs and virtual rides with Garmin Connect's Personal API (the `garmin` extra). The first time,
  it asks for a key, which you create under Garmin Connect > Settings >
  [Personal API token](https://connect.garmin.com/app/settings/personalApiToken). If this computer already has a
  key for Garmin's own client (in `GARMIN_PERSONAL_API_KEY` or `~/.config/garmin/connect-personal-api-key`), **Use
  this computer's key** copies it. The same dialog replaces the stored key or removes it. The key is kept in the
  profile's `secrets/` folder and never sent back to the page.

  **How far back**: **New since my latest activity** (the default: from a week before the newest activity of
  each sport; with none, a year of runs and every ride), **Since a date**, or **Everything**. Going far back
  downloads each missing activity at about a second apiece; **Stop** keeps what has arrived, and syncing again
  with the same choice carries on.

`mikes-app import-legacy`
: Copies a folder of FIT files, and optionally grade tables, into a profile. See [Command line](command-line.md).

A new session later than every session of the current fit of its sport, and of a surface and heart-rate source
that fit admits, gets its forecast error under that fit (shown in [Calibration](fit-results.md#calibration)); the
message then offers to refit the fit's newest window with it, as a warm start with bands from the jackknife.
Older sessions get no forecast and prompt no refit. After the first sync into an empty library, or one that
brings more than 10 activities from the last 90 days, the summary suggests fitting the model, with a button that
opens this tab.

## Places

The library names the town each activity starts in: in a **Place** column (shown when the window is at least
1440 pixels wide, otherwise in the Date tooltip), in the Sessions table and in a session's Activity box, with
the full address in the tooltip. A FIT file holds positions, not names, so the app asks OpenStreetMap Nominatim,
but only after you agree. [Data and privacy](data-and-privacy.md#place-names) says exactly what is sent and
when.

The first time a sync or an import brings activities with a GPS start, its message asks, with **Look up** and
**Not now**. Closing the message without either leaves the question for the first sync or import after the app
is reopened or reloaded.
**Garmin > Look up places…** asks too, until you agree, and then looks up every start not yet named. Once you
agree, new activities are looked up after each sync or import; untick **Garmin > Look up places after imports**
to stop that.

## Road and trail stretches

A trail run is often partly on road: to the trailhead, along a road between trails, through a town. With the route
finder installed (the `finder` extra, vertmaxxer), the app labels every trail run road or trail stretch by stretch
from OpenStreetMap, for [Trail offset Δ](models.md#trail-stretches-and-the-trail-offset) fits, and every route
that a search did not find, for the [Pacing Plan](pacing-plan.md#road-and-trail-on-a-route).

How
: Ways are classed by their OpenStreetMap tags. Road: streets and roads (not motorways), sidewalks and
  crossings, untagged cycleways, and anything tagged with a paved surface. Trail: paths, footways and bridleways
  with a natural or untagged surface. Dirt, counted as trail: tracks, unpaved roads, and gravel or compacted paths.
  Steps take the class around them. Every 5 m of the run, the distance to the nearest way of each class gives each
  class a cost; the cheapest sequence, each change of surface costing extra, picks the label, so a stretch changes
  surface at a junction, not wherever another way passes near. With no way within about 25 m the run is off the
  map's ways, and where the map data does not reach it is unlabelled. Such a gap up to 2 km long between two
  stretches of one surface counts as that surface (road between roads, trail between trail or dirt), so a road
  mapped a little off its line, or a tile not downloaded yet, does not break a stretch; any other gap counts as
  trail, a trail run's own surface.

When
: Once per activity, after each sync or import, after a run's surface is set to trail, and for everything not yet
  labelled when the app opens; again only when the labelling changes in a new version of the app or the map data
  of the area does. Road runs are not labelled: a road run is road throughout, whatever the map says of its park
  paths. A run's surface set back to road keeps its labels unused.

Map data
: First what is already on this computer, in vertmaxxer's cache, which route searches fill: labelling from it
  sends nothing. Areas it does not cover are downloaded as map tiles from Overpass, about 4 km square, but only
  after you agree ([Data and privacy](data-and-privacy.md#trail-maps) says exactly what is sent). The first time a
  sync or an import brings a trail run, its message asks, with **Look up** and **Not now**; **Garmin > Look up
  trail maps…** asks too, until you agree, and then downloads what the labels need. Once you agree, tiles are also
  downloaded after each sync or import; untick **Garmin > Look up trail maps after imports** to stop that. Until
  then a run's stretches outside the cached map stay trail, as do every run's without the route finder.

The labels show as a band under a run's grade in [Sessions](fit-results.md#sessions), under a fit that uses them,
and under a route's elevation profile.

## Library

**Runs** / **Rides**
: The sport shown. Choosing one also picks a fit of that sport.

**Excluded**
: Shows activities you excluded, greyed; untick to hide them.

**Filter**
: Shows only the activities whose date, type, place, heart-rate source or exclusion reason contain every word you
  type; **Esc** clears it. Hidden activities stay ticked, and the foot of the table says how many.

The columns (a click on a heading sorts by it, a second click the other way; the order is remembered):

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
: **×** for an activity you excluded, **!** for one the selection rules leave out; the tooltip says why.

The selection rules: a run needs heart rate, altitude, at least 15 minutes and the fit's surface; a ride needs
heart rate, power and at least 15 minutes; an excluded activity is never used.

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

## Fitting

**Model**
: **Built-in** (running GAP or cycling power), or a model file of your own (see
  [Writing your own model](models.md#writing-your-own-model)). A file with problems is greyed out, with the
  problems in its tooltip.

**Surface** (runs)
: **Road**, **Trail** or **Road + trail**. Road + trail fits both together with one grade curve.
  **Separate grade curves**, shown for Road + trail, gives each surface a grade curve of its own (see
  [Road and trail together](models.md#road-and-trail-together)). With it, **Trail offset Δ**, ticked by default,
  models trail runs by their [road and trail stretches](#road-and-trail-stretches) and fits trail's offset
  $\Delta_{\mathrm{t}}$ (see [the model](models.md#trail-stretches-and-the-trail-offset)).

**Cadence** (rides)
: The cadence term: **linear**, **quadratic**, **cubic** or **none**.

**Threshold p_d**
: Fits $p_{\mathrm{d}}$, the effort below which the slow stage does not build. Unticked, the default,
  $p_{\mathrm{d}} = 0$: the slow stage builds from any effort. Runs and rides each have the box, beside Surface and
  beside Cadence. For runs, holding it at 0 predicted held-out runs better over the whole history and as well over
  91 days (see [The slow-stage threshold](models.md#the-slow-stage-threshold)). Ticked for runs: as fits made before
  the option, which all fitted it.

**τ depends on HR**
: The fast time constant becomes a function of heart rate, $\tau\,\exp[\beta_\tau\,(\mathrm{HR} - 145)/10]$,
  for rising and falling heart rate alike, so $\tau$ is its value at 145 bpm. For rides it replaces
  $\tau_{\downarrow}$, the time constant of falling heart rate. Ticked by default: it predicted held-out sessions
  better, or as well, on every set of runs and rides it was checked on (see
  [A time constant that depends on heart rate](models.md#a-time-constant-that-depends-on-heart-rate)). Unticked:
  one $\tau$ (rides: and $\tau_{\downarrow}$), as fits made before the option.

**Linear on steep grades** (runs)
: The grade factor is the quadratic up to ±25 % grade and its tangent line beyond, so on steeper grades it rises at
  a constant rate instead of ever faster. Ticked by default: it predicted held-out trail runs better, steep
  stretches most, and road runs as well (see [Linear on steep grades](models.md#linear-on-steep-grades)). Unticked:
  the quadratic at every grade, as fits made before the option.

**Window**
: Which sessions count, and how much. **Boxcar**: every session in the last N days counts fully (90 days for
  runs, 120 for rides when empty). In a backtest on one runner's 64 runs, forecasting each from the runs before it, every boxcar from 30 to 365 days and every exponential τ from 30 to 180 days forecast within about 0.2 bpm of 90 days: the error is mostly in the baseline's forecast, not the window. **Exponential**: a session's weight falls off with its age as
  exp(−age / τ), with τ of N days, and sessions older than 5 τ are left out. **Every session**: all eligible
  sessions, equally.

**From**
: For a fit, no session before this date is used. For a rolling fit, the first window's end (blank: one window
  length after the first session); each window still weights the sessions its kernel covers, which may be
  earlier.

**Through**
: The last day of the window (for a rolling fit, the last window's end). Blank: today. The **×** beside each
  date clears it.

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
: Fits the window ending at **Through**, as a job shown in the status bar and under the form. A fit needs at
  least two sessions. After the fit come its checks: cross-validation (with three sessions or more), the
  comparison with fixed grade adjustments (runs) and the bootstrap. **Stop** in the status bar during the checks
  skips the rest and stores the fit (a stopped bootstrap keeps its replicates once it has 10, otherwise the
  bands come from the jackknife); during the fit itself, it stores nothing.

**Rolling fit** every N days
: The same fit on a series of window ends, N days apart (7 by default), from **From** to **Through**, for
  [Trends](fit-results.md#trends). The newest window gets a fit's checks, as a fit through that day with no From
  date. Windows already computed are reused, so a repeat recomputes only what changed. Needs a boxcar or
  exponential window.

## Results

**Result** lists the stored fits, newest first, each with its number of sessions, held-out error and date; ★
marks the current fit of its sport. A sport's first fit becomes current by itself. The current fit is the one
Predict, the Pacing Plan and Vertmaxxer use by default (in the plan: its grade adjustment, Average TAP and
heart-rate strip, see [Model](pacing-plan.md#model); in a search: its grade curves and Time at TAP, see
[Options](vertmaxxer.md#options)), and the one new sessions are forecast with.

**Set as current**, **Rename…** (an empty name gives back the automatic one) and **Delete** act on the selected
fit. A fit made with another grade window or speed source than the profile's settings says so in the list (see
[Settings](settings.md)). **Profile > Delete all fits…** deletes them all (see [Profiles](settings.md#profiles)).
