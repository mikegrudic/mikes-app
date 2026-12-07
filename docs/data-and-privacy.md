# Data and privacy

Everything the app knows about you stays on your machine, in plain files. Nothing is sent anywhere except the
requests listed below, and there are no accounts, analytics or telemetry.

## Where files live

The data folder is `~/mikes-app-data/`, or the folder given by `--data` or the `MIKES_APP_HOME` environment
variable. In it:

`window.json`
: The desktop window's size and position.

`restart.log`
: The app's output since its last restart from **Help > About Mike's App…**.

`models/`
: Model files of your own (see [Writing your own model](models.md#writing-your-own-model)).

`profiles/<profile>/`
: One folder per profile:

  - `profile.json`: the profile's name, units and settings.
  - `activities/raw/`: your FIT files, as imported. The only files that cannot be made again from the others.
  - `activities/annotations.json`: exclusions, surfaces you set, and stretches flagged as bad data.
  - `routes/`: each route's GPX file as given, its details, and its saved plan settings.
  - `fits/`: each fit's parameters, draws, baselines and checks; which fit is current; the forecast errors of new
    sessions.
  - `curves/`: imported and published grade adjustments, and which are current.
  - `workouts/` and `predict_settings.json`: saved workouts and Predict's efforts.
  - `places.json`: looked-up place names, by rounded start position.
  - `routes/<route>/surface.json`: a route's map labels, road or trail by stretch (see
    [Trail maps](#trail-maps)).
  - `secrets/`: the Garmin key, if you stored one.
  - `jobs/`: each job's request, progress, log and result.
  - `cache/`: decoded activities and other derived files, which can be deleted. Among them are `cache/surface/`
    (trail runs' map labels) and `cache/surface-map/` (the map data's ways in the form the labelling reads, and
    the map tiles found empty).

Outside the data folder are the interface preferences, in the web view's storage (see [Settings](settings.md)),
and vertmaxxer's cache of downloaded map and elevation data, in `~/.cache/vertmaxxer` (or `VERTMAXXER_CACHE`).
The map tiles downloaded for map labels join that cache.

## What is sent, and when

### Map tiles

The map loads its images from the basemap you choose: the USGS (`basemap.nationalmap.gov`), OpenTopoMap
(`tile.opentopomap.org`) or OpenStreetMap (`tile.openstreetmap.org`), and, with **Hillshade**, the AWS terrain
tiles (`s3.amazonaws.com`). Each request names only a tile's zoom level and coordinates, so it reveals the area
on screen, along with what any web request carries (your IP address, and the web view's name and version).

### Go to

Text typed in **Go to…** that the app reads as coordinates is sent nowhere. Anything else goes, as typed, to
OpenStreetMap Nominatim's search (`nominatim.openstreetmap.org`). Degrees and minutes without the minute mark
(`42 18.764 N, 74 11.389 W`) are not read as coordinates: write `42° 18.764' N, 74° 11.389' W`, or decimal
degrees.

### Place names

The names of the towns where activities start come from Nominatim's reverse lookup, and only after you agree
(see [Places](data-and-modeling.md#places)).

What is sent
: The activity's first GPS position, rounded to 3 decimals (about 100 m), with fixed parameters (format, zoom
  level, language) and the app's name and version as its User-Agent. Nothing else: no activity id, name, time or
  profile detail. Indoor and virtual activities have no start position and send nothing.

When
: Once you agree, every start not yet named, then the starts of new activities after each sync or import. At
  most one request a second, **Go to…** searches included. Listing activities never sends anything.

Kept
: In `places.json`, one entry per rounded start with its short label, full name and the date looked up, so no
  start is asked about twice. A start Nominatim had no place for is asked again after 90 days, a failed lookup
  after 7. If Nominatim refuses (HTTP 429 or 403), fails or cannot be reached, the lookup stops with a message
  and places stay blank until the next one.

Leaving it off
: Answer **Not now**, or never agree, and nothing is sent. After **Not now** the question is not asked again;
  **Garmin > Look up places…** still works, after its explanation. Untick **Garmin > Look up places after
  imports** to stop the automatic lookups. `MIKES_APP_NOMINATIM` points the app at another Nominatim server, such
  as one you run yourself, for both lookups and **Go to…**.

### Trail maps

The map labels of trail runs and routes (see
[Road and trail stretches](data-and-modeling.md#road-and-trail-stretches)) come from OpenStreetMap data already
on this computer where it covers them, and then nothing is sent. Map tiles for the rest are downloaded from the
Overpass API, and only after you agree.

What is sent
: One request per map tile, as an Overpass query: the tile's four corners and the kinds of way wanted (streets,
  roads, paths, tracks, steps). A tile is a square of the fixed slippy-map grid at zoom 13, about 4 km across at
  40° latitude, the same for every run in it. Nothing about a run or a route is sent: not its track, time, id or
  name, nor anything about the profile. The requests go through vertmaxxer, with its User-Agent (`vertmaxxer/0.1`
  and its GitHub address), to `overpass-api.de`, or to `overpass.openstreetmap.fr` when the first fails. The set
  of tiles asked for does show roughly where you run, a few kilometres at a time.

When
: Once you agree, the tiles that the uncovered stretches of trail runs and routes need, one at a time, a second
  apart. Routes' tiles go first, and routes are labelled again before trail runs' tiles start. After that, the
  tiles of new trail runs are asked for after each sync or import, and those of routes as they are imported. A
  tile is never asked for twice: it joins vertmaxxer's cache, where route searches use it too, and a tile with no
  ways is remembered in the profile for 90 days. A run or route that would need more than 150 tiles (a
  long-distance trail) is labelled from the cache alone. Labelling, listing and fitting never send anything.

Leaving it off
: Answer **Not now**, or never agree, and nothing is sent; runs are still labelled where the cache covers them.
  After **Not now** the question is not asked again; **Garmin > Look up trail maps…** still works, after its
  explanation. Untick **Garmin > Look up trail maps after imports** to stop the downloads. If Overpass refuses or
  cannot be reached, the job stops with a message, keeping the labels made so far.

### Garmin Connect

**Garmin > Sync…** asks Garmin Connect's Personal API, with your key, for the list of activities in the period
you chose and downloads the FIT files of those not yet in the library. Nothing is uploaded to Garmin.

### Route searches

A Vertmaxxer search, or **Add summit side trips…**, downloads the area's OpenStreetMap trails and roads (and, for
side trips, named summits) from the Overpass API: `overpass-api.de`, with `overpass.openstreetmap.fr` as a
fallback. Its elevation comes from the USGS 3DEP elevation service (`elevation.nationalmap.gov`) in the United
States and from the AWS terrain tiles elsewhere; the **Elevation** advanced option chooses. The map requests name
points with a radius around each: the starts and end, or for side trips points along the route. The elevation
requests name the tiles that cover the area. Vertmaxxer caches what it downloads, so a second search nearby may
send nothing.

### Installing and updating

`uv tool install` and `uv tool upgrade` fetch the app, hrmodel and vertmaxxer from GitHub and their other
packages from the Python Package Index.

**Check for updates**, in **Help > About Mike's App…**, contacts `api.github.com` when you click it, and at no
other time. It sends the commit you have, with the app's name and version as its User-Agent, and gets back the
commits since. If GitHub's API fails, `git ls-remote` asks `github.com` for the latest commit instead. **Update**
runs `uv tool upgrade mikes-app`.
