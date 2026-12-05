"""App metadata and profiles."""

from importlib.metadata import version
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from mikes_app.store.profiles import (
    SETTING_LIMITS,
    SETTINGS,
    create_profile,
    get_settings,
    list_profiles,
    update_profile,
    update_settings,
)

router = APIRouter()


class ProfileCreate(BaseModel):
    name: str


class ProfilePatch(BaseModel):
    name: str | None = None
    units: Literal["imperial", "metric"] | None = None


class SettingsPatch(BaseModel):
    route_smooth_m: float | None = None
    search_smooth_m: float | None = None
    grade_half_m: float | None = None


SETTING_TEXT = {
    "route_smooth_m": (
        "Route elevation smoothing",
        "Smooths a route's elevation for the planner (profile, grade, splits) and the route list's gain.",
    ),
    "search_smooth_m": (
        "Vertmaxxer search smoothing",
        "Smooths elevation inside a route search; the Sicko option overrides it with none.",
    ),
    "grade_half_m": (
        "Model grade window",
        "Half-width of the window that turns recorded altitude into grade for the running model; "
        + "a fit keeps the window it was made with.",
    ),
}


def settings_out(values: dict) -> dict:
    return {
        "settings": values,
        "fields": [
            {"key": k, "label": SETTING_TEXT[k][0], "help": SETTING_TEXT[k][1], "unit": "m", "default": d,
             "min": SETTING_LIMITS[k][0], "max": SETTING_LIMITS[k][1], "str": f"{values[k]:g} m"}
            for k, d in SETTINGS.items()
        ],
    }  # fmt: skip


def profile_out(p: dict) -> dict:
    return {"id": p["id"], "name": p["name"], "units": p["units"]}


@router.get("/api/meta")
def meta(request: Request):
    profiles = list_profiles(request.app.state.root)
    return {"version": version("mikes-app"), "local_mode": True, "profiles": [profile_out(p) for p in profiles]}


@router.post("/api/profiles")
def new_profile(body: ProfileCreate, request: Request):
    return profile_out(create_profile(request.app.state.root, body.name))


@router.patch("/api/p/{pid}")
def patch_profile(pid: str, body: ProfilePatch, request: Request):
    return profile_out(update_profile(request.app.state.root, pid, name=body.name, units=body.units))


@router.get("/api/p/{pid}/settings")
def get_profile_settings(pid: str, request: Request):
    return settings_out(get_settings(request.app.state.root, pid))


@router.put("/api/p/{pid}/settings")
def put_profile_settings(pid: str, body: SettingsPatch, request: Request):
    return settings_out(update_settings(request.app.state.root, pid, **body.model_dump()))
