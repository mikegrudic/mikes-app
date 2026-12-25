# Predict

Predict forecasts heart rate, with bands, for a workout or for a route with its pacing plan, from a fit and a
baseline for the day.

```{image} images/predict.png
:alt: Predict: an interval workout typed on the left, its forecast heart rate with bands on the right
```

## Source

**Workout**
: A workout you type, import or saved earlier, for a run or a ride.

**Route + plan**
: A route from the route list, paced with the plan settings last saved for it on the
  [Pacing Plan](pacing-plan.md), or with the defaults when it has none. Runs only. Under a fit with separate road
  and trail grade curves, **Surface** chooses road (the default) or trail. The forecast then uses that surface's
  grade curve and the trend of that surface's baselines. Workouts are run on road.

## Workout

Type one step per line. The margin numbers the lines and marks a line it cannot read with **!**; the reason is in
its tooltip and under the editor. A preview of the workout's pace or power follows as you type, with its total
time, distance and number of steps. Tab indents.

| Line | Means |
| --- | --- |
| `10min easy` | a duration, then an effort: `easy`, `jog`, `recovery`, `threshold`, `rest` |
| `5x` | repeat the indented lines below it |
| `  3min @ 6:30/mi` | a pace (runs), also `/km` |
| `  3min @ 5k` | a race pace (runs): `3k`, `5k`, `10k`; also `5k pace` |
| `  1:30 jog` | a duration as m:ss (90 s), also h:mm:ss (`1:05:00`) |
| `2mi @ 7:00/mi +4%` | a distance (runs), with a treadmill grade |
| `8min @ 250W 90rpm` | watts and cadence (rides) |
| `20min @ 88%` | % of FTP, or of threshold speed for runs (88 % of 7:30/mi is 8:31/mi) |
| `10min @ 55% -> 75%` | a ramp |

**Syntax**, below the editor, has the same examples. A pace always carries its unit: `1:30 @ 6:30` is an error,
since a bare m:ss is a duration only at the start of a step. `5km` is a distance and `5k` an effort, so
`5km @ 5k` is 5 km at 5k pace. Saving rewrites a step in a standard form: `1:30 @ 5k` is saved as `90s 5k`.

