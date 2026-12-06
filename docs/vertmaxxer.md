# Vertmaxxer

Vertmaxxer searches the trails and roads of OpenStreetMap for the route with the most climbing, within a budget
of distance, time or climbing. It runs [vertmaxxer](https://github.com/mikegrudic/vertmaxxer), which the `finder`
extra installs; without it the panel says it is unavailable. The search draws its progress on the map, and the
route it finds joins the route list, ready to [plan](pacing-plan.md).

```{image} images/vertmaxxer.png
:alt: Vertmaxxer: the hilliest 8-mile loop from the Cold Spring waterfront bandstand, with the search's progress
```

## Start

Type a start as `latitude, longitude`, or use **Pick on map** (then click the map; Esc cancels) or **My
location** (in a browser only). **Add start** adds another: with several, the search uses the best. A start
shows on the map as a pin marked S, which you can drag; a right-click on the map offers **Start a search here**.

## Budget

**Distance**
: The longest route, in miles or kilometres.

**Time at GAP pace**
: A time (H:MM) at a grade-adjusted pace (M:SS): climbs cost more time, so a hillier route is shorter.

**Time at pace**
: A time at a plain pace, which sets the distance.

**Climb target**
: The least grade-adjusted distance that climbs at least this much.

## Shape

**loop**
: One loop, nothing repeated.

**out-and-back**
: Out and back along the same trail.

**lollipop**
: Out on a stem, around a loop, back down the stem. The default.

**figure-8**
: Two loops through one crossing point, nothing repeated.

**dumbbell**
: A loop, a repeated connector, a second loop, then back.

**traverse**
: Point to point; needs an end.

**double-lollipop**
: A stem to two separate loops.

**loop-spurs**
: One loop plus out-and-back side trips, the loop at least three quarters of the route.

**spurred**
: Any closed route with out-and-back side trips.

**any**
: Whatever climbs most, as long as no trail is run more than twice.

**repeat**
: Out to one stretch, laps up and down it (two or more), and back. **Shortest stretch** sets the shortest
  stretch to lap.

A traverse or an **any** route takes an **End**: **At a point** (typed, picked on the map with **Pick**, or a
dragged pin marked E), **At the best trailhead**, or, for **any**, **Back at the start**.

## Surface

**Trails**, **Trails + roads** or **Roads only**. On trails, **Max road fraction** is the share of the distance
allowed on roads (0.1 when empty).

## Options

**Minimize (flattest route)**
: The flattest route instead, at least 98 % of the distance.

**Sicko: every bump counts**
: Any shape, turnarounds allowed every 50 m, and unsmoothed elevation.

**Time limit**
: Seconds to search: 120 when empty, 600 for figure-8, dumbbell and double-lollipop.

**Road grade adjustment**, **Trail grade adjustment**
: The grade adjustments the search scores roads and trails with; empty takes the profile's current ones (see
  [Pacing Plan](pacing-plan.md#grade-adjustment)).

**Advanced…**
: The rest of vertmaxxer's options, each with its explanation in the dialog: a minimum end distance from the
  start, paved roads only, roads up to a share of the time, walkable roads near the start, OpenStreetMap ways to
  include or leave out, the shortest loop, the hardest trail grade (SAC scale), marked trails only, primary roads,
  streets run on both sides, the climb a turnaround must be worth, the elevation source, the search smoothing (the
  profile's setting), where routes may turn back, and solver threads. The button counts the options you set;
  **Defaults** clears them.

## Searching

**Search** starts the search as a job; the status bar shows it too. The search first downloads the area's map
and elevation data, then draws the trail network on the map and the best route so far as it improves.

Gain
: The climbing of the best route so far.

Bound
: The most climbing the solver has not yet ruled out. When the gain reaches it, no route does better.

Elapsed
: The search's time so far; the chart shows gain and bound over time.

**Stop** keeps the best route so far; pressed again (it then reads **Kill**), or before there is any route, it
ends the search at once without one. When the search ends, its route joins the route list, named by its shape, distance and gain, and is
selected. A search still running when you reload the page, or open the app in another window, is picked up where
it is.

## Summit side trips

Under **Selected route**, **Add summit side trips…** keeps the selected route and adds out-and-back trips that
turn around at named summits. Give the **Extra distance** you can add or the **Total distance**, and a time
limit (60 s by default). The longer route joins the route list.
