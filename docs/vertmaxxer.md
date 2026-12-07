# Vertmaxxer

Vertmaxxer searches the trails and roads of OpenStreetMap for the route with the most climbing within a budget of
distance or time, or with **Minimize** the least. It can also find the shortest route that climbs a target. It
runs [vertmaxxer](https://github.com/mikegrudic/vertmaxxer), which the `finder` extra installs. The search draws
its progress on the map, and the route it finds is ready to [plan](pacing-plan.md).

```{image} images/vertmaxxer.png
:alt: Vertmaxxer: the hilliest 8-mile loop from the Cold Spring waterfront bandstand, with the search's progress
```

## Start

Type a start as `latitude, longitude`, or use **Pick on map** (then click the map; Esc cancels) or **My
location** (in a browser only). **Add start** adds another: with several, the search uses the best. A start
shows on the map as a pin marked S, which you can drag; a right-click on the map offers **Start a search here**.

## Budget

**Distance**
: The longest the route may be, in miles or kilometres.

**Time at GAP**
: A time (H:MM) at a grade-adjusted pace (M:SS): climbs cost more time, so a hillier route is shorter.

**Time at TAP**
: A time at a [terrain-adjusted pace](pacing-plan.md#average-tap): roads at that GAP, trail slower by the
  model's $\delta$, so that trail is as hard by heart rate as flat road at the TAP. The search scores trail with
  its grade adjustment times $u / (u - \delta)$, where $u$ is the TAP's speed and $\delta$ is taken at the TAP. It
  needs a [model](#options) with road and trail grade curves; otherwise it is greyed, and hovering it says why.

**Time at pace**
: A time at a plain pace, which sets the distance.

**Climb target**
: The route that climbs at least this much in the least flat-equivalent distance.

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
  stretch to lap (0.1 mi, or 0.16 km, when empty).

A **traverse** or an **any** route takes an **End**: **At a point** (typed, picked on the map with **Pick**, or a
dragged pin marked E), **At the best trailhead**, or, for **any**, **Back at the start**.

## Surface

**Trails**, **Trails + roads** or **Roads only**. With **Trails**, **Max road fraction** is the share of the
distance allowed on roads (0.1 when empty).

## Options

**Minimize (flattest route)**
: The route with the least climbing instead of the most. A short route would always win, so the route must cover
  at least 98 % of the budget: of the distance or, with **Time at GAP** or **Time at TAP**, of the flat-equivalent
  distance the time allows. When no route that long turns up quickly, the longest one found sets the minimum
  instead. It cannot be combined with **Climb target** or the **repeat** shape. It works best for loops and road
  routes; elsewhere it starts from a hilly route and works down, so give it a longer **Time limit**.

**Sicko: every bump counts**
: Any shape, free turnarounds every 50 m, and unsmoothed elevation.

**Time limit**
: Seconds to search: 120 when empty, 600 for figure-8, dumbbell and double-lollipop.

**Model**
: The run fit the search follows, as in the [Pacing Plan](pacing-plan.md#model): **Current** with the fit's
  name and ★ by default, or a fit you pin. Its own grade curves are the default grade adjustments, and its trail
  offset gives **Time at TAP**. Without a run fit the list shows **No run fit**.

**Road grade adjustment**, **Trail grade adjustment**
: The grade adjustments the search scores roads and trails with. **The model's**, the default, takes the model's
  own grade curves: a fit with separate road and trail curves gives each its own, and a fit with one curve gives it
  to both. Without a run fit the first entry is **Current**, the profile's current grade adjustments (see
  [Pacing Plan](pacing-plan.md#grade-adjustment)). The search reads each as a table from −60 % to +60 % (Strava's
  over its own grades) and carries it on in a straight line past that.

**Grade adjustments…**
: The grade-adjustment library, as **Manage…** in the Pacing Plan opens it (see
  [Pacing Plan](pacing-plan.md#grade-adjustment)): import, delete, **Delete unused…**, and the current road and
  trail ones. Also under **Profile**, so it needs no route.

**Advanced…**
: The rest of vertmaxxer's options, each explained in the dialog as you select it: among them paved roads only,
  OpenStreetMap ways to include or leave out, the hardest trail grade (SAC scale), marked trails only, streets
  run on both sides, the elevation source, the search smoothing (the profile's setting) and solver threads. The
  button counts the options you set; **Defaults** clears them.

## Searching

**Search** starts the search as a job, shown in the status bar too. It downloads the area's map and elevation
data, then draws the trail network and the best route so far as it improves.

**Gain**
: The climbing of the best route so far.

**Score**
: The gain less a small cost for each turnaround, the turnaround cost (**Turnaround cost** under **Advanced…**). It
  is what the search maximises; with **Minimize**, the search minimises the gain plus that cost. It is shown for a
  shape with turnarounds (an out-and-back's, a lollipop's stem). For any other shape the score is the gain.

**Bound**
: The highest score the search has not yet ruled out (with **Minimize**, the lowest). When the score reaches it,
  no route does better; with turnarounds the gain then stands above the bound by their cost. A climb-target
  search's bound is a distance, given in the line under the chart.

**Elapsed**
: The search's time so far. The chart shows gain, score and bound over time, fitted to their range; the first
  bound, a loose one, may run off the top.

**Stop** keeps the best route so far. Pressed again (it then reads **Kill**), or before there is any route, it
ends the search at once without one. The route found joins the route list, named by its shape, distance and
gain, and is selected; **Info** lists the search's settings and result. A search still running when you reload
the page, or open the app in another window, is picked up where it is. The route is first planned as searched,
under the search's model (see [Routes from a search](pacing-plan.md#routes-from-a-search)), so the plan's time is
the time the search budgeted.

## Summit side trips

Under **Selected route**, **Add summit side trips…** keeps the selected route and adds out-and-back trips that
turn around at named summits. Give the **Extra distance** you can add or the **Total distance**, and a **Time
limit** (60 s by default). The longer route joins the route list as "*name* + summits".
