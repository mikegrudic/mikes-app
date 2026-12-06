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
  [Pacing Plan](pacing-plan.md) (the defaults when it has none). Runs only. Under a fit with separate grade
  curves, **Surface** chooses road (the default) or trail: that surface's grade curve (and $s_{\mathrm{t}}$, when
  fitted), and the trend of that surface's baselines. Workouts are run on road.

## Workout

Type one step per line; the margin numbers the lines and marks a line it cannot read with **!**, with the reason
in its tooltip and under the editor. A preview of the workout's pace or power, with its total time, distance and
number of steps, follows as you type. Tab indents.

| Line | Means |
| --- | --- |
| `10min easy` | a duration, then an effort: `easy`, `jog`, `threshold`, `rest` |
| `5x` | repeat the indented lines below it |
| `  3min @ 6:30/mi` | a pace (runs), also `/km` |
| `2mi @ 7:00/mi +4%` | a distance (runs), with a treadmill grade |
| `8min @ 250W 90rpm` | watts and cadence (rides) |
| `20min @ 88%` | % of FTP, or of threshold speed for runs (88 % of 7:30/mi is 8:31/mi) |
| `10min @ 55% -> 75%` | a ramp |

**Syntax**, below the editor, has the same examples.

**Saved**
: Your saved workouts. **New** clears the editor, **Save** saves the open workout (asking for a name the first
  time), **Save as…** saves a copy, and **Delete** deletes it.

**Import…**
: A Zwift workout (`.zwo`) or a FIT workout file (`.fit`). What could not be carried over is listed under the
  editor.

**Sport**
: Run or ride: which efforts the steps can name, and which fits are offered.

## Efforts

**Easy pace**, **Threshold pace**, **FTP** and **Cadence** are what named efforts and percentages mean, for this
profile; `jog` is the same as `easy`, and easy riding is 55 % of FTP.

## Prediction

**Fit**
: The fits of the sport; the current one (marked ●) is selected to begin with.

**Date**
: The day of the workout, today by default.

**Baseline**
: **Trend forecast**: the fit's baseline trend forecast for that date (see
  [Trends](fit-results.md#trends)), with its uncertainty. **Manual**: a baseline you type, in bpm.

**Outer band: add the fit's held-out scatter**
: A wider band that adds the held-out scatter of single readings about the model, so it covers a real day rather
  than only the model's uncertainty. Needs a cross-validated fit.

**Predict** draws the result.

## Result

The heading gives the workout's or route's time and distance, the fit (with its number of draws and held-out
error) and the baseline used. Under it, the workout's pace or power, then the forecast heart rate: the model is
run under each of the fit's parameter draws, each with its own baseline drawn from the trend forecast (or all
with the one you typed), and the chart shows the median with a 68 % band, a 95 % band when the fit has at least
200 draws, and the outer band when asked for. Heat, altitude and how you actually run the session are not
modeled.

**Time above** a heart rate you type gives the time the forecast spends above it; the line beside it gives the
whole session's mean and peak. The table gives each step (or each split of a route) with its time, target, and
mean and peak heart rate, each with its 68 % interval from the same draws; a click on a row moves the cursor
there.
