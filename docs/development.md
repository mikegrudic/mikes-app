# Development

## Setting up

```
git clone https://github.com/mikegrudic/mikes-app && cd mikes-app
uv sync --extra test --extra finder --extra garmin   # .venv, as pyproject.toml says
uv run playwright install chromium                   # only for the browser tests
uv run pytest
uv run mikes-app                                     # the app from this checkout
```

The server is FastAPI (`src/mikes_app/server`), the numerics are in `src/mikes_app/core`, long work runs as jobs
in their own processes (`src/mikes_app/jobs`), and the interface is plain HTML, CSS and JavaScript modules with no
build step (`src/mikes_app/static`). The desktop window is `src/mikes_app/desktop.py`.

To work on hrmodel or vertmaxxer alongside the app, install your checkouts over the GitHub versions and run with
`--no-sync`, since a plain `uv run` or `uv sync` puts the GitHub versions back:

```
uv pip install -e ~/code/hrmodel -e ~/code/vertmaxxer
uv run --no-sync pytest                              # likewise: uv run --no-sync mikes-app
```

`pyproject.toml` names no local paths, so the project still installs for anyone without those checkouts.

If your shell exports `PYTHONPATH`, run `uv sync`, `uv run` and the tests with `env -u PYTHONPATH`. Otherwise the
packages it names come ahead of the environment's own, and pytest itself fails to import. The installed
`mikes-app` ignores other Pythons' site-packages on `PYTHONPATH` by itself.

## Tests

```
uv run pytest                                # all but the slow and network tests
uv run pytest -m "local or not local"        # every test, slow and network ones too
uv run pytest -n0 tests/ui/test_shell.py     # serially, e.g. to debug one test with print or pdb
```

Tests run in parallel on up to 8 workers (pytest-xdist), about 1.5 minutes for the default set on 16 cores.

The browser tests (`tests/ui`) drive the real server in Playwright's Chromium, with map tiles answered locally.
Fixtures derived from real activities live only in `tests/local/`, which git ignores; tests marked `local` need
such private data and skip without it. Two tests marked `network` query Nominatim and run a real route search.
Regression fixtures from the scripts this app replaced (`tests/data/legacy_*.npz`, `tests/data/pacing_goldens.json`,
`tests/local/model_goldens_*.npz`) were computed once and are fixed. The app and its tests need nothing outside this
repository; the tools that wrote the fixtures, which needed those old scripts, are in git history
(`tests/tools/`).

The tests of **Help > About Mike's App…** point the app at stand-ins through the environment, so nothing reaches
GitHub or the real installation: `MIKES_APP_DIST_INFO` (the installation to describe), `MIKES_APP_UPDATES_URL`
(GitHub's API), `MIKES_APP_UPDATES_GIT` (the repository for `git ls-remote`) and `MIKES_APP_UV` (uv).

## Screenshots

The images in `docs/images/` come from `tools/screenshots.py`. It starts the app on a temporary data folder with
synthetic runs, a rolling fit of them, the public Escarpment race route from `tests/data`, and one short route
search on OpenStreetMap data from the bandstand on the Cold Spring, NY waterfront. It then captures each panel in
Chromium at 1100 × 780 CSS pixels, device scale 2. Run it after interface changes:

```
uv run python tools/screenshots.py                       # all of them, into docs/images/
uv run python tools/screenshots.py --only predict        # just some
```

It needs the `test` and `finder` extras, Chromium for Playwright and internet access (map tiles, and the
search's map and elevation data), and takes about a minute.

The held-out figure in [The model](models.md#a-held-out-run) is the one image from real data. It comes from
`tools/heldout_figure.py`, which draws one run's held-out line, as the Sessions view computes it, from a data
folder. Give it a copy, since the server writes caches into it:

```
uv run python tools/heldout_figure.py --data COPY --date 2026-11-11
```

## This documentation

The documentation is Markdown (MyST) in `docs/`, built with Sphinx in the app's own look
(`docs/_themes/win95`, which takes 98.css and KaTeX from the app's `static/vendor` at build time):

```
python -m venv /tmp/docs-env && /tmp/docs-env/bin/pip install -r docs/requirements.txt
/tmp/docs-env/bin/sphinx-build -W docs docs/_build/html
```

`.readthedocs.yaml` builds the same on Read the Docs, where a warning fails the build.
