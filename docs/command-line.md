# Command line

## `mikes-app`

```
mikes-app [--port PORT] [--data DIR]
```

Starts the app's server on `127.0.0.1` and opens the app in its own window.

`--port`
: The port, 8765 by default. If it is busy, the window takes a free one, and the interface's preferences, which
  the window keeps per port, start empty there.

`--data`
: The data folder: by default `$MIKES_APP_HOME`, else `~/mikes-app-data`.

If the app is already running on the same port with the same data folder, `mikes-app` opens a second window on
it instead of starting another server.

## `mikes-app serve`

```
mikes-app serve [--host HOST] [--port PORT] [--data DIR] [--no-browser]
```

Runs the server without a window and opens the app in your browser, once the server is up.

`--host`
: The address to listen on, `127.0.0.1` (this computer only) by default.

`--port`
: The port, 8765 by default. Unlike the window, `serve` does not move to a free port: on a busy one it stops
  with an error.

`--data`
: As for `mikes-app`.

`--no-browser`
: Do not open a browser.

There are no logins: anyone who can reach the address can use the app and its data. Keep the default host unless
you know who can reach the one you choose.

## `mikes-app import-legacy`

```
mikes-app import-legacy [--profile ID] [--runs DIR] [--rides DIR] [--road-table FILE] [--trail-table FILE] [--data DIR]
```

Copies FIT files, and optionally grade tables, into a profile; the sources are only read.

`--profile`
: The profile's id, `me` by default; created if missing.

`--runs`, `--rides`
: A folder whose `.fit` files (in it and in its subfolders) are copied into the library. Either can be given more
  than once. Files already in the library, duplicates and unreadable files are skipped and counted.

`--road-table`, `--trail-table`
: A grade table (grade in % and factor columns) to import and make the current road or trail grade adjustment.

`--data`
: As for `mikes-app`.

## `mikes-app install-launcher`

```
mikes-app install-launcher [--port PORT] [--data DIR]
```

macOS only. Puts **Mike's App** in `~/Applications`, so that Spotlight, Launchpad and the Dock start the app as
`mikes-app` does, in its own window. Running it again replaces the launcher.

The launcher runs the installation it was made from, so `uv tool upgrade` and **Update** need no new launcher;
a reinstall with another Python does. Its output goes to `~/Library/Logs/mikes-app.log`.

`--port`, `--data`
: Options the launcher passes on to `mikes-app`. Without them, it uses that command's defaults.

## Environment variables

`MIKES_APP_HOME`
: The data folder, when `--data` is not given.

`MIKES_APP_NOMINATIM`
: Another Nominatim server, such as one you run yourself, for place lookups and **Go to…**.

`VERTMAXXER_CACHE`
: Where vertmaxxer keeps downloaded map and elevation data, `~/.cache/vertmaxxer` by default.

`GARMIN_PERSONAL_API_KEY`
: A Garmin key that **Use this computer's key** in the Garmin sync dialog can copy into a profile.
