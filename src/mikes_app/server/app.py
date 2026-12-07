"""FastAPI app factory. The server validates and serializes; numerics live in ``core`` and long work in jobs."""

import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from mikes_app import updates
from mikes_app.jobs.runner import Runner
from mikes_app.server import (
    routes_activities,
    routes_curves,
    routes_efforts,
    routes_finder,
    routes_fits,
    routes_geocode,
    routes_jobs,
    routes_meta,
    routes_places,
    routes_plan,
    routes_predict,
    routes_routes,
    routes_share,
    routes_surfaces,
    routes_update,
    routes_workouts,
)
from mikes_app.server.jsonutil import NumpyJSONResponse
from mikes_app.store import fs

STATIC = Path(__file__).resolve().parent.parent / "static"


class _RevalidatingStatic(StaticFiles):
    # Without a build step module URLs never change, so make the browser revalidate instead of guessing.
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def create_app(data_root=None) -> FastAPI:
    root = fs.data_root(data_root)
    runner = Runner(root)

    @asynccontextmanager
    async def lifespan(app):
        runner.start()
        yield
        runner.close()

    app = FastAPI(title="Mike's App", lifespan=lifespan, default_response_class=NumpyJSONResponse)
    app.state.root = root
    app.state.runner = runner
    app.state.local_mode = True  # the server runs on its user's own machine
    app.state.instance = uuid.uuid4().hex  # tells a restarted server from this one
    app.state.install = updates.install_info()  # what this server runs, whatever an update installs later
    app.state.relaunch = None  # a restart.Relaunch when the command line started the server

    @app.exception_handler(StarletteHTTPException)
    def http_error(request, exc):
        return _error(exc.status_code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    def validation_error(request, exc):
        parts = [f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()]
        return _error(422, "; ".join(parts))

    @app.exception_handler(fs.NotFound)
    def not_found(request, exc):
        return _error(404, str(exc))

    @app.exception_handler(ValueError)
    def bad_request(request, exc):
        return _error(400, str(exc))

    @app.exception_handler(Exception)
    def internal_error(request, exc):
        return _error(500, f"internal error: {type(exc).__name__}: {exc}")

    for module in (
        routes_meta,
        routes_routes,
        routes_jobs,
        routes_plan,
        routes_finder,
        routes_activities,
        routes_fits,
        routes_efforts,
        routes_curves,
        routes_workouts,
        routes_predict,
        routes_geocode,
        routes_places,
        routes_surfaces,
        routes_share,
        routes_update,
    ):
        app.include_router(module.router)

    # The page refers to its files by relative URL, so the static tree sits at the root, after the API routes.
    app.mount("/", _RevalidatingStatic(directory=STATIC, html=True), name="static")
    return app
