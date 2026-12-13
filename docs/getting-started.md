# Getting started

## Install

The app installs with [uv](https://docs.astral.sh/uv/) (tested with 0.13.13), which fetches it from GitHub with
git, so you need both. To get uv: `brew install uv`, or

```
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Then install the app and start it:

```
uv tool install "mikes-app[finder,garmin] @ git+https://github.com/mikegrudic/mikes-app"
mikes-app
```

`uv tool install` puts the `mikes-app` command in `~/.local/bin`; if that folder is not on your `PATH`,
`uv tool update-shell` adds it. Over SSH, the address `git+ssh://git@github.com/mikegrudic/mikes-app` works as
well.

The heart-rate engine, [hrmodel](https://github.com/mikegrudic/hrmodel), comes from GitHub with the app. The
extras add the rest:

`finder`
: The route finder, [vertmaxxer](https://github.com/mikegrudic/vertmaxxer), also from GitHub. Without it the
  Vertmaxxer side tab says how to add it.

`garmin`
: Garmin sync, through Garmin Connect's Personal API. Without it **Garmin > Sync…** says how to add it.

To update the app, hrmodel and vertmaxxer:

```
uv tool upgrade mikes-app
```

Or from the app: **Help > About Mike's App…** shows the version and commit you have and how the app is installed.
**Check for updates** lists the commits on GitHub since yours. **Update** runs `uv tool upgrade mikes-app` as a
job, shown in the status bar. **Restart now** then closes the window and opens it again on the same port, so the
interface keeps its preferences; in a browser, it reloads the page once the server is back. Neither starts while
a job is queued or running in any profile. After a restart the app is detached from the terminal that started
it, and its output goes to `restart.log` in the data folder. A development checkout is not updated from the app;
the dialog says how.

### macOS and Linux

macOS needs nothing more. The window is drawn by the system's web view through
[pywebview](https://pywebview.flowrl.com/).

On Linux, add the `gtk` extra (`mikes-app[finder,garmin,gtk]`), which needs the system's WebKit2GTK (on Debian
and Ubuntu, `gir1.2-webkit2-4.1`) and, to build PyGObject, the GObject introspection and cairo development
packages. Or add the `qt` extra, which brings Qt with it. Without either, `mikes-app serve` still works in a
browser.

### Windows

The app runs on Windows under WSL 2, in the browser. Install uv and git inside WSL; the install command above
then works as on Linux. Start the app with `mikes-app serve` and open <http://localhost:8765> in a Windows
browser. The desktop window is not used under WSL.

## Run

```
mikes-app
```

This starts the app's server on `127.0.0.1:8765` and opens the app in its own window, which keeps its size and
position between runs. Closing the window, or quitting, stops the server. Jobs already running, such as a fit or
a route search, carry on, and the next start picks them up.

On macOS, `mikes-app install-launcher` adds **Mike's App** to `~/Applications`, so you can start it from Spotlight
or keep it in the Dock.

Running `mikes-app` again while the app is open opens a second window on the same server. If something else
holds port 8765, the window uses a free port. The interface's preferences (map view and layers, typed workouts,
panel layout) are kept per port, so they start empty there. `--port` chooses the port.

In the window:

- **View > Reload** (Cmd+R on macOS), in the window's menu bar rather than the app's own **View** menu, loads the
  pages afresh, for example after an update. A change to the Python code needs a restart instead.
- Saving a file (GPX, course, CSV) asks where, with the system's Save dialog.
- Links to other sites, and **Help > Documentation**, open in your browser.
- **My location** is not available: the system gives the window no location. Use **Go to…** or **Pick on map**.

`mikes-app serve` opens the app in your browser instead, where **My location** works on a device that can find
its location. See [Command line](command-line.md) for the options.

## First steps

1. **Units**: **View > Imperial units** or **Metric units**. Each profile keeps its own.
2. **A route** (GPX, FIT or KML): **File > Import route…**, or **Import…** under the route list on Routes and
   Planning.
   The [Pacing Plan](pacing-plan.md) paces it at once, with a default target time.
3. **Activities**: on Data and Modeling, **Import FIT…** brings in FIT files, and **Garmin > Sync…** downloads
   new runs and virtual rides from Garmin Connect. Other watches, such as COROS, export FIT files to import; see
   [Data and Modeling](data-and-modeling.md).
4. **A fit**: choose the sport and a window of dates, then press **Fit**. The [results](fit-results.md) open
   beside the form.
5. **A forecast**: on [Predict](predict.md), type a workout and press **Predict**.

The first start makes one profile, "Me". **Profile > New…** adds more; each keeps its own activities, fits,
routes and settings. See [Settings](settings.md).
