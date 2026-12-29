# Fit results

The views beside the fit form show the fit chosen under **Result**. Their charts show the values under the
cursor in a tooltip, with the interval where a band is drawn. A drag across a chart zooms to that stretch (in
Sessions, a menu offers it), and a double-click shows everything again. [The model](models.md) defines the terms
used here: baseline, effort, grade factor, trail offset, held-out error.

## Parameters

**Model equations**
: The fitted model's equations, beside each parameter's symbol, fitted value, 68 % interval and unit. Each
  parameter keeps one colour here, in the tables and in [Trends](#trends); hovering a symbol in the equations
  names its parameter. The notes under the equations give the model's units, how many baselines there are and
  their range, and which parameters were held rather than fitted. Shown for the built-in models, and for a model
  file that gives its equations (see [Writing your own model](models.md#writing-your-own-model)). The ▼ button
  folds the panel.

**Fit**
: What the fit was: its model, sport and surface, window, grade window and speed source (runs), heart-rate
  source rule, sessions and their dates, effective number of sessions (what the window's weights are worth in
  equal sessions), loss, parameters held fixed, the ensemble behind the bands (its parameter draws: from the
  bootstrap or the jackknife, and how many), the held-out error, and any check a Stop cut short.

**Held-out error against fixed grade adjustments** (runs)
: Cross-validated errors of the fitted model beside the same model with Strava's, Garmin's or no grade
  adjustment: RMS, median absolute error, and the difference from the fitted one. A positive difference means
  the fixed adjustment predicts your heart rate worse. A fit with separate grade curves (Road + trail) adds the
  RMS on road and on trail runs.

**Parameters**
: Each parameter's value, standard deviation and 68 % interval. [The model](models.md#parameters) says what each
  one means. With **Trail offset Δ**, $\Delta_{\mathrm{t}}$, the trail offset on trail stretches, is a parameter
  like the others, with its interval from the bootstrap. The grey line under it is what trail runs' baselines add
  beyond it, matched by date as below (see [the model](models.md#trail-stretches-and-the-trail-offset)).

**Derived quantities**
: Numbers that are easier to read than the parameters, at the typical baseline (the weighted median of the
  sessions' baselines). For runs: the steady heart rate at 10:00 and 8:00 per mile GAP, the rise between them, the
  share of that rise on the fast timescale, and the grade factor at ±5 % and ±10 %. For rides: the steady heart
  rate at 150, 200 and 250 W, the rise from 200 to 250 W and its fast share.

  A fit with separate grade curves gives the run quantities twice: on road, at the road runs' typical baseline,
  and on trail, the **trail offset** above it. It also gives the offset itself: the weighted median of each trail
  run's baseline minus the road runs' trend at its date, with a bootstrap interval (see
  [the model](models.md#road-and-trail-together)). A note under the table says how it was found. With
  $\Delta_{\mathrm{t}}$, trail's quantities include it, and the offset moves to the line under
  $\Delta_{\mathrm{t}}$ among the parameters.

**Steady-state heart rate**
: The heart rate the model settles at for each flat-ground pace (runs) or power (rides), at the typical baseline,
  with 68 % and 95 % bands. For a fit with separate grade curves, on road at the road runs' typical baseline; on
  trail it is the trail offset higher.

The bands are approximate: with a few dozen sessions their width is itself uncertain by 15 to 20 %.

## Sessions

```{image} images/sessions.png
:alt: The Sessions view: every session's errors, and one session's heart rate, error, pace and grade
```

The table lists every session of the fit's sport with its errors under the fit: **RMS** and **Mean** (model
minus measured), **Held-out** (the cross-validated error, for sessions in the fit), **Alone** (the error of the
session [fitted alone](#a-session-fitted-alone), for sessions in the fit), the session's **Baseline**,
the number of stretches flagged as **Bad**, and **Sample**: **in-sample** (in the fit, with its own fitted
baseline) or **out-of-sample** (not in the fit: only its baseline was fitted, with the fit's parameters held).
Every session is scored after its first 2 minutes. A click on a heading sorts by it; a click on a row plots the
session.

The plots, one above the other on one time axis:

Heart rate
: Measured, the model, the held-out model (its parameters refitted without this session's cross-validation
  fold), and the session fitted alone.

Error
: Model minus measured, held-out minus measured, and alone minus measured.

Inputs
: For runs, pace and GAP, and grade; for rides, the power and cadence the model reads. Under a fit with
  **Trail offset Δ**, a trail run's grade plot carries a thin band along its bottom: grey where OpenStreetMap puts
  the run on road, green on trail and brown on dirt (counted as trail). Where the map shows no way or has no data,
  the band is half as tall, in the colour of the surface the fit counts it as (see
  [Road and trail stretches](data-and-modeling.md#road-and-trail-stretches)). GAP takes each stretch's curve.

Beside the plots, **Activity** gives the session's own numbers: distance, moving and elapsed time, pace and GAP
under the selected fit, gain and loss, heart rate, heart-rate source and surface (for rides, power and work),
leaving flagged stretches out. A stretch found automatically for heart rate alone (out of range, or off the chest
strap's reading) is left out of the heart rate only. **Send to routes** puts the activity on the route list.
**This session** gives its status, errors, baseline, weight in the fit and from when it is scored. The ▶ handle
folds this column away.

**Records**, under those numbers, gives a medal for each length at which the session beat every earlier session,
as Strava does: its best for the length against the best of every session that started before it. The lengths are
Strava's for cycling power: 5, 15 and 30 s; 1, 2, 3, 5, 8, 10, 15, 20, 30 and 45 min; 1 and 2 h. Runs count from
1 min, in GAP under the selected fit: over shorter windows the grade, measured over tens of metres, and GPS
distance are too rough, and the grade factor, fitted at training intensity, is stretched to a sprint. The sessions
compared are those Best efforts uses, runs of the fit's surface; an excluded session has none, and the first
effort of a length is a record. A medal's tooltip gives the effort and the best it beat; a click zooms the plots
to it. The first look under a new fit reads every earlier session, so the medals can come a moment after the rest.

**Share image…** (a run, under a run fit) saves a picture of the run to post, 1080 by 1350 pixels and named after
its date and place. It holds the numbers from **Activity**, its records, the model's error on the run, the fit's
name, and three plots against distance:

- heart rate, measured and modeled (the held-out line where cross-validation made one). The axis leaves out the climb
  from resting heart rate at the start. It spans the 1st to the 99.5th percentile of the heart rate, counted from the
  first time it reaches its 10th percentile, or from 2 minutes if later;
- elevation;
- pace and GAP, each averaged over 10 seconds of moving time, so that strides show and stops leave no dip. The axis
  reaches the fastest pace held for 6 seconds; a walking break may run off its slow end.

Stretches flagged as bad data are left out of the heart rate and the pace.

**Laps**, under **Activity** when the watch recorded two or more (lap button or auto lap), gives each lap's distance,
pace, GAP, grade (net climb ÷ distance), heart rate and gain, counted as **Activity** counts them; a lap holds the
records from its start to the next lap's, so the laps' distances and times add up to the activity's. In a run with
laps, GAP here and in **Activity** takes the grade fitted within each lap: the ±window never reaches across a lap
press, so a repeat's turnaround is not smoothed into the climb (on 1-minute repeats that window made the climbs
about 4 % too easy). The plots, the fits and Best efforts keep the grade fitted across lap presses. A lap's
tooltip gives its moving time; a click zooms the plots to it. **Laps image…** (a run, under a run fit) saves the
table, with each lap's time, as a picture 1080 pixels wide and as tall as its rows need.

When the selected fit is of the other sport, the statistics still show but the session is not plotted; opening a
session from the library picks the current fit of its sport.

### Flagging bad data

A drag across any of the plots selects a stretch and opens a menu: **Zoom to** that stretch, or **Flag as bad
data…** with an optional reason (a strap dropout, a GPS spike). Flagged stretches are hatched in grey, listed
under **Flagged as bad data**, and kept with the activity; **Remove** uses a stretch again.

Every fit made afterwards leaves flagged stretches out, restarting the modeled heart rate at the measured value
after each. A fit records the stretches it left out, so one of its sessions whose flags have changed since is
marked **flags differ** until you refit: **Refit…** under **Result** makes the fit again in its place (see
[Refitting a fit](data-and-modeling.md#refitting-a-fit)).

Samples no person produces are found automatically and left out the same way, with 5 s either side: a heart rate
outside 30 to 250 bpm and, on a run, a speed over 12.5 m/s, a grade steeper than 100 %, or a vertical speed (speed
times grade) over 1 m/s climbing or 1.5 m/s descending. An altitude jump gives such a vertical speed and no runner
does: the vertical kilometre record climbs at about 0.6 m/s. These samples are hatched in maroon and listed as
automatic, with the value that gave them away; they cannot be removed.

So are heart rates the watch's two sensors disagree on. With a chest strap paired, a Garmin watch records the
strap's heart rate while it trusts the strap and the wrist sensor's otherwise, and keeps the strap's own reading
beside it. Where the recorded value is 10 bpm or more from the strap's reading, one of the two is wrong and the
file does not say which, so the stretch is left out, listed as **heart rate +25 bpm from the chest strap's**.
A file without strap readings has nothing to compare.

### A session fitted alone

A fit gives every session the same parameters and a baseline of its own. Fitted alone, a session also gets its
own gain $k$ and slow-stage gain $d$: how steeply its heart rate answered effort that day, and how much it
drifted. The time constants and the grade curves stay at the fit's, since one session cannot determine them.
A fit that holds the slow stage off gives each session its own $k$ only.

The **Fitted alone** box lists the session's error fitted this way, its own $k$, $d$ and baseline beside the
fit's, and the steady heart rates they give, each with its standard error. The error says how well this model
can follow the session at all; the gap to **Held-out** is what sharing parameters with other days costs.

The standard errors come from a jackknife over blocks of 5 minutes within the session (see
[Uncertainty](models.md#uncertainty)). A session with under 15 minutes of heart rate is not fitted alone, nor is
a session outside the fit. The fits are made with the fit itself: a fit made before they existed shows none
until it is made again with **Refit…**.

## Trends

```{image} images/trends.png
:alt: Trends: the steady heart rate of each rolling window, and each session's baseline with its trend
```

A rolling fit shows how the shared parameters move from window to window; any other fit shows each session
fitted alone, session by session. Both sit above the baselines.

**Show from** and **through** set the dates shown, independently of the fit's own dates; a drag on a chart fills
them, and **All** or a double-click shows everything.

**Rolling** (a rolling fit only)
: One quantity per window end, with its band: a derived quantity, or a parameter itself with **Raw parameters**
  ticked (drawn in the parameter's colour). A fit with separate grade curves gives the run quantities on road and
  on trail, each labelled so, and the trail offset, each window's from its own runs. A window whose runs are all
  on one surface has that surface's quantities only; the other's lines break there. With **Trail offset Δ**, $\Delta_{\mathrm{t}}$ is among the raw parameters, with a
  jackknife band, and the derived trail offset is the remainder beyond it. The band list chooses 68 %, 95 % or
  both. Bands come from the jackknife (the trail offset's from its bootstrap) and are drawn only where a window
  holds at least 10 effective sessions. A rolling fit made before the offset was matched by date shows the old
  offset, the difference of the typical baselines, until it is run again.

**Session by session** (not for a rolling fit)
: One quantity of each session [fitted alone](#a-session-fitted-alone), as a square with its interval as a
  whisker: the steady heart rate at a pace, or with **Raw parameters** the session's own $k$, $d$ or baseline. The
  interval list chooses 68 %, 95 % or both. The line is the smoothed level of the values, with its bands, by the
  same model and bandwidth as the baselines below; every session counts the same in it, whatever its whisker. A
  fit with separate grade curves draws road and trail sessions apart. The chart's range follows the values, so the
  whisker of a poorly determined session may run off it.

  A session's own $k$ and baseline trade off against each other, so each is uncertain alone, while the steady
  heart rate at a pace near the session's own is well determined: read the steady heart rates first.

**Baselines and trend**
: Each session's baseline under the fit, as points, and their smoothed level with 68 % and 95 % bands. The
  bandwidth is a number of days, or **auto** to choose it by maximum likelihood (**Apply**, **Auto**). The note
  gives the timescale, the scatter of single sessions about the trend, and the forecast for today, which Predict
  uses as its default baseline. A fit with separate grade curves draws its road and trail baselines apart, in the
  Grade adjustment view's colours. Each surface has its own trend (and timescale, under **auto**) and its own
  line in the note; a surface with fewer than three sessions shows its points only.

## Grade adjustment

For a model with a grade factor (the built-in running model), the view shows the fit's grade curve: the fitted
factor against grade with 68 % and 95 % bands, beside Strava's, Garmin's and Minetti's, over the grades your data
cover. It also shows the minutes of moving data at each grade.

Your data cover a grade when it, and every grade between it and flat, has at least 20 minutes of moving time
within ±2 % of it. Moving time is anything faster than standing still, hiking included. Older fits counted only
time faster than 1 m/s and no grade past ±30 %; fit again for the support your steep hiking gives.

A fit with separate grade curves draws its road curve in black and its trail curve in maroon, each over the grades
its own runs cover, and publishes each one on its own (**Publish road curve…**, **Publish trail curve…**).

**Publish…**
: Stores the fitted factor, with its parameter draws, as a grade adjustment: a grade curve you can plan with. You
  name it, give it a surface or none, and can make it the current one for that surface. The
  [Pacing Plan](pacing-plan.md) and [Vertmaxxer](vertmaxxer.md) can then use it, and plans with it get intervals.
  Each published copy is listed with **Set as current road** and **Set as current trail**.

  The adjustment is the fit's own factor from −60 % to +60 % and its formula past that, so it agrees with the
  heart-rate model at every grade. Past the grades your data cover it is extrapolated, and its bands widen. The
  formula is the fit's own: the quadratic, or with [Linear on steep grades](models.md#linear-on-steep-grades) the
  quadratic up to ±25 % and a straight line beyond, which the view notes beside the grades your data cover. Its
  support is the grades your data cover. An adjustment published before adjustments held the formula takes it from
  its fit while the fit exists, else from a quadratic fitted to its table.

## Best efforts

```{image} images/best-efforts.png
:alt: Best efforts: the best grade-adjusted pace by duration, and the race-distance table
```

The best sustained effort against duration, up to the longest you recorded. For runs, from 5 s: the best
grade-adjusted pace under the selected fit's grade factor, with bands from its parameter draws. For rides, from
1 s: the power curve.

The grade factor is the fit's at every grade, extrapolated past the grades its data cover as in the published
adjustment, and it grows fast there. A false steep grade can therefore set a short record, when it comes from an
altitude glitch too small for the automatic vertical-speed check. Flag such a record.

**Surface** (runs)
: Road, trail or all runs; it starts from the fit's surface.

**Pace** (runs)
: **GAP**, the default, or **TAP** ([below](#best-efforts-in-tap)). The title, the axis, the cursor's readout and
  the table say which. The choice is remembered.

**Sessions**
: **All dates**, the **Fit's date range** (a date filter only: the surface still applies, and sessions in those
  dates the fit left out for other reasons count), **Only the fit's sessions** (exactly those it was fitted to),
  or **Custom dates**, which typing a date selects.

**Compare with**
: A second set drawn in maroon: all runs of the surface (or all rides), the fit's date range or sessions, the
  last 6 weeks, 3, 6 or 12 months, or typed dates.

**Monotone**
: Ticked, each curve is drawn monotone (at each duration, the best effort held that long or longer) over the
  observed one, dotted; unticked, the observed curve alone, with its own bands.

**Capability estimate** (runs)
: Ticked, the estimate below, in teal, for the main set (not the comparison).

No window spans a pause, a recording gap or a flagged stretch, and excluded activities are left out. A click on a
point opens the session that set it in [Sessions](#sessions), zoomed to that stretch, so a bogus record can be
flagged.

The capability estimate is the fastest grade-adjusted pace you could hold for each duration from 1 min to 12 h,
including durations you never ran hard. Curve shapes drawn from a population of runners (a Riegel-like power law,
with a faster short end and an extra slowdown past about 4 h) are each lowered until they touch the monotone curve
from 1 min up. The estimate is their median, and its bands come from resampling the runs. It is solid where an
effort comes within 5 % of it and dashed where none does. Past your longest run its band is grey: there it rests
on the population's shape alone, least known past about 4 h.

The key names the effort that sets the estimate's level, where most shapes touch. The estimate assumes that effort
was near all-out. If it was easier, the whole curve is too slow by as much, and the band does not show it. A bogus
record that sets the level lifts the curve instead. On simulated runners the estimate came within about 6 % (one
standard deviation) at durations never run hard, and 8 % past the longest run.

The table comes from the monotone curve. For runs it gives the time and pace in which you covered standard race
distances (the record), grade-adjusted: flat-equivalent efforts, not race results, and nothing past your longest
effort. With the capability estimate it adds the estimate's time for each distance and its 68 % range. For
rides it gives the best power at standard durations. A row opens the session that set it; **Save CSV…** saves the
table, and ▼ folds it.

### Best efforts in TAP

In TAP, each trail sample of a run counts its
[terrain-adjusted pace](pacing-plan.md#average-tap) instead of its GAP: the flat-road pace with the same steady heart
rate, its GAP sped up by $\delta$. Road samples keep their GAP, so a road run is the same in both. Trail is per
sample, by the run's surface and its map labels, as the fit sees them. The offset is the one the Pacing Plan uses:
the fit's own $\Delta_{\mathrm{t}}$, or else the time-matched offset of its trail runs' baselines.

- A trail sample slower than 0.2 m/s GAP counts zero, so the offset never turns standing still into speed.
- The bands pair each of the fit's draws with its own offset: the draw's $\Delta_{\mathrm{t}}$, or a bootstrap
  replicate of the time-matched offset. They are wider than GAP's by the offset's uncertainty.
- The capability estimate, when ticked, is made from the TAP curve.

TAP is a steady heart-rate equivalence. For short all-out efforts, far from a steady state, it can overstate what
you can do on trail.

TAP needs a fit with road and trail grade curves, as the Pacing Plan's Average TAP does. Without one, TAP is greyed
and its tooltip says why, and the view shows GAP. Rides have no TAP, and no switch.

## Calibration

**Baseline trend: one-step-ahead forecasts of each session**
: Each session's baseline forecast from the sessions before it: the spread of the z-scores (1 when the bands
  are right), the share inside the 68 % band, and the trend's timescale, with the z-scores plotted against date.
  Under a fit with separate grade curves each session is forecast from its own surface's trend; the spread and
  the share are given for all sessions, then for each surface, and the points are coloured by surface.

**Recorded forecast errors of new sessions (out-of-sample)**
: A run or ride that arrives after the current fit of its sport (see
  [Bringing in activities](data-and-modeling.md#bringing-in-activities)) gets a forecast before any fit uses it:
  its baseline beside the forecast one, the z-score, and the heart-rate error with the forecast baseline and with
  its own. These are true out-of-sample checks of the model. Under a fit with separate grade curves the forecast
  names the surface whose trend gave it.
