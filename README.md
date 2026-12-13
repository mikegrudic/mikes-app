# Mike's App

Mike's App fits a personal heart-rate model to your runs and rides, paces routes, predicts heart rate for a
workout or a route, and finds the route with the most or the least climbing. It runs on your own machine: a
local Python server does the work, and the interface opens in a window of its own.

![Mike's App: the Pacing Plan of a route](docs/images/window.png)

**Full documentation: <https://mikes-app.readthedocs.io/>** (sources in [docs/](docs/)), also under
**Help > Documentation** in the app.

## Features

### Routes and Planning

- **Pacing Plan**: even-effort splits for a route from a target time, pace or grade-adjusted pace (GAP), with
  fatigue, technical sections and a choice of grade adjustment; intervals when the adjustment has uncertainty.
- **Vertmaxxer**: searches OpenStreetMap trails and roads for the route with the most or the least climbing
  within a distance or time, or the shortest route that climbs a target, drawn live on the map.
- **Route list**: import GPX, FIT or KML; export a route as it is, timed by the plan, or as a course for the watch.

![Pacing Plan: the plan's numbers, elevation, pace, GAP and forecast heart rate](docs/images/pacing-plan.png)

![Vertmaxxer: the hilliest 8-mile loop from the Cold Spring waterfront](docs/images/vertmaxxer.png)

### Data and Modeling

- **Fitting**: import FIT files or sync from Garmin Connect, then fit the model to a window of sessions or to
  rolling windows.
- **Parameters**: the fitted model's equations, each parameter with its value and interval.
- **Sessions**: any session's measured and modeled heart rate; drag across it to flag bad data.
- **Trends**: baselines and parameters over time, with bands.
- **Grade adjustment**: your fitted grade factor beside Strava's, Garmin's and Minetti's; publish it to plan with it.
- **Best efforts**: best grade-adjusted pace or power by duration; for runs, also an estimate of the pace you
  could hold at any duration and a table of race distances.
- **Calibration**: how well the baseline trend forecast each new session.

![Data and Modeling: the fit form, the library and the Parameters view](docs/images/parameters.png)

![Sessions: one session's heart rate, error, pace and grade under the fit](docs/images/sessions.png)

![Best efforts: grade-adjusted pace by duration and the race-distance table](docs/images/best-efforts.png)

![Trends: a rolling window's steady heart rate, and the session baselines](docs/images/trends.png)

### Predict

- Heart rate, with bands, for a workout you type or import, or for a route with its pacing plan.

![Predict: an interval workout and its forecast heart rate](docs/images/predict.png)

## The model

Heart rate relaxes toward an equilibrium set by the effort $P$. A slow stage $W$ builds up with the effort, so
heart rate creeps up through a long effort and lingers after it. Each session has its own baseline $h$.

```math
\begin{aligned}
\mathrm{d}\mathrm{HR}/\mathrm{d}t &= (\mathrm{HR}_{\mathrm{eq}} - \mathrm{HR})\,/\,\tau(\mathrm{HR}), \qquad
\tau(\mathrm{HR}) = \tau\,\exp[\beta_\tau\,(\mathrm{HR} - 145\ \mathrm{bpm})\,/\,10\ \mathrm{bpm}] \\
\mathrm{HR}_{\mathrm{eq}} &= h + k\,P + d\,W \\
\mathrm{d}W/\mathrm{d}t &= P - W/\tau_{\mathrm{w}}
\end{aligned}
```

The fast time constant depends on heart rate, rising and falling alike: $\tau$ is its value at 145 bpm and
$\beta_\tau$ its change per 10 bpm on a log scale. This is the default for new fits (**τ depends on HR**). It cut
held-out error on 10 of 12 datasets tested (road runs, trail runs and rides of three people) and tied on the other
two. Without it $\tau$ is a constant, and on rides heart rate then falls with a time constant of its own,
$\tau_{\downarrow}$, while $\mathrm{HR} > \mathrm{HR}_{\mathrm{eq}}$.

For runs, the effort is speed times a grade factor fitted to your own data, quadratic up to ±25 % grade and
straight beyond:

```math
P = v\,f(g), \qquad
f(g) = \begin{cases} \max(0.1,\ 1 + a\,g + b\,q(g)) & g \ge 0 \\ \max(0.1,\ 1 + a\,g + c\,q(g)) & g < 0 \end{cases},
\qquad q(g) = \begin{cases} g^2 & |g| < 0.25 \\ 0.5\,|g| - 0.0625 & |g| \ge 0.25 \end{cases}
```

A quadratic all the way overshoots on steep pitches, where the cost of running measured on a treadmill rises about
linearly. The straight tails predicted held-out trail runs better and road runs equally well. This is the default
for new fits (**Linear on steep grades**); without it $q(g) = g^2$ at every grade.

Fitted on road and trail together, all runs share one grade curve. As an option, trail runs get a grade curve of
their own, with everything else shared. With that option, by default, trail runs are labelled road or trail stretch
by stretch from OpenStreetMap. Their road stretches take the road curve, and their trail stretches add a fitted
trail offset $\Delta_{\mathrm{t}}$ to $\mathrm{HR}_{\mathrm{eq}}$, which the runs that switch surface determine.
Held out, that cut the error of such runs by 0.2 to 0.3 bpm and left road runs as they were. What trail runs'
baselines add beyond it is reported as a day-level trail offset.

For rides, the effort is power plus a cadence term (0 while coasting; quadratic, cubic or none are options):

```math
P = (\text{power} + C)\,/\,100\ \mathrm{W}, \qquad C = c_{\mathrm{cad}}\,(\text{cad} - 80)
```

| Symbol | Meaning | Runs | Rides |
| --- | --- | --- | --- |
| $\mathrm{HR}$, $h$ | heart rate, and the session's baseline | bpm | bpm |
| $P$ | effort | m/s | 100 W |
| $k$ | heart rate per unit of effort | bpm per m/s | bpm per 100 W |
| $\tau$, $\tau_{\mathrm{w}}$ | fast (at 145 bpm) and slow time constants | s | s |
| $\beta_\tau$ | change of the fast time constant with heart rate, log scale | per 10 bpm | per 10 bpm |
| $\tau_{\downarrow}$ | without τ(HR): fast time constant while heart rate falls | | s |
| $W$ | slow stage: effort, accumulated | m | 100 J |
| $d$ | slow-stage gain | bpm per m | bpm per 100 J |
| $p_{\mathrm{d}}$ | slow-stage threshold, 0 unless fitted | m/s | 100 W |
| $v$, $g$ | speed; grade as a fraction (5 % = 0.05) | m/s | |
| $a$, $b$, $c$ | grade factor: slope, uphill and downhill curvature, on the flat | none | |
| power, cad | recorded power and cadence | | W, rpm |
| $c_{\mathrm{cad}}$ | cadence cost | | W per rpm |

**Fitted**: $k$, $\tau$, $\beta_\tau$, $d$, $\tau_{\mathrm{w}}$ and the grade or cadence terms ($\tau_{\downarrow}$
instead of $\beta_\tau$ for rides fitted without τ(HR)) are shared by the sessions in the window; $h$ is fitted per
session. The slow stage builds from any effort unless you fit a threshold $p_{\mathrm{d}}$ (**Threshold p_d**): it is
then driven by $\max(0,\ P - p_{\mathrm{d}})$ in place of $P$. On runs, fitting it predicted held-out runs worse over
the whole history and no better over 91 days. Run fits made before the option existed fitted it. The held-out error
comes from cross-validation.

**Uncertainty**: a bootstrap over sessions gives each parameter's interval; rolling windows use a
delete-one-session jackknife instead.

![A road run's measured heart rate and its held-out prediction, their difference, pace and grade](docs/images/heldout.png)

*A road run held out of a 90-day road fit: 1.97 bpm RMS error after its first 2 minutes. The parameters were
fitted without this run and the rest of its cross-validation fold; only its baseline was fitted to it.*

## Install and run

You need git and [uv](https://docs.astral.sh/uv/) (`brew install uv`, or
`curl -LsSf https://astral.sh/uv/install.sh | sh`). Then:

```
uv tool install "mikes-app[finder,garmin] @ git+https://github.com/mikegrudic/mikes-app"
mikes-app                    # opens the app in its own window
mikes-app install-launcher   # macOS: adds Mike's App to ~/Applications, for Spotlight and the Dock
uv tool upgrade mikes-app    # later: update to the latest version
```

`mikes-app serve` opens the app in your browser instead; **My location** works only there. Linux needs the
`gtk` or `qt` extra; on Windows, run it under WSL, with uv and git installed there. See
[Getting started](https://mikes-app.readthedocs.io/en/latest/getting-started.html).

Your data stays on your machine, in `~/mikes-app-data/`.

## Development

```
git clone https://github.com/mikegrudic/mikes-app && cd mikes-app
uv sync --extra test --extra finder --extra garmin
uv run playwright install chromium    # for the browser tests
uv run pytest
```

The [development notes](https://mikes-app.readthedocs.io/en/latest/development.html) cover the tests, the
screenshot script and the documentation build.

## License

GPL-3.0; see [LICENSE](LICENSE). The libraries bundled in `src/mikes_app/static/vendor` keep their own licenses:
MIT and BSD, and CC BY-SA 3.0 for the pixel fonts.
