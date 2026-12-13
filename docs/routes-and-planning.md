# Routes and Planning

The map fills the centre. Under it, the **Plots** tab holds the selected route's elevation profile and the
**Splits** tab the plan's split table. On the right are the route list and three side tabs:
[Pacing Plan](pacing-plan.md), which paces the route; [Vertmaxxer](vertmaxxer.md), which searches for the route
with the most or the least climbing; and **Info**.

```{image} images/window.png
:alt: Routes and Planning with the Pacing Plan of the Escarpment race route
```

A click on the thin bar under the map folds the plots and splits away, leaving the map; dragging the bar sizes the
map, and the plots and splits take the rest. The thin bar beside the side panel folds that away. Each remembers
its state. On a phone (a window 760 pixels wide or narrower, or a
touch screen) the map stays at the top and **List**, **Pacing Plan**, **Vertmaxxer** and **Splits** are tabs
under it.

## Map

**Layers ▾**
: The basemap, **USGS Topo (US only)**, **OpenTopoMap** or **OpenStreetMap**, and **Hillshade** over it.

**+** and **−**
: Zoom in and out.

**Fit**
: Zoom to the selected route.

**Go to…**
: Goes to coordinates or a place name. Coordinates are read by the app and sent nowhere. They are decimal degrees
  (`42.31273, -74.18982`), or degrees and minutes, with or without seconds, with their marks
  (`42° 18.764' N, 74° 11.389' W`); either takes signs or hemisphere letters. Anything else is searched as a place
  name with OpenStreetMap Nominatim; when several places match, you choose one. The place stays marked until the
  next search or a click on the mark.

**My location**
: Centres the map on where this device is. Only in a browser, on a device that can find its location; not in
  the desktop window.

The route is drawn in magenta, or coloured by grade or planned pace (**Colour route** in the Pacing Plan), with
its start, its finish and its waypoints. Moving the pointer along the route moves the cursor on the profile and
on every plot, and the other way round. A right-click (a long press on a touch screen) opens a menu with
**Start a search here** and **End the search here** for Vertmaxxer, and **Copy** for the point's latitude and
longitude.

The map reopens where it was, per profile.

## Route list

The list shows each route's name, distance, gain and source, newest first. The source (**Src**) is **GPX**,
**FIT** or **KML** for an imported file, **Vmx** for a route Vertmaxxer found, and **Act** for an activity sent
from Data and Modeling. The gain follows the route elevation smoothing in [Settings](settings.md).

**Import…**
: A GPX file, a FIT course (its course points become waypoints) or recorded activity, or a KML or KMZ file (its
  lines joined in order, its named points as waypoints), with an optional name (otherwise the file's own). A KML
  file without elevation, as most are, gets it from the elevation data route search uses, which needs an internet
  connection the first time for each area. **File > Import route…** does the same.

**Rename…**
: Also a double-click on the route, or Enter.

**Delete**
: Asks first. Also the Delete or Backspace key.

**Export ▾**
: **GPX** (the route as stored), **GPX with plan times** (the route as planned, its points timed by the
  pacing plan) or **Course (.fit) for the watch**, whose timestamps carry the plan, so the watch's virtual
  partner follows it. The same items are under **File** as **Export route: …**.

The up and down arrow keys move through the list while it has the keyboard focus.

## Elevation profile and plots

The **Plots** tab holds the elevation profile and, with a plan drawn, the Pacing Plan's strips. The **Show**
row has a box for each: **Elevation**, **Grade**, **Effort**, **Pace**, **Elapsed**, **Vert. speed**, **GAP**
and **Heart rate**, and **Actual (GPX times)** for a route recorded with times. The strips are described in
[Pacing Plan](pacing-plan.md#plots).

Every chart shows the values under the cursor in a tooltip, with the interval where it draws a band. A drag
across the profile or a strip selects a stretch, which the map highlights and the Pacing Plan describes (see
[Selection](pacing-plan.md#selection)); a double-click on a chart clears it and shows the whole route again. The
**□** button by a plot's title fills the screen with it; Esc returns.

Pace axes put the faster pace at the top. A planned pace is drawn however slow it is; a recorded pace breaks
where the runner stopped, at a pause in the recording or a speed under 0.2 m/s (134 min/mi, 83 min/km). A pace
axis fits the bulk of the values and any stretch of more than 1 % of them; the rare values beyond it are joined
over by the line, and the cursor still reads them.

## Splits

The split table of the plan, by distance, waypoints or both (**Splits** in the Pacing Plan). A click on a
column heading sorts by it: ascending, then descending, then back to the order along the route. A click on a row
shows that point on the profile and the map. **Save as CSV** saves the table for a spreadsheet. When the grade
adjustment has uncertainty, the heading names the interval level.

## Info

The selected route's name, source, creation time, distance, gain, **Surface** (the shares of road and trail, once
the route has [map labels](pacing-plan.md#road-and-trail-on-a-route), else *not known* and why) and number of waypoints, and details the
source recorded (a search's settings, for example), with **Download GPX** and **Rename…**.
