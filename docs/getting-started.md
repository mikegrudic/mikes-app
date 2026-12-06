# Getting started

## Install

The app installs with [uv](https://docs.astral.sh/uv/) (tested with 0.13.13). To get uv: `brew install uv`, or

```
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Then install the app and start it:

```
uv tool install "mikes-app[finder,garmin] @ git+ssh://git@github.com/mikegrudic/mikes-app"
mikes-app
```

`uv tool install` puts the app in an environment of its own and the `mikes-app` command in `~/.local/bin`; if
that folder is not on your `PATH`, `uv tool update-shell` adds it.

The repository is private, so the `git+ssh` address uses your GitHub SSH key. With a GitHub credential in git
instead (for example after `gh auth setup-git`), use `git+https://github.com/mikegrudic/mikes-app`.

The heart-rate engine, [hrmodel](https://github.com/mikegrudic/hrmodel), comes from GitHub with the app. The
extras add the rest:

`finder`
: The route finder, [vertmaxxer](https://github.com/mikegrudic/vertmaxxer), also from GitHub. Without it the
  Vertmaxxer panel says it is unavailable.

`garmin`
: Garmin sync, through Garmin Connect's Personal API.

To update the app, hrmodel and vertmaxxer to their latest versions on GitHub:

```
uv tool upgrade mikes-app
```

### macOS and Linux

macOS needs nothing more. The window is drawn by the system's web view through
[pywebview](https://pywebview.flowrl.com/).

On Linux, add the `gtk` extra (`mikes-app[finder,garmin,gtk]`), which needs the system's WebKit2GTK (on Debian
and Ubuntu, `gir1.2-webkit2-4.1`) and, to build PyGObject, the GObject introspection and cairo development
packages. Or add the `qt` extra, which brings Qt with it. Without either, `mikes-app serve` still works in a
browser.

### Windows

The app does not start on Windows itself, because it relies on facilities only Unix systems have. It runs under
WSL 2 (the Windows Subsystem for Linux), in the browser. These steps have not been tried on a real Windows
machine; please report what goes wrong.

1. In PowerShell run as administrator, run `wsl --install`, then restart. This installs Ubuntu.
2. In the Ubuntu shell, install uv with the `curl` command above.
3. Set up git with an SSH key that has access to the repository (or a credential for the `git+https` form).
4. Run the same `uv tool install` command as above, then `mikes-app serve`.
5. Open <http://localhost:8765> in a Windows browser. WSL 2 forwards `localhost` by default; if it does not,
   `hostname -I` in the Ubuntu shell gives the address to use instead of `localhost`.

Importing FIT and GPX files and saving exports go through the browser, so they use ordinary Windows folders. The
app's own data folder is inside the Linux file system (`~/mikes-app-data` in WSL). The desktop window is not used
under WSL. **My location** works if the Windows browser is allowed to find your location.

## Run

```
mikes-app
```

This starts the app's server on `127.0.0.1:8765` and opens the app in its own window, which keeps its size and
position from one run to the next. Closing the window, or quitting, stops the server. Jobs already running, such
as a fit or a route search, carry on in their own processes, and the next start picks them up.

If port 8765 is busy, the window uses a free port. The window keeps the interface's preferences (map view and
layers, typed workouts, panel layout) per port, so on another port they start empty; `--port` chooses the port.
Running `mikes-app` again while the app is open opens a second window on the same server.

In the window:

- **View > Reload** (Cmd+R on macOS) loads the pages afresh, for example after an update. A change to the
  Python code needs a restart instead.
- Saving a file (GPX, course, CSV) asks where, with the system's Save dialog.
- Links to other sites, and **Help > Documentation**, open in your browser.
- **My location** is not available, because the system gives the window no location. Use **Go to…** or **Pick
  on map** instead.

`mikes-app serve` opens the app in your browser instead of its own window. **My location** works only in a
browser, on a device that can find its location. See [Command line](command-line.md) for the options.

## First steps

1. **Units**: **View > Imperial units** or **Metric units**. Each profile keeps its own.
2. **A route**: **File > Import GPX…**, or **Import…** under the route list on Routes and Planning. The
   [Pacing Plan](pacing-plan.md) paces it at once, with a default target time.
3. **Activities**: on Data and Modeling, **Import FIT…** brings in FIT files, and **Garmin > Sync…** downloads
   new runs and rides from Garmin Connect. See [Data and Modeling](data-and-modeling.md).
4. **A fit**: choose the sport and a window of dates, then press **Fit**. The [results](fit-results.md) open
   beside the form.
5. **A forecast**: on [Predict](predict.md), type a workout and press **Predict**.

The first start makes one profile, "Me". **Profile > New…** adds more; each keeps its own activities, fits,
routes and settings. See [Settings](settings.md).
