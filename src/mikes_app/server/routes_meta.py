"""App metadata and profiles."""

from importlib.metadata import version
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from mikes_app.store.profiles import (
    SETTING_CHOICES,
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
    speed: str | None = None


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
    "speed": (
        "Running speed source",
        "Where the running model takes speed from: the watch's own speed, which lags grade by a few seconds, "
        + "or the change in distance over ±2 s; a fit keeps the source it was made with.",
    ),
}
# How each choice is named in the dialog, and in a fit's description.
CHOICE_TEXT = {"speed": {"watch": "Watch", "distance": "Distance"}}
SPEED_STR = {"watch": "the watch's speed", "distance": "speed from distance"}


def field_out(k: str, default, value) -> dict:
    """One setting as the Settings dialog draws it: a number of metres, or a choice among options."""
    out = {"key": k, "label": SETTING_TEXT[k][0], "help": SETTING_TEXT[k][1], "default": default}
    if k in SETTING_CHOICES:
        names = CHOICE_TEXT[k]
        return {**out, "kind": "choice", "options": [{"value": c, "label": names[c]} for c in SETTING_CHOICES[k]],
                "default_str": names[default], "str": names[value]}  # fmt: skip
    return {**out, "kind": "number", "unit": "m", "min": SETTING_LIMITS[k][0], "max": SETTING_LIMITS[k][1],
            "default_str": f"{default:g}", "str": f"{value:g} m"}  # fmt: skip


def settings_out(values: dict) -> dict:
    return {"settings": values, "fields": [field_out(k, d, values[k]) for k, d in SETTINGS.items()]}


def profile_out(p: dict) -> dict:
    return {"id": p["id"], "name": p["name"], "units": p["units"]}


@router.get("/api/meta")
def meta(request: Request):
    profiles = list_profiles(request.app.state.root)
    return {
        "version": version("mikes-app"),
        "local_mode": request.app.state.local_mode,
        "data": str(request.app.state.root),  # lets a second window tell whether this server has its data
        "instance": request.app.state.instance,
        "profiles": [profile_out(p) for p in profiles],
    }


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
