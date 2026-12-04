# Mike's App

Heart-rate model fitting, HR prediction, pacing plans and max-gain route finding in one browser app.
The compute runs in a Python process on your own machine; the browser tab is its window.

## Install

```
python -m venv .venv
.venv/bin/pip install -e ".[test]"
.venv/bin/pip install "vertmaxxer @ git+https://github.com/mikegrudic/vertmaxxer"   # route finder
```

## Run

```
.venv/bin/mikes-app serve
```

Data lives in `~/mikes-app-data/` (override with `MIKES_APP_HOME`).

## Test

```
.venv/bin/pytest
```
