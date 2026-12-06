# Mike's App

Mike's App fits a personal heart-rate model to your runs and rides, paces routes, predicts heart rate for a
workout or a route, and finds the route with the most or the least climbing. It runs on your own machine: a
local Python server does the work, and the interface opens in a window of its own.

```{image} images/window.png
:alt: Mike's App, showing the Pacing Plan of a route
```

The app has three tabs:

[Routes and Planning](routes-and-planning.md)
: A map, an elevation profile and a route list, shared by the [Pacing Plan](pacing-plan.md), which paces a
  route, and [Vertmaxxer](vertmaxxer.md), which searches for the route with the most or the least climbing.

[Data and Modeling](data-and-modeling.md)
: Your activities, imported from FIT files or synced from Garmin Connect, and the heart-rate model fitted to
  them, with its [results](fit-results.md): parameters and equations, sessions, trends, grade adjustment, best
  efforts and calibration.

[Predict](predict.md)
: Heart rate, with bands, for a workout you type or import, or for a route with its pacing plan.

New here? Start with [Getting started](getting-started.md). [The model](models.md) explains what is fitted and
how to write a model of your own; [Data and privacy](data-and-privacy.md) says where your files live and what
is sent where.

License: GPL-3.0 (see [LICENSE](https://github.com/mikegrudic/mikes-app/blob/main/LICENSE)). The libraries
bundled with the app keep their own licenses: MIT and BSD, and CC BY-SA 3.0 for the pixel fonts.

```{toctree}
:hidden:

getting-started
routes-and-planning
pacing-plan
vertmaxxer
data-and-modeling
fit-results
predict
models
settings
data-and-privacy
command-line
troubleshooting
development
```
