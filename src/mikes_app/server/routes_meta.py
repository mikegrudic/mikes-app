"""App metadata and profiles."""

from importlib.metadata import version
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from mikes_app.store.profiles import create_profile, list_profiles, update_profile

router = APIRouter()


class ProfileCreate(BaseModel):
    name: str


class ProfilePatch(BaseModel):
    name: str | None = None
    units: Literal["imperial", "metric"] | None = None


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
