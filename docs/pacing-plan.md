# Pacing Plan

The Pacing Plan paces the selected route at an even effort. Its settings are in the side tab; the numbers, the
plots and the splits are in the centre, under the map. Every change replans at once, and each route keeps its
own settings.

```{image} images/pacing-plan.png
:alt: The plan's numbers and plots for the Escarpment race route
```

## How a plan is made

Running a metre of route costs an effort that depends on its grade: the **grade adjustment** gives that cost as a
factor of flat running, f(grade). An even-effort plan spends time on each stretch in proportion to its effort, so
it is slower on climbs and on steep descents and faster on gentle descents. The route's length weighted by the
factor is its **flat-equivalent distance**, and the time over it is the **grade-adjusted pace (GAP)**.

## Target

**Total time**, **Average GAP**, **Average pace**
: Type any one, the time as h:mm:ss or a pace as m:ss; the other two follow from the plan. The one you typed is
  the target and shows in bold. When the grade adjustment has uncertainty, the other two show an interval.

**Default**
: Back to the default target: the time a recording took, for a route recorded with times; otherwise twice the
  world-record time for the route's flat-equivalent distance.

## Effort

**Fatigue** (% / h)
: How much the GAP slows per hour. The plan starts faster and ends slower, with the same total time.

**Split** (%)
: The final GAP over the initial GAP, less one: 5 means the end is 5 % slower than the start. Overrides fatigue
  when it is not zero.

**Up/down bias**
: From −0.05 to +0.05, added to the grade factor per % of grade when the time is shared out. A positive bias runs
  the climbs easier and the descents harder; a negative one the reverse. GAP figures are still measured with the
  unbiased grade adjustment, so the bias shows as a slower or faster GAP on the climbs than on the descents.

## Grade adjustment

The list holds the built-in grade adjustments (Strava's, Garmin's and Minetti's), tables you imported, and the
ones you published from a fit (see [Grade adjustment](fit-results.md#grade-adjustment)). The current road and
trail adjustments are marked; a new plan starts with the current road one. A fitted adjustment shows how many
parameter draws it carries.

**Import…**
: A table of grade (%) and factor columns: a plain two-column table, an older personal table, or an adjustment
  this app saved. Give it a name and, if you like, a surface. The plan switches to it.

**Manage…**
: Every grade adjustment, with its kind, surface, the grades its data cover (**Support**), its draws and where it
  is current. **Import…**, **Delete** (not the built-ins) and **Set as current road** or **trail** from here.

**Intervals**
: 68 % or 95 %, for an adjustment with draws: each draw of the fitted grade factor gives its own plan, and the
  intervals are the spread of those plans. They cover the grade model's uncertainty only, not how you feel on the
  day. 95 % needs at least 200 draws.

A note under the controls gives the share of the route at grades outside the adjustment's support. There a
fitted adjustment is the fit's own grade factor carried on, the same as the heart-rate model's, so a plan at a
fixed GAP holds the forecast heart rate level on any grade. An imported table is carried on by a quadratic of the
same form fitted to its rows, scaled to meet it at each end. Strava's and Garmin's go on in a straight line, and
Minetti's polynomial is extrapolated.

### Routes from a search

A route [Vertmaxxer](vertmaxxer.md) found is first planned as searched: on the search's own elevation, with its
road and trail grade adjustments, and for a time budget with the budget's GAP or pace as the target, so the
plan's time is the time the search budgeted. In the **Elevation and grade adjustments** box, **Plan ordinarily**
changes to the route's smoothed elevation and one grade adjustment, and **Plan as searched** changes back.

## Course

**Smoothing**
: The route elevation smoothing, from 0 to 1000 m. It is the profile's setting (also under **Profile >
  Settings…**), so it changes every route's plan and the gain in the route list.

**Reverse route**
: Plan the route in the other direction.

**Technical sections**
: Stretches that cost more effort. One per line, `start-end percent`, in miles or kilometres along the route as
  shown: `3.2-4.5 20` makes that stretch cost 20 % more. A negative percent makes a stretch easier.

## Splits and display

**Splits**
: **Distance only** (every mile or kilometre), **Distance + waypoints**, or **Waypoints only**. A waypoint
  counts where the route passes within 100 m of it.

**Units**
: Imperial or metric for this plan, whatever the profile's units.

**Per-unit step averages**
: Draws the Effort, Pace, Vert. speed and GAP strips as averages over each mile or kilometre.

**Colour route**
: Colours the route on the map by **Grade** or **Planned pace**, with a legend.

**Download course (.fit)** and **Download GPX**
: The plan for the watch, its timestamps following the plan, or as a GPX file with timed points.

## The numbers

Flat-equivalent
: The distance weighted by the grade adjustment and technical sections; the bias does not change it.

Total gain
: Climbing after the elevation smoothing.

Grade range
: The steepest descent and climb.

Average GAP
: The time over the flat-equivalent distance.

Initial GAP, Final GAP
: Where the fatigue trend starts and ends. Without fatigue both are the average GAP.

Distance, Time, Average pace and Average speed are the whole plan's. With **Actual (GPX times)**, **Recorded
time** and **Recorded GAP** are added. With intervals, each number that depends on the grade adjustment shows its
range.

## Selection

A drag across the profile or a strip selects a stretch. The **Selection** box gives its length, gain and loss,
average and steepest grades, flat-equivalent distance, planned time, arrival time and average pace and GAP.
**Zoom to selection** shows only that stretch on the profile and the strips, and **Add as technical section**
writes its line, asking for the extra effort. A double-click on a chart clears the selection and shows the whole
route again.

## Plots

The boxes in the **Show** row under the map choose the strips:

Grade
: The smoothed grade, in %.

Effort
: The effort per metre as a multiple of flat running: the grade factor with technical sections.

Pace, Elapsed, Vert. speed, GAP
: The plan along the route. Pace and Elapsed carry a band when the grade adjustment has uncertainty.

Heart rate
: The [Predict](predict.md) tab's forecast for this plan, with its defaults: the current run fit and the trend
  baseline for today. Under a fit with separate road and trail grade curves it runs on trail when the plan's grade
  adjustment is a trail one (made for trail, a fit's trail curve, or the current trail adjustment only), or, as
  searched, when most of the route is trail; else on road. Off until ticked, and computed only while shown.

Actual (GPX times)
: For a route recorded with times: draws the recording over the plan in the Pace, Elapsed, Vert. speed and GAP
  strips, and adds its split times and GAP to the splits.