**Records.** As you type, a run workout is checked against two records, second by second as Predict forecasts it.
The check is at GAP: the pace, adjusted on a treadmill grade by the grade factor of the fit chosen under
**Prediction**. It looks at windows of every length: those of [Best efforts](fit-results.md#best-efforts), each
step's own, and the whole workout. For each length it takes the fastest window anywhere in the workout, across steps,
recoveries and warm-up included. So two 1:00 intervals with 0:30 easy between them can beat your best 2:30 even
when neither beats your best 1:00. A window runs over steps with a pace target: a pace, a percentage or a named
effort, with `rest` as standing still. A step without a target has no known pace, so no window crosses it.

A window faster than your best GAP for its length is flagged with that best and the day it was set. The best is read
from the all-time monotone curve of that fit's Best efforts. When the workout is longer than any effort on record, one
note says so; longer windows are then checked against world records only. A window faster than the men's world
record for the distance it covers is flagged too. That record is a rough curve through the 5 km to 100 mile records,
slower than the real ones under about a mile, so short fast windows can be flagged against it.

Neighbouring lengths flagged for the same record, whose fastest windows overlap, make one warning. It is given at the
length that beats the record by the most pace: the window's length, start and end, the lines it covers, its GAP, and
the record with its pace and date, or its time. Windows of that length just as fast, such as each repetition of a
fast step, belong to the warning too. Times and paces are compared to the second, as they are shown.

Each line a warning's windows cover is marked **\*** in olive, with the warnings in its tooltip, and the warnings are
listed under the editor. The pace preview hatches the windows in olive, and so do the result's pace and heart-rate
charts, with a note under the heart-rate chart when there are any. Over a hatched window, the cursor's tooltip gives
its length, its GAP and the record it beats. The steps the windows touch are olive in the result's table.

Without a run fit or any efforts, only world records are checked, with Strava's grade adjustment on a treadmill
grade. The first check under a new fit reads every run, as Best efforts does.

**Records in**, above the warnings, picks the curve the personal records come from: **GAP**, the default, or
**TAP**, the [Best efforts in TAP](fit-results.md#best-efforts-in-tap). The choice is remembered. The workout's own
windows are at GAP either way: a workout is run on road, where TAP is GAP, so only the record curve changes. Each
warning names its curve, for example *faster than your best 3:00 TAP (5:10 /mi, 2026-10-03)*. TAP counts trail
efforts faster, so fewer windows beat it. It is a steady heart-rate equivalence, so for short all-out windows it can
overstate your trail records. TAP needs a fit with road and trail grade curves; without one it is greyed, its
tooltip says why, and the check is at GAP. Rides have no switch.

**Best GAP by duration**, under the pace preview, draws the workout's best effort of each length against your
all-time best for that length, in the curve **Records in** picks, from 5 s to the workout's length on a log time
axis. The workout's line is its fastest window of each length, the windows the records are checked on, so a longer
window that takes in two fast steps can beat a shorter one. The all-time line is the monotone Best efforts curve of
the fit chosen under **Prediction**, and stops at your longest effort. Where the workout's line rises above the
all-time line, a window would set a personal record. For a ride, **Best power by duration** compares the workout's
power with the Best efforts of the chosen ride fit; rides break no records here, so this chart is the only check.
Without a fit, or efforts, the workout's line is drawn alone.

**Saved**
: Your saved workouts. **New** clears the editor, **Save** saves the open workout (asking for a name the first
  time), **Save as…** saves a copy, and **Delete** deletes it.

**Import…**
: A Zwift workout (`.zwo`) or a FIT workout file (`.fit`). What could not be carried over is listed under the
  editor.

**Sport**
: Run or ride: which efforts the steps can name, and which fits are offered.

**Use on a route…**
: Paces a route by the workout: the route's [Pacing Plan](pacing-plan.md#holding-to-a-workout) holds each step's
  pace in turn. Choose the route, and whether the workout's paces are held as **Pace**, **GAP** or **TAP**. TAP is
  greyed, with the reason in its tooltip, when the plan's model has no road and trail grade curves. A step without
  a pace (no target, or `rest`) is listed by line, and the workout is not sent; nor is a ride workout. **OK** writes
  the workout into the route's saved plan settings in place of its target, then shows the route's Pacing Plan on
  the Routes and Planning tab. The plan keeps a copy, so later edits here do not change it.

## Efforts

**Easy pace**, **Recovery pace**, **Threshold pace**, **3k pace**, **5k pace**, **10k pace**, **FTP** and
**Cadence** are what named efforts and percentages mean for this profile. `jog` is the same as `easy`; on a ride,
`easy` and `recovery` are 55 % of FTP. Paces are m:ss per mile or per km, the profile's unit.

Recovery pace left empty is easy pace. A race pace left empty takes a default from threshold pace or your runs.
Either default is shown in grey in the field; its tooltip says where the default comes from.
A pace you type replaces it; clear the field to go back. `3k`, `5k` and `10k` are for runs; a ride that names them
is an error.

- With a current run fit, the default is the capability estimate's time for the distance, divided by the distance.
  That time is the **Estimate** column of [Best efforts](fit-results.md#best-efforts) with the **Fit's date range**
  and the fit's own surface (all runs for a road + trail fit). It is worked out again each time the tab loads its
  settings and when a fit finishes. The first time for a fit, it reads every run in the fit's dates, as Best efforts
  does.
- Without a current run fit, or when the fit gives no estimate, the default follows from threshold pace by Riegel's
  rule: race time grows as distance to the power 1.06. Threshold pace is taken as the pace of a one-hour race, so
  over a distance $D$ the pace is $p_{\mathrm{T}} (D / D_1)^{0.06}$, where $p_{\mathrm{T}}$ is threshold pace and
  $D_1 = 3600\,\mathrm{s} / p_{\mathrm{T}}$ is the distance covered in an hour at it. A threshold pace of 7:30/mi
  gives 7:23/mi for 10k, 7:05/mi for 5k and 6:52/mi for 3k.

## Prediction

**Fit**
: The fits of the sport; the current one (marked ★) is selected to begin with.

**Date**
: The day of the workout, today by default.

**Baseline**
: **Trend forecast**: the forecast of the fit's baseline trend for that date, with its uncertainty (see
  [Trends](fit-results.md#trends)). **Manual**: a baseline you type, in bpm.

**Outer band: add the fit's held-out scatter**
: A wider band that adds the held-out scatter of single readings about the model, so it covers a real day rather
  than only the model's uncertainty. Needs a cross-validated fit.

**Predict** draws the result.

## Result

The heading gives the workout's or route's time and distance, the fit (with its number of draws and held-out
error) and the baseline used.

For a run it also gives the **grade-adjusted** distance: the distance on the flat at the same effort,
$\sum v\,f(g)\,\Delta t$, with $f$ the fit's grade factor at its fitted parameters. For a route under a fit with
separate grade curves, $f$ is the chosen surface's. On the flat it equals the distance, and on a treadmill incline
it exceeds it (`2mi @ 7:00/mi +4%` covers $2 f(4\,\%)$ miles). The **average GAP** is the time over that distance.

Under the heading come the pace or power, then the forecast heart rate. The model is run under each of the fit's
parameter draws, each with its own baseline drawn from the trend forecast (or all with the one you typed). The
chart shows the median with a 68 % band, a 95 % band when the fit has at least 200 draws, and the outer band when
asked for. Heat, altitude and how you actually run the session are not modeled.

**Time above** a heart rate you type gives the time the forecast spends above it. The line beside it gives the
whole session's mean and peak. The table gives each step, or each split of a route, with its time, target, and
mean and peak heart rate, each with its 68 % interval from the same draws. A click on a row moves the cursor
there.
