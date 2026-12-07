# Settings

## Profile settings

**Profile > Settings…** holds what a profile sets once for everything that uses it. Each setting shows its
default; **Defaults** restores them all.

| Setting | Default | What it does |
| --- | --- | --- |
| Route elevation smoothing | 30 m | Smooths a route's elevation for the planner (profile, grade, splits) and the gain in the route list. Also the **Smoothing** slider in the Pacing Plan. |
| Vertmaxxer search smoothing | 50 m | Smooths elevation inside a route search; **Sicko** overrides it with none. Also in Vertmaxxer's **Advanced…** dialog. |
| Model grade window | 20 m | Half-width of the window that turns recorded altitude into grade for the running model. |
| Running speed source | Distance | Where the running model takes speed from: **Distance**, the change in distance over ±2 s, or **Watch**, the watch's own speed, which lags grade by a few seconds. |

The two smoothings take 0 to 5000 m, the grade window 1 to 1000 m. A stored fit keeps the grade window and
speed source it was made with; fits made before the choice existed used the watch's speed. A fit made with
other values than the profile's current ones is marked in the **Result** list, with the details in its tooltip,
and refitting brings it in line.

## Units

**View > Imperial units** or **Metric units**: miles and feet, or kilometres and metres, for the profile. Running
speed is always shown as pace, per mile or per kilometre, and grade-adjusted speed as GAP. Changing units reloads
the page. A pacing plan can use other units than the profile's (**Units** in the Pacing Plan).

## Profiles

The **Profile** menu lists the profiles, with a tick by the open one; choosing another reloads the app with it.
**New…** makes a profile with a name you give. Each profile keeps its own activities, fits, routes, grade
adjustments, workouts, settings and Garmin key, in its own folder (see [Data and privacy](data-and-privacy.md)).

**Grade adjustments…** opens the grade-adjustment library without a route (see
[Pacing Plan](pacing-plan.md#grade-adjustment), **Manage…**).

**Delete all fits…** deletes every fit of the open profile, runs and rides, once you hold its button down for two
seconds; letting go sooner does nothing. Published grade adjustments are kept. Plans and searches tied to a fit
go back to the current one, and there is none until the next fit.

## Interface preferences

The window, or the browser, remembers the interface between runs: the open tab, the map's view, basemap and
hillshade, which plots and panels are shown or folded, the Vertmaxxer and fit forms, the typed workout and the
Predict choices. These live in the web view's own storage, not in the data folder, and are kept per address,
port included. On another port, or in another browser, they start empty.
