# Troubleshooting

`mikes-app: command not found`
: `uv tool install` put the command in `~/.local/bin`, which is not on your `PATH`. Run `uv tool update-shell`
  and open a new terminal.

The install fails to fetch from GitHub
: uv fetches the app, hrmodel and vertmaxxer from GitHub with git. Install git (`git --version` checks it), and
  check that this computer can reach github.com.

"pywebview is missing from this installation", or no window opens on Linux
: The window needs the system's web view. On Linux, install with the `gtk` or `qt` extra (see
  [Getting started](getting-started.md#macos-and-linux)). Meanwhile `mikes-app serve` works in a browser.

The app opens with an empty map view, panels unfolded, and no typed workout
: Port 8765 was busy, so the window took another port, where its saved preferences do not apply. Close whatever
  holds 8765, or always start with the same `--port`.

After an update, the window still shows the old interface
: **View > Reload** in the window's menu bar (not the app's own **View** menu) loads the pages afresh. A change
  to the Python code needs the app restarted.

Vertmaxxer says "The route finder needs vertmaxxer"
: The app was installed without the `finder` extra. Install again with `mikes-app[finder,garmin]`, then restart
  it.

A route search fails while downloading
: The search downloads map data from the Overpass API, which is sometimes busy (vertmaxxer retries for about five
  minutes), and US elevation from the USGS, whose service sometimes fails. Try again later, or set
  **Elevation** to `terrarium` (the AWS terrain tiles) in Vertmaxxer's **Advanced…** dialog.

Garmin sync is unavailable, or fails
: A message says what is wrong. Without the `garmin` extra there is no sync. A rejected key needs a new one from
  Garmin Connect > Settings > Personal API token, pasted in **Garmin > Sync…**.

Places stay blank
: Either you have not agreed to look them up (**Garmin > Look up places…**), or Nominatim refused or failed;
  the lookup's message says which. Running it again carries on where it stopped.

**My location** cannot get a location
: The desktop window never gets a location from the system: use **Go to…** or **Pick on map**. In a browser,
  **My location** works on the computer running the app, with the app opened at `localhost` or `127.0.0.1`, once
  you allow the browser to share your location.

A model file is greyed in the **Model** list
: Its tooltip lists the problems; `hrmodel.models.check_model(MODEL)` gives the same list. Reload the page after
  fixing the file.

A session is marked **flags differ**, or a fit is marked for other settings
: The session's flagged stretches, or the profile's grade window or speed source, changed after the fit was made.
  **Refit…** under **Result** applies changed flags, keeping the fit's own grade window and speed source; to
  take up changed settings, fit again with **Fit**.

"The saved settings were not usable … showing the defaults"
: A route's saved plan referred to something gone, such as a deleted grade adjustment. The plan is shown with the
  defaults; your next change saves new settings.

A job keeps running after the window closed
: Fits, syncs and searches run in their own processes and carry on; the next start shows them in the status bar.
  **Stop** there asks a job to stop and keep what it has. The button then reads **Kill**, which ends the job at
  once.

Running the tests or `uv run` fails with import errors
: Your shell probably exports `PYTHONPATH`, which puts other packages ahead of the project's. See
  [Development](development.md).
