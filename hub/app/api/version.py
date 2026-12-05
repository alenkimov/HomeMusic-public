"""The Hub's version and «Что нового» (`app.version`); for the admin, what it is built of («О сервере»)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app import version
from app.auth import admin_user, current_user
from app.config import get_settings
from app.models import User
from app.schema import Schema

router = APIRouter(tags=["version"])


class ReleaseSection(Schema):
    title: str
    items: list[str]


class HubReleaseOut(Schema):
    version: str
    date: str | None
    intro: str
    sections: list[ReleaseSection]


class HubVersionOut(Schema):
    version: str
    releases: list[HubReleaseOut]


class Component(Schema):
    name: str
    version: str | None


class AboutOut(Schema):
    version: str
    commit: str | None
    built_at: str | None
    role: str
    components: list[Component]


class Outdated(Schema):
    name: str
    installed: str
    latest: str
    why: str


class UpdatesOut(Schema):
    checked_at: str | None
    outdated: list[Outdated]


@router.get("/api/version", response_model=HubVersionOut)
async def current(_: User = Depends(current_user)):
    return HubVersionOut(version=version.version(), releases=[HubReleaseOut.model_validate(r) for r in version.releases()])


@router.get("/api/admin/about", response_model=AboutOut)
async def about(_: User = Depends(admin_user)):
    b = version.build()
    return AboutOut(version=version.version(), commit=b["commit"], built_at=b["built_at"],
                    role=get_settings().hub_role,
                    components=[Component.model_validate(c) for c in await version.components()])


@router.get("/api/admin/updates", response_model=UpdatesOut)
async def outdated(_: User = Depends(admin_user)):
    """What is behind (`app.updates`): the worker asks once a day; read here, nothing is asked."""
    from app import updates

    st = await updates.state()
    return UpdatesOut(checked_at=(st or {}).get("checked_at"), outdated=[Outdated.model_validate(i) for i in updates.outdated(st)])


@router.post("/api/admin/updates/check", response_model=UpdatesOut)
async def check_now(_: User = Depends(admin_user)):
    """«Проверить сейчас»: a few requests to PyPI and GitHub, a second or two."""
    from app import updates

    st = await updates.check()
    return UpdatesOut(checked_at=st["checked_at"], outdated=[Outdated.model_validate(i) for i in updates.outdated(st)])
