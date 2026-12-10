# The model

The model, or the heart-rate model, is the set of equations that give a session's heart rate from what was
recorded with it. The built-in models are [hrmodel](https://github.com/mikegrudic/hrmodel)'s running model (speed
and grade) and cycling model (power and cadence). A fit is the model fitted to a window of your sessions.

Both models share one dynamics. Heart rate relaxes toward an equilibrium set by the effort $P$: for runs, speed
adjusted for grade; for rides, power adjusted for cadence. A slow stage $W$ builds up with the effort, and makes
heart rate creep up through a long effort and linger after it. Each session has its own baseline $h$, its fitted
heart rate at zero effort, which absorbs the day's fitness, fatigue, heat and caffeine.

This page also records what was tested and found, mostly as held-out error: the RMS error of the modeled heart
rate on sessions left out of the fitting (see [Fitting](#fitting)).

## Equations

$$
\begin{aligned}
\mathrm{d}\mathrm{HR}/\mathrm{d}t &= (\mathrm{HR}_{\mathrm{eq}} - \mathrm{HR})\,/\,\tau \\
\mathrm{HR}_{\mathrm{eq}} &= h + k\,P + d\,W \\
\mathrm{d}W/\mathrm{d}t &= P - W/\tau_{\mathrm{w}}
\end{aligned}
$$

With a fitted threshold $p_{\mathrm{d}}$ ([The slow-stage threshold](#the-slow-stage-threshold)), the slow stage
is driven by $\max(0,\ P - p_{\mathrm{d}})$ in place of $P$. [Symbols and units](#symbols-and-units) lists every
symbol.

For runs, the effort is speed times a grade factor $f(g)$: the cost of a metre at grade $g$ relative to the flat.
It is a quadratic on each side of flat, floored at 0.1:

$$
\begin{aligned}
P &= v\,f(g) \\
f(g) &= \begin{cases} \max(0.1,\ 1 + a\,g + b\,g^2) & g \ge 0 \\ \max(0.1,\ 1 + a\,g + c\,g^2) & g < 0 \end{cases}
\end{aligned}
$$

A fit's grade curve is its fitted $f$ over grade. A grade adjustment is a grade curve you can plan with, such as
one published from a fit. The same $f$ grade-adjusts everywhere, past the grades the data cover too: in the
published grade adjustment, the Pacing Plan, Best efforts and session GAP (grade-adjusted pace).

For rides, the effort is power plus a cadence term $C$, in units of 100 W, with the cadence measured from 80 rpm,
about the median pedalling cadence:

$$
\begin{aligned}
P &= (\text{power} + C)\,/\,100\ \mathrm{W} \\
C &= c_{\mathrm{cad}}\,(\text{cad} - 80)
\end{aligned}
$$

That is the default, **linear** cadence term. **quadratic** adds $c_{\mathrm{cad2}}\,(\text{cad} - 80)^2$ to it,
**cubic** takes $C = c_{\mathrm{cad}}\,(80/3)\,[(\text{cad}/80)^3 - 1]$ (internal work growing as
the cube of cadence), and **none** drops the term. $C$ is 0 while coasting.

The model runs on the recorded samples. Its state starts at the first measured heart rate, and restarts at the
measured heart rate after a pause of more than 30 s, or after a stretch flagged as bad data.

On rides, heart rate falls with a time constant of its own: $\tau_{\downarrow}$ replaces $\tau$ while
$\mathrm{HR} > \mathrm{HR}_{\mathrm{eq}}$. On 18 rides it came out at 84 ± 6 s against 58 ± 6 s for $\tau$, and
the held-out error fell from 2.88 to 2.74 bpm. Runs keep one $\tau$: most of their falls are stops. Ride fits made
before $\tau_{\downarrow}$ (ride_power v1) no longer open; refit them, starting from the old fit if you like.

### A time constant that depends on heart rate

With **τ depends on HR**, ticked by default for new fits, the fast time constant is a function of heart rate, the
same for rising and falling heart rate:

$$
\tau(\mathrm{HR}) = \tau\,\exp[\beta_\tau\,(\mathrm{HR} - 145\ \mathrm{bpm})\,/\,10\ \mathrm{bpm}]
$$

$\tau$ is then the time constant at 145 bpm, and $\beta_\tau$ its change per 10 bpm on a log scale: at
$\beta_\tau = 0.2$, $\tau$ is 1.8 times as long at 150 bpm as at 120. HR is the modeled heart rate at the start of
each recorded step. On rides, $\tau(\mathrm{HR})$ replaces $\tau_{\downarrow}$; with it, a separate
$\tau_{\downarrow}$ came within 25 % of $\tau$ and gained nothing on the author's rides as a whole.

The option was tested held out (three-fold cross-validation by session) on four sets of the author's sessions: the
whole history and the default window, of rides and of road runs. It lowered the error by 0.09 to 0.23 bpm RMS
against the model with $\tau_{\downarrow}$ and by 0.12 to 0.31 against one $\tau$. $\beta_\tau$ came out 0.20 to
0.24 on rides and 0.12 to 0.16 on road runs.

Because the dependence is on absolute heart rate, it was checked on more runs before it became the default:

- on the author's trail runs, it lowered the error by 0.08 and 0.12 bpm (whole history, 91 days);
- on two other runners' road runs (mostly wrist heart rate), by 0.04 to 0.18;
- on their trail runs, it made no difference beyond noise (−0.02 and +0.005 bpm).

$\beta_\tau$ was 0.12 to 0.25 everywhere but one of those trail sets (0.04).

With it, $k$ comes out higher (by 9 to 26 % on rides and road runs). The typical baseline, the weighted median of
a fit's baselines, comes out lower (by 4 to 11 bpm on rides and road runs, under 2 on trail runs). So compare
baselines, $k$ and their trends only between fits made the same way. A fit also takes two to three times as long.

Untick it to compare with fits made without it, or when the held-out error says it does not help your data. Fits
made before the option open as they were, and a refit of one (after an import) keeps one $\tau$.

### Linear on steep grades

With **Linear on steep grades**, ticked by default for new run fits, the grade factor is the same quadratic up to
±25 % and its tangent line beyond:

$$
\begin{aligned}
f(g) &= \begin{cases} \max(0.1,\ 1 + a\,g + b\,q(g)) & g \ge 0 \\ \max(0.1,\ 1 + a\,g + c\,q(g)) & g < 0 \end{cases} \\
q(g) &= \begin{cases} g^2 & |g| < 0.25 \\ 0.5\,|g| - 0.0625 & |g| \ge 0.25 \end{cases}
\end{aligned}
$$

Up to ±25 % nothing changes. Road runs, which are seldom that steep, fit as before, and $a$, $b$, $c$ mean what
they did: the slope and the curvature on the flat. Past ±25 % the factor rises at a constant rate,
$a + 0.5\,b$ per unit of grade uphill and $0.5\,c - a$ per unit of descent, where the quadratic rises ever
faster.

That overshoot showed. On the author's trail runs the quadratic over-predicted heart rate by 3 to 6 bpm on
descents steeper than −35 % (grade averaged over a minute), and extrapolated to steeper grades still, it runs away.
Minetti et al. (2002) found the cost of running on a treadmill rising about linearly past ±20 %, by 11.8 per unit
of grade uphill and 2.6 downhill relative to flat running. Fitted to the author's trail runs, the straight parts
came out at 11 to 12.5 uphill and about 4 downhill.

The option was tested held out (three-fold cross-validation by session) on five sets of the author's runs. On the
three trail sets it lowered the error by 0.02 to 0.04 bpm RMS (clearly on the largest, within noise on the other
two), and by 0.07 to 0.24 bpm on the stretches steeper than ±25 %. It changed the two road sets by +0.001 and
+0.005 bpm, within noise.

Smooth curves with the same steep slopes (log-cosh, hyperbolic, and a hyperbolic with a sharper knee) did as well
or slightly better on trail. But they leave the quadratic before ±25 %, and cost road runs 0.003 to 0.008 bpm
more, at the edge of noise or beyond it.

Untick it to compare with fits made without it. Fits made before the option open as they were, and a refit of one
(after an import) keeps the quadratic. The option applies to both curves of a fit with separate grade curves.

### Road and trail together

A **Road + trail** fit takes road and trail runs together, by default with the model above: one grade curve for
every run. An option of the Fit form, shown for Road + trail, changes that.

**Separate grade curves** gives trail runs a grade curve of their own, $f_{\mathrm{t}}$ with $a_{\mathrm{t}}$,
$b_{\mathrm{t}}$, $c_{\mathrm{t}}$; road runs keep $f$. Everything else is shared: $k$, $\tau$, $d$,
$p_{\mathrm{d}}$ and $\tau_{\mathrm{w}}$.

$$
\begin{aligned}
P &= \begin{cases} v\,f(g) & \text{road} \\ v\,f_{\mathrm{t}}(g) & \text{trail} \end{cases} \\
f_{\mathrm{t}}(g) &= \begin{cases} \max(0.1,\ 1 + a_{\mathrm{t}}\,g + b_{\mathrm{t}}\,g^2) & g \ge 0 \\
  \max(0.1,\ 1 + a_{\mathrm{t}}\,g + c_{\mathrm{t}}\,g^2) & g < 0 \end{cases}
\end{aligned}
$$

A run's surface is the one it had when the fit was made: set by hand in the library, else from the FIT file. Runs
of neither surface are left out, as the selection rules leave them out of any fit; ticked ones count as road.

Heart rate sits higher on trail runs at the same grade-adjusted pace. The baselines, one per session as always,
absorb that, so it is reported rather than fitted. The **trail offset** is how much higher a trail run's baseline
sits than a road run's at the same fitness.

To find it, each trail run's baseline is compared with the road runs' trend at its date: their smoothed level as
[Trends](fit-results.md#trends) draws it, straight between road runs and flat beyond the first and last. The
offset is the weighted median of those differences. It is a median, as for the typical baselines, so that the odd
run whose baseline is off for reasons of its own (a loose strap, a hot day) moves it little. Its interval is a
bootstrap over sessions: road and trail runs are resampled apart, and the trend is refitted to each resample with
its timescale held.

Matching by date matters because trail runs cluster in time. The offset used to be the typical trail baseline
minus the typical road one. That difference mixes in any change of fitness between the weeks of trail running and
those of road running. On the author's runs:

- over the whole history (144 road and 92 trail runs), that difference was 3.2 bpm and the time-matched offset 5.9
  (95 % from 4.7 to 7.6);
- on the chest-strap runs alone (66 and 70), 6.1 against 5.5 (3.7 to 6.7);
- over the 91 days to 6 December 2026 (25 and 21), 8.4 against 7.9 (5.1 to 10.0).

With fewer than three road runs there is no trend, and the offset falls back to the difference; the note under the
derived quantities then says so.

Held out on the same sessions, separate curves predicted trail runs as well as a trail-only fit and road runs as
well as a road-only fit, with 5 fewer parameters than the two fits. The trail curve is flatter: at +10 %, 1.49
against 1.71 on road.

Against one curve for both, separate curves did better on the author's chest-strap runs, mostly on road:

- over the whole history (65 road and 70 trail runs), 3.21 against 3.59 bpm RMS on road and 5.32 against 5.33 on
  trail;
- over the 91 days to 5 December 2026 (24 and 22 runs), 2.79 against 3.07 and 5.03 against 5.09.

The default stays the simpler model, one curve.

A trail effort factor $s_{\mathrm{t}}$ was an option and has been dropped. It made trail's effort
$s_{\mathrm{t}}\,v\,f_{\mathrm{t}}(g)$, with $s_{\mathrm{t}}$ fitted, and its value said more about how runs were
labelled than about trail. In a within-run analysis of the author's runs, with whole runs labelled trail, it came
out at about 0.85, trail cheaper than road, because the road stretches of trail runs were fitted as trail. With
each stretch labelled from a map it came out at 1.11, and held out it could not be told apart from the additive
trail offset.

A factor on the road curve itself was tried too: $P = T\,v\,f(g)$ on trail, with no trail curve. $T$ came out
at 0.84 (95 % from 0.72 to 0.99): below 1, the opposite of a cost. It traded against the gain $k$ and the
baselines rather than measuring a cost, and it predicted worse on both surfaces than separate fits.

Fits with separate curves made before the option existed open as they were, and a refit of one keeps separate
curves. A window with runs of one surface only holds the other surface's curve at its starting values.

### Trail stretches and the trail offset Δ

With separate grade curves, **Trail offset Δ** (ticked by default) models trail runs stretch by stretch. Each
trail run is labelled from OpenStreetMap, road or trail every few metres (see
[Road and trail stretches](data-and-modeling.md#road-and-trail-stretches)). Its road stretches take the road curve
$f$; its trail stretches take $f_{\mathrm{t}}$ and raise the equilibrium by a fitted offset
$\Delta_{\mathrm{t}}$ (bpm):

$$
\mathrm{HR}_{\mathrm{eq}} = h + \Delta_{\mathrm{t}}\,[\text{trail}] + k\,P + d\,W
$$

with $[\text{trail}]$ 1 on a trail stretch and 0 on road. Dirt (tracks, unpaved roads, gravel paths) counts as
trail. The run has a gap where the map shows no way within about 25 m, or has no data. A short gap between two
stretches of one surface counts as that surface, and any other gap as trail, the run's own surface. Road runs are
road throughout, whatever the map says of their park paths.

A run's own surface, from the FIT file or **Surface…**, stays what it is everywhere else: in the library, the
selection rules, each surface's typical baseline and trend, and the forecasts of new sessions. Each grade curve's
table counts the samples on its surface, so a trail run's road stretches count for road.

The offset is fitted because a run's baseline absorbs whatever is constant through the run. With whole runs
labelled, the trail offset therefore mixed the terrain with the day (a trail run's weather, the week's fitness).
Within a run that changes surface, the day is the same on both sides, and the step at the change is the terrain.
$\Delta_{\mathrm{t}}$ is fitted from those runs alone: when a fit's runs (or a cross-validation fold's, or a
rolling window's) include none on both surfaces, it is held at 0. What trail runs' baselines add beyond it is
reported beside it as a day-level remainder: the time-matched trail offset of their baselines under this model.

The option was tested on the author's runs against whole-run labels without $\Delta_{\mathrm{t}}$, held out
(five-fold cross-validation, only the held-out run's baseline fitted; paired session-bootstrap intervals). On
trail runs that switch surface, it lowered the error by 0.21 bpm per run (95 % from 0.11 to 0.33) on chest-strap
runs, 33 of 45 runs better, and by 0.28 (0.17 to 0.40) on all runs. It left road runs unchanged.
$\Delta_{\mathrm{t}}$ came out at +5.6 bpm on the chest-strap runs and +6.7 on all, with $p_{\mathrm{d}}$ held at 0.
The heart rate stepped by about 6 bpm where runs went onto singletrack, as the terrain, not the day, would make it.

Two variants were also tried. Labelling every run by the map, road runs' park paths as trail, gained nothing. Map
labels without $\Delta_{\mathrm{t}}$ distorted the road curve, which took up the offset the model lacked.

Fits made without the option, and stored requests from before it, keep whole-run surfaces and no
$\Delta_{\mathrm{t}}$, refits included.

## Symbols and units

| Symbol | Meaning | Runs | Rides |
| --- | --- | --- | --- |
| $\mathrm{HR}$ | heart rate | bpm | bpm |
| $h$ | baseline, one per session (or per hour) | bpm | bpm |
| $P$ | effort | m/s | 100 W |
| $k$ | heart rate per unit of effort | bpm per m/s | bpm per 100 W |
| $\tau$ | fast time constant (rides: while heart rate rises); with τ depends on HR, its value at 145 bpm | s | s |
| $\tau_{\downarrow}$ | fast time constant while heart rate falls (not with τ depends on HR) | | s |
| $\beta_\tau$ | change of $\tau$ with heart rate (τ depends on HR) | per 10 bpm | per 10 bpm |
| $W$ | slow stage: effort (above $p_{\mathrm{d}}$, when that is fitted), accumulated | m | 100 J |
| $d$ | slow-stage gain | bpm per m | bpm per 100 J |
| $p_{\mathrm{d}}$ | slow-stage threshold, 0 unless fitted (Threshold p_d) | m/s | 100 W |
| $\tau_{\mathrm{w}}$ | slow time constant | s | s |
| $v$ | speed | m/s | |
| $g$ | grade, as a fraction (5 % = 0.05) | | |
| $a$, $b$, $c$ | grade factor: slope, uphill and downhill curvature, on the flat | none | |
| $q(g)$ | $g^2$ up to ±25 %, its tangent line beyond (Linear on steep grades) | | |
| $a_{\mathrm{t}}$, $b_{\mathrm{t}}$, $c_{\mathrm{t}}$ | the same, for trail runs (Separate grade curves) | none | |
| $\Delta_{\mathrm{t}}$ | trail offset on trail stretches (Trail offset Δ) | bpm | |
| power | recorded power | | W |
| cad | cadence | | rpm |
| $c_{\mathrm{cad}}$, $c_{\mathrm{cad2}}$ | cadence cost | | W per rpm, W per rpm² |

The Parameters view shows a fitted run threshold $p_{\mathrm{d}}$ as a pace too, and a fitted ride threshold in
watts.

## Parameters

Every session in the fit's window shares $k$, $\tau$, $d$ and $\tau_{\mathrm{w}}$, and $a$, $b$, $c$ (runs) or
$c_{\mathrm{cad}}$, $c_{\mathrm{cad2}}$ and $\tau_{\downarrow}$ (rides). They also share $\beta_\tau$ with
**τ depends on HR** (in place of $\tau_{\downarrow}$ on rides) and $p_{\mathrm{d}}$ with **Threshold p_d**. The
baselines $h$ are fitted per session, or per hour of each session with **Hourly baselines**. The typical
baseline, quoted in the tables, is their weighted median.

Some parameters are held rather than fitted:

- With **Slow stage** unticked, $d = 0$; $p_{\mathrm{d}}$ and $\tau_{\mathrm{w}}$ then have no effect and are
  not identified.
- $p_{\mathrm{d}} = 0$ unless **Threshold p_d** is ticked: the slow stage builds from any effort (see
  [The slow-stage threshold](#the-slow-stage-threshold)).
- $c_{\mathrm{cad}}$ is 0 with no cadence term, and $c_{\mathrm{cad2}}$ is 0 except with the quadratic one.
- $\Delta_{\mathrm{t}}$ is 0 when no run in the fit has stretches on both surfaces.

The derived quantities are the steady heart rate at 10:00 and 8:00 per mile GAP, or at 150, 200 and 250 W, and
the rise between them. They are less correlated than the parameters, so they are often the better thing to follow
in [Trends](fit-results.md#trends). The steady state solves the equations with $\mathrm{d}W/\mathrm{d}t = 0$:
$\mathrm{HR} = h + (k + d\,\tau_{\mathrm{w}})\,P$, or with a fitted threshold
$\mathrm{HR} = h + k\,P + d\,\tau_{\mathrm{w}} \max(0,\ P - p_{\mathrm{d}})$.

A fit with separate grade curves gives the derived quantities for each surface: on road at the road runs' typical
baseline, and on trail the trail offset above it. It also gives the trail offset itself. With
$\Delta_{\mathrm{t}}$, trail's quantities are at the trail runs' typical baseline plus $\Delta_{\mathrm{t}}$, and
the trail offset reported is the remainder beyond $\Delta_{\mathrm{t}}$.

### The slow-stage threshold

$p_{\mathrm{d}}$ is held at 0 unless **Threshold p_d** is ticked, for runs as for rides. Fitted, it sets the effort
above which the slow stage builds,

$$
\mathrm{d}W/\mathrm{d}t = \max(0,\ P - p_{\mathrm{d}}) - W/\tau_{\mathrm{w}}
$$

and a run's $p_{\mathrm{d}}$ is at least 1 m/s (26:49 per mile). Held at 0, the $\max$ has nothing to act on: a
run's effort is never negative. A ride's can dip below zero for moments of slow pedaling at almost no power, when
it has a cadence term; the slow stage takes those as zero, and Parameters then shows $\max(0,\ P)$.

Holding it at 0 was compared with fitting it on the author's chest-strap runs, held out (three-fold
cross-validation by session, with paired session-bootstrap intervals). Over the whole history, holding it at 0
changed the error by −0.10 bpm RMS (−0.19 to −0.02) on road (66 runs) and by −0.17 (−0.32 to −0.06) on trail
(70 runs). Over 91 days it made no difference beyond noise (−0.02 on road, +0.004 on trail).

A fitted $p_{\mathrm{d}}$ wandered between folds (jackknife sd 0.4 to 0.8 m/s). Over the whole history it ran to 0
when its bound allowed, and a lower bound added nothing reliable. With $p_{\mathrm{d}} = 0$, $d$ and
$\tau_{\mathrm{w}}$ are still identified, $d$ with about a third of the spread. $d\,\tau_{\mathrm{w}}$ comes out
lower (on road 5.6 against 8.3 bpm per m/s), and the steady heart rate moves by under 1 bpm at 10:00 per mile GAP
and by 1 to 2 at 8:00.

Tick it to compare with fits made before the option, all of which fitted $p_{\mathrm{d}}$ on runs. Those open as
they were, and a refit of one (after an import) still fits it.

## Fitting

A fit minimises the squared difference between modeled and measured heart rate over the window's sessions, each
weighted by the window (a boxcar, or an exponential in the session's age). With **Robust loss** it minimises a
soft-L1 loss instead, which a few bad stretches pull less. The fit starts from several values of
$\tau_{\mathrm{w}}$ (and of $p_{\mathrm{d}}$, when fitted) and keeps the best. The first 2 minutes of each
session, which the starting heart rate sets, are left out of every error quoted.

The **held-out error** comes from three-fold cross-validation by session. Each third of the sessions is left out
in turn and the parameters are refitted on the rest; for the left-out sessions, only their baselines are fitted.
For runs, the same is done with the grade factor fixed to Strava's, Garmin's or none, for comparison. A
Road + trail fit with separate grade curves gives the held-out error for each surface too.

## Uncertainty

**Bootstrap**
: The fit's sessions are resampled with replacement and the model refitted to each resample, 200 times by
  default. Sessions, not seconds, are the independent unit, since seconds within a session are strongly
  correlated. Each refit gives one draw of the parameters, and the intervals are the draws' percentiles.

**Jackknife**
: A linearised delete-one-session jackknife, from the fit's own derivatives, with no refits. It gives the bands of
  a rolling fit's windows, of a refit after an import, and of a fit with **Bootstrap** at 0 (or a bootstrap
  stopped before 10 replicates). With the jackknife, the intervals of derived quantities and of the steady-state
  curve come from the delta method, centred on the estimate.

**Block jackknife** (a session fitted alone)
: One session has no other session to leave out, so the session is cut into blocks of 5 minutes and each is
  left out in turn, again from the fit's own derivatives. A session's errors stay correlated for about a minute,
  so 5-minute blocks are close to independent. On simulated copies of real runs the standard errors came out
  within about a quarter of the truth. With a dozen blocks they are themselves uncertain by about 20 %.

With a few dozen sessions, the width of a band is itself uncertain by 15 to 20 %.

## A held-out run

```{image} images/heldout.png
:alt: A road run's measured heart rate and its held-out prediction, their difference, pace and grade
```

A road run of 11 November 2026 under a 90-day road fit, drawn from the series the
[Sessions](fit-results.md#sessions) view shows. The fit's 24 runs are split into three folds, every third run in
date order. For this run's fold, the shared parameters are refitted on the other 16 runs; then only this run's
baseline is fitted to it, with those parameters held. That is the held-out line, and its error is 1.97 bpm RMS
after the run's first 2 minutes. `tools/heldout_figure.py` draws the figure from a copy of a data folder.

## Writing your own model

A model of your own is a Python file in the `models` folder of the data folder (`~/mikes-app-data/models/` by
default) that defines `MODEL`, an instance of a subclass of `hrmodel.models.HRModel`. It then appears in the
**Model** list on Data and Modeling (reload the page after adding it); a file with problems is greyed, with the
problems in its tooltip. `hrmodel.models.check_model(MODEL)` lists the same problems.

```python
"""One time constant and a linear grade term: heart rate relaxes toward h + k v (1 + a g)."""

import numpy as np
from hrmodel.models import HRModel, Param, simulate


class OneStage(HRModel):
    name = "one_stage"
    version = 1
    channels = ("v", "g")  # speed (m/s) and grade (%) of a run
    params = (
        Param("k", 12.0, 0.0, 100.0),
        Param("tau", 45.0, 5.0, 300.0),
        Param("a", 3.0, -50.0, 50.0),
    )
    labels = {"k": ("HR per unit effort", "bpm per m/s"), "tau": ("Time constant", "s"), "a": ("Grade slope", "")}
    latex = [
        r"\mathrm{d}\mathrm{HR}/\mathrm{d}t &= (@h + @k\,P - \mathrm{HR})\,/\,@tau",
        r"P &= v\,\max(0.1,\ 1 + @a\,g)",
    ]

    def grade_factor(self, theta, grade_pct):
        return np.maximum(1 + theta[2] * np.asarray(grade_pct, float) / 100, 0.1)

    def predict(self, theta, h, s):
        k, tau, a = theta
        P = s.channels["v"] * self.grade_factor(theta, s.channels["g"])
        # the built-in models' integrator, with the slow stage off (d = 0)
        return simulate(s.dt, s.gap, s.reset, s.hr, P, h, k, tau, 0.0, 0.0, 600.0)[0]


MODEL = OneStage()
```

What a model needs:

`name`, `version`
: Stored with every fit. Change `version` when you change the model: a fit made with another version can no
  longer be used for prediction.

`channels`
: The recorded series `predict` reads: `("v", "g")` for runs (speed in m/s, grade in %) or `("w", "cad")` for
  rides (power in W, cadence in rpm). They decide which sport the model is for.

`params`
: A tuple of `Param(name, x0, lo, hi)`: the starting value and bounds, optionally `starts` (several starting
  values to try) and `free=False` to hold it at `x0`. The name `h` is the baseline's.

`predict(theta, h, s)`
: The modeled heart rate at each sample of session `s`, for parameter values `theta` (in the order of `params`)
  and baseline `h` (an array, one value per sample). `s.t` is the time in s, `s.dt` the step, `s.reset` marks
  where the state restarts (the first sample, after a pause), `s.gap` the length of that pause, `s.hr` the
  measured heart rate (only the first value for a planned session) and `s.channels` the series. It must not
  change `s`.

Optional:

`grade_factor(theta, grade_pct)`
: The effort factor at each grade. With it, a fit yields a grade adjustment to plot, publish and use in
  [Best efforts](fit-results.md#best-efforts). A published one holds it from −60 % to +60 %; past that it is
  carried on by the built-in model's quadratic fitted to it.

`derived(theta, h_typ)`
: A dict of quantities worth reporting, from the parameters and the typical baseline.

`jac(theta, h, s)`
: Exact derivatives of `predict`, with respect to the parameters and to each segment's baseline, to speed the
  fit.

`labels`
: Names for the app's tables and charts: a dict mapping each parameter or derived quantity to `(label, unit)`,
  for example `{"recovery": ("Recovery rate", "bpm/min")}`. A name without one shows the app's own label, if it
  has one, or the bare name.

`latex`
: The model's equations for the [Parameters](fit-results.md#parameters) view, as a list of lines aligned on `&`,
  in which `@name` stands for parameter `name` and `@h` for the baseline. Each parameter is then drawn in its own
  colour, with its value beside it. Without `latex`, a model file gets no equations panel.
