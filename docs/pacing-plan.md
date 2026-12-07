# Pacing Plan

The Pacing Plan paces the selected route at an even pace, GAP or TAP. Its settings are in the side tab; the numbers, the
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

Two settings make a plan. The **target** sets its level, the total time. **Hold constant** sets its shape, how
that time is shared out along the route: at an even GAP as above, at an even pace, or at an even
[TAP](#average-tap), which runs trail slower so that it is as hard as road by heart rate. Any target goes with any
hold. Instead of a target, a workout can set the time step by step ([below](#holding-to-a-workout)).

## Target

**Total time**, **Average GAP**, **Average pace**, **Average TAP**
: Type any one, the time as h:mm:ss or a pace as m:ss; the others follow from the plan. The one you typed is the
  target and shows in bold. It sets the total time: Total time directly; Average pace over the distance; Average
  GAP over the flat-equivalent distance; Average TAP as the time an even TAP at it takes (road at the TAP, trail
  slower by $\delta$). When the grade adjustment has uncertainty, the others show an interval. Average TAP is
  there only when the plan's [model](#model) has road and trail grade curves ([below](#average-tap)); otherwise it
  is greyed, and hovering it says why.

**Hold constant**
: What the plan keeps even. **GAP**, the default: each stretch takes time in proportion to its effort by the grade
  adjustment. **Pace**: every stretch at the same pace, climbs and descents alike, technical sections still
  slower; the up/down bias has nothing to act on, so it is greyed and set aside. **TAP**: an even GAP with trail
  slowed by $\delta$ ([below](#average-tap)); like Average TAP it needs a model with road and trail grade curves,
  and is greyed otherwise. Changing it replans with the target as typed.

**Default**
: Back to the default target: the GPX's elapsed time, for a route recorded with times; otherwise twice the
  world-record time for the route's flat-equivalent distance.

The note beside **Default** says what the plan holds and where its target came from: **Typed** and the field you
typed in, or **Default** and which default, for example *Even TAP · Typed: total time* or *Even GAP · Default: the
GPX's elapsed time (18:55:38)*. With the default on a recorded route, Total time, Average pace and Average GAP are
the recording's elapsed ones, but Average TAP is still the plan's, which runs through the stops. The
[As recorded](#as-recorded) row gives the run itself.

### Average TAP

The **terrain-adjusted pace (TAP)** is a flat-road-equivalent pace. Trail runs sit higher than road at the same
GAP, by the trail offset $\Delta$ of the plan's [model](#model), the fit the heart-rate strip forecasts with: under
a fit with **Trail offset Δ**, its fitted offset on trail stretches $\Delta_{\mathrm{t}}$ (see
[the model](models.md#trail-stretches-and-the-trail-offset)), else the
[time-matched offset](models.md#road-and-trail-together) of its trail runs' baselines (also when
$\Delta_{\mathrm{t}}$ was held at 0, the fit having no run on both surfaces). TAP turns that into speed: at a TAP whose flat-equivalent speed is $u$, trail is
run at the GAP speed $u - \delta$, with $\delta = \Delta / k_{\mathrm{ss}}$ and $k_{\mathrm{ss}}$ the fit's steady
heart rate per unit of effort, $k + d\,\tau_{\mathrm{w}}$, so that the steady heart rate on trail is that of flat
road at the TAP. On road the TAP is the GAP. Under a fit with **Threshold p_d**, $k_{\mathrm{ss}}$ is $k$ alone
below $p_{\mathrm{d}}$, and where the two paces straddle it, $\delta$ is solved on the fit's steady state
exactly.

Held constant, the TAP gives an even effort in heart rate across road and trail: every stretch at the TAP, trail
slowed by $\delta$, fatigue and bias as for any hold. Under any hold and target, the plan's Average TAP is the TAP
whose even plan takes the same time, and an Average TAP target is the time such a plan takes. Where the plan is
trail:

- for a route a search found, the trail the search found, stretch by stretch, planned as searched or ordinarily;
- for an imported route, the trail OpenStreetMap shows, stretch by stretch (see
  [Road and trail on a route](#road-and-trail-on-a-route)), gaps in the map filled as described there;
- otherwise everywhere, when the grade adjustment is a trail one (made for trail, a fit's trail curve, or the
  current trail adjustment only);
- otherwise nowhere: then TAP is GAP.

With a TAP target or the TAP held, the intervals also take in $\delta$'s uncertainty: each grade-adjustment draw (or
the adjustment itself, without draws) is paired with a draw of the fit, which carries its own
$\Delta_{\mathrm{t}}$, or else with a bootstrap replicate of the time-matched offset.

Two cautions. The match is in heart rate, which is not metabolic cost: running trail at its TAP is as hard as road
by the heart-rate model, not necessarily by energy or by the legs. And the offset is whatever lifts trail runs'
baselines, which may include things other than running on trail, such as trail days being hotter, at altitude, or
at a different time of day. $\delta$ is taken at the average TAP. With $p_{\mathrm{d}} = 0$, the default, it is
the same at any pace; under a fit with Threshold p_d, with fatigue, the pace drifts and the true $\delta$ with it, a
little where the drift crosses $p_{\mathrm{d}}$.

### Holding to a workout

Instead of a target, the plan can hold its pace, GAP or TAP to a workout, step by step. **Hold to a workout…**, under
**Hold constant**, opens an editor for one, written as on the [Predict](predict.md#workout) tab; **Use on a route…**
there sends one here. The editor numbers its lines and marks one that cannot pace the route with **!**, with the
reason in its tooltip and under the editor. Once the workout reads, the plan follows it as you type. **Clear** returns
the plan to its target.

- Repeats unroll in order. A distance step (`2mi`, `400m`) covers that much of the route; a time step (`10min`,
  `1:30`) lasts that long.
- Each step's target is resolved as Predict resolves it, with the profile's [efforts](predict.md#efforts): a pace, a
  percentage of threshold pace, or a named effort such as `easy` or `5k`. **Hold constant** says what it is over the
  step's stretch: the pace itself, the GAP, or the TAP, trail slowed by $\delta$ at that step's TAP. A ramp holds its
  mean speed; a treadmill grade is ignored, since the route has its own.
- Every step needs a pace. A step without a target, at `rest`, at a heart rate or at watts is refused, naming its
  line; so is a ride workout.
- A workout shorter than the route carries its last step on to the finish; a longer one stops there. A note under the
  editor says which and by how much, for example *The workout runs 2.10 mi past the finish; its last 2 steps are not
  used*. Past the finish, a time step counts as the distance it covers at its pace on the flat.

The workout sets the time, so the target is set aside. The four target fields show the plan's results, with intervals
when it has them, and typing in one clears the workout once you confirm. **Default** is greyed, and the note beside it
reads like *Held to the workout (GAP), 9 steps*. **Fatigue** and **Split** are greyed, since each step sets its own
pace, and the numbers leave out Initial and Final. The **up/down bias** and **technical sections** still apply. Each
step's stretch is found at its unbiased held pace, a technical section taking longer; the bias then moves time between
the climbs and descents within the stretch, keeping the stretch's time, as it does over a whole plan. With intervals,
each draw of the grade adjustment (and, holding TAP, of the trail offset) follows the same workout, so a time step can
end at a different place in each.

The splits, plots, heart-rate strip, downloads and Predict's **Route + plan** all take the plan the workout gives.

## Effort

**Fatigue** (% / h)
: How much the pace held constant (pace, GAP or TAP) slows per hour. The plan starts faster and ends slower, with
  the same total time.

**Split** (%)
: The final held pace over the initial one, less one: 5 means the end is 5 % slower than the start. Overrides
  fatigue when it is not zero.

**Up/down bias**
: From −0.05 to +0.05, added to the grade factor per % of grade when the time is shared out. A positive bias runs
  the climbs easier and the descents harder; a negative one the reverse. GAP figures are still measured with the
  unbiased grade adjustment, so the bias shows as a slower or faster GAP on the climbs than on the descents.
  Holding the pace constant leaves it nothing to act on: it is greyed, and a note says it is not used.

## Model

**Model** is the run fit the plan follows. The first entry, **Current** with the fit's name and ★, is the default:
the current run fit, so making another fit current changes every plan left on the default. Any other entry pins
the plan to that fit. The model gives Average TAP, the heart-rate strip and, unless you choose one, the grade
adjustment. A line under the grade adjustment says which, for example *GAP: Strava; TAP and heart rate: Spring
base*. Without a run fit the list shows **No run fit**: the plan then takes the current road grade adjustment and
has no Average TAP and no heart-rate strip.

## Grade adjustment

The first entry, **The model's**, is the default: the model's own grade curves, as **Publish…** would store them,
draws included. A fit with separate road and trail curves gives both, stretch by stretch where the route has road
and trail (see [Road and trail on a route](#road-and-trail-on-a-route)), and its road curve elsewhere. Without a
run fit the first entry is **Current road**, the current road adjustment.

The rest of the list holds the built-in grade adjustments (Strava's, Garmin's and Minetti's), tables you imported,
and the ones you published from a fit (see [Grade adjustment](fit-results.md#grade-adjustment)). Choosing one
plans the whole route with it, for the GAP only: Average TAP and the heart-rate strip still come from the model.
The current road and trail adjustments are marked. A fitted adjustment shows how many parameter draws it carries.

**Import…**
: A table of grade (%) and factor columns: a plain two-column table, an older personal table, or an adjustment
  this app saved. Give it a name and, if you like, a surface. The plan switches to it.

**Manage…**
: Every grade adjustment, with its kind, surface, the grades its data cover (**Support**), its draws, where it
  is current and **Used by**: the searches that scored a route with it and the saved plans that chose it.
  **Import…**, **Delete** and **Set as current road** or **trail** from here. Built-ins cannot be deleted, nor can
  one a search used, since planning that route as searched needs it; a saved plan that chose a deleted one goes
  back to the model's curves. **Delete unused…** lists the stored ones that are not current and that no search
  used, published fits' ticked and imported tables not, and deletes those ticked.

**Intervals**
: 68 % or 95 %, for an adjustment with draws: each draw of the fitted grade factor gives its own plan, and the
  intervals are the spread of those plans. They cover the grade model's uncertainty only, not how you feel on the
  day. 95 % needs at least 200 draws.

A note under the controls gives the share of the route at grades outside the adjustment's support. There a
fitted adjustment is the fit's own grade factor carried on, the same as the heart-rate model's, so a plan at a
fixed GAP holds the forecast heart rate level on any grade. An imported table is carried on by a quadratic of the
same form fitted to its rows, scaled to meet it at each end. Strava's and Garmin's go on in a straight line, and
Minetti's polynomial is extrapolated.

### Road and trail on a route

An imported route, or one sent from an activity, is labelled road or trail stretch by stretch from OpenStreetMap
when it is imported, as trail runs are (see
[Road and trail stretches](data-and-modeling.md#road-and-trail-stretches)): from map data already on this
computer, and otherwise, once you have agreed, from map tiles downloaded for it. Every stretch counts, dirt as
trail. Where the map shows no way, or has no data, a gap up to 2 km long between two stretches of one surface
takes that surface, and any other gap the surface of most of the labelled route (trail on a mountain route, road
on a city one). The labels show as a thin band along the bottom of the elevation profile (grey road, green trail,
brown dirt; half as tall, in the colour it counts as, where the map has nothing), keyed above it, and as a
**Surface** line in the route's details, the share of the distance the map labels. Average TAP and the heart-rate strip read them as they read a searched route's road
and trail, and under a model with separate road and trail curves **The model's** grade adjustment follows them:
road stretches take its road curve, trail stretches its trail curve. Intervals pair the two curves' draws. A route
a search found, planned ordinarily, is split the same way by the search's road and trail, as long as its points
are still the search's. A grade adjustment chosen from the list plans the whole route with it.

### Routes from a search

A route [Vertmaxxer](vertmaxxer.md) found is first planned as searched: on the search's own elevation, with its
road and trail grade adjustments (the model's own curves, rebuilt from that fit, when the search used them), and
under the search's [model](#model), pinned. For a time budget, the budget's pace, GAP or TAP is the target and
also what the plan holds constant; a distance or climb budget holds the GAP. So the plan's time is the time the
search budgeted, even after another fit becomes current. In the **Elevation and grade adjustments** box, **Plan
ordinarily** changes to the route's smoothed elevation and the grade adjustment in the list, and **Plan as
searched** changes back. Average TAP and the heart-rate strip come from the plan's model either way.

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
  counts where the route passes within 100 m of it. A plan with trail and a TAP also gives each split's TAP, except
  beside the recorded columns of **Actual (GPX times)**. Those give each split's recorded time, its difference from
  the plan, its **Actual GAP** and, with a TAP, its **Actual TAP**: the split's recorded time, stops included, over
  its flat-equivalent and TAP-equivalent distance as [As recorded](#as-recorded) counts them.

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

Initial and Final GAP, pace or TAP
: Where the fatigue trend of the held pace starts and ends. Without fatigue both are its average.

Average TAP, Trail GAP at TAP
: Under a model with road and trail grade curves: the average TAP, and the trail GAP that matches it, slower by
  $\delta$. The interval is $\delta$'s, over the fit's draws and the offset's bootstrap. The tooltip gives $\delta$
  as a pace difference and in m/s, and the trail offset.

Distance, Time, Average pace and Average speed are the whole plan's. With intervals, each number that depends on the
grade adjustment shows its range.

### As recorded

For a route recorded with times, a row of its own under the plan's numbers gives the run as its GPX's timestamps
have it. Nothing in the plan changes it: not the target, Hold constant, fatigue or bias. It has two times, and over
each the average pace, GAP and TAP:

Elapsed
: From the first timestamp to the last, stops included.

Moving
: The stretches between track points covered at 0.2 m/s (134:07 /mi) or faster, the speed under which the app
  counts a recording as standing still. A stop the watch recorded as one long stretch counts as stopped too.

Each average is the time over a distance:

- **Pace**: the distance (for Moving, of the moving stretches);
- **GAP**: the flat-equivalent distance, by the plan's grade adjustment with its technical sections, as for the
  plan's own GAP;
- **TAP**: the TAP-equivalent distance, by the plan's [model](#model). Each moving stretch counts at the TAP whose
  GAP on its surface is the stretch's own: on road the GAP itself; on trail faster, by $\delta$ at that speed
  (with $p_{\mathrm{d}} = 0$, one $\delta$ throughout). Stopped stretches count none, so Elapsed and Moving TAP
  share a distance and differ by the time alone.

TAP needs a model with road and trail grade curves; without one its cells are empty, and hovering one says why.
The caption names the grade adjustment and the model.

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
: The plan along the route. Pace and Elapsed carry a band when the grade adjustment has uncertainty (or, with a
  TAP target or the TAP held, the trail offset).

Heart rate
: The [Predict](predict.md) tab's forecast for this plan under its [model](#model), with the trend baseline
  for today. Under a fit with separate road and trail grade curves it runs on trail when the plan's grade
  adjustment is a trail one (made for trail, a fit's trail curve, or the current trail adjustment only), else on
  road, on that surface's baseline trend. For a route with road and trail from a search or map labels, each
  stretch is on the surface the search found or the map shows, with one baseline: the road runs' trend, the trail
  offset added on trail, as for Average TAP (a fit's own $\Delta_{\mathrm{t}}$, which its model adds). With the
  TAP held constant the strip is then level across road and trail once the slow stage has settled. Off until ticked, and
  computed only while shown.

Actual (GPX times)
: For a route recorded with times: draws the recording over the plan in the Pace, Elapsed, Vert. speed and GAP
  strips, and adds its split times, GAP and, with a TAP, TAP to the splits. With **Per-unit step averages** and a
  TAP, the GAP strip also draws the recording's TAP per mile or kilometre, its time over its TAP-equivalent
  distance.
