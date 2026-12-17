from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app import accounts, auth, guard, links, mailer
from app.api.schemas.auth import AuthOptionsOut, EmailCodeIn, EmailCodeOut, EmailRegisterIn, LoginIn, MeOut, RegisterIn
from app.api.schemas.common import OkOut
from app.config import get_settings
from app.db import get_session
from app.mixes.sources import lastfm_configured
from app.models.accounts import User
from app.models.system import AppSetting
from app.permissions import effective_permissions, effective_role
from app.schema import Schema

router = APIRouter(prefix="/api/auth", tags=["auth"])


async def me_out(user: User) -> MeOut:
    settings = get_settings()
    role = effective_role(user)
    return MeOut(
        id=user.id,
        username=user.nd_username,
        is_admin=role == "admin",
        role=role,
        permissions=effective_permissions(user),
        avatar_url=f"/api/users/{user.id}/avatar?v={user.avatar_key}" if user.avatar_key else None,
        banner_url=f"/api/users/{user.id}/banner?v={user.banner_key}" if user.banner_key else None,
        public_music_url=settings.public_music_url,
        public_hub_url=links.public_origin() or "",
        email=user.email,
        artist_map=await lastfm_configured(),
    )


@router.get("/options", response_model=AuthOptionsOut)
async def options():
    settings = get_settings()
    return AuthOptionsOut(invites=True, email_signup=mailer.configured(), music_url=settings.public_music_url)


@router.post("/login", response_model=MeOut)
async def login(body: LoginIn, request: Request, response: Response, s: AsyncSession = Depends(get_session, scope="function")):
    address = request.client.host if request.client else None
    guard.check(address, body.username)  # a guesser of passwords waits (app/guard.py)
    try:
        user, token = await auth.login(s, await accounts.username_for_login(s, body.username), body.password)
    except HTTPException as e:
        if e.status_code == 401:
            guard.wrong(address, body.username)
        raise
    guard.right(body.username)
    auth.set_session_cookie(request, response, token)
    return await me_out(user)


@router.post("/register", response_model=MeOut)
async def register(body: RegisterIn, request: Request, response: Response,
                   s: AsyncSession = Depends(get_session, scope="function")):
    user, token = await accounts.register(s, body.code, body.username, body.password)
    auth.set_session_cookie(request, response, token)
    return await me_out(user)


@router.post("/email/code", response_model=EmailCodeOut)
async def email_code(body: EmailCodeIn):
    return EmailCodeOut(resend_in=await accounts.send_email_code(body.email))


@router.post("/email/register", response_model=MeOut)
async def email_register(body: EmailRegisterIn, request: Request, response: Response,
                         s: AsyncSession = Depends(get_session, scope="function")):
    user, token = await accounts.register_by_email(s, body.email, body.code, body.username, body.password)
    auth.set_session_cookie(request, response, token)
    return await me_out(user)


@router.post("/logout")
async def logout(request: Request, response: Response, s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    await auth.logout(s, request, response)
    return OkOut()


@router.get("/me", response_model=MeOut)
async def me(user: User = Depends(auth.current_user)):
    return await me_out(user)


class Appearance(Schema):
    accent: Literal["green", "blue", "orange", "lavender", "pink", "mono"] = "green"


@router.get("/appearance")
async def appearance(user: User = Depends(auth.current_user),
                     s: AsyncSession = Depends(get_session, scope="function")) -> Appearance:
    row = await s.get(AppSetting, f"appearance:{user.id}")
    return Appearance(**row.value_json) if row else Appearance()


@router.put("/appearance")
async def set_appearance(body: Appearance, user: User = Depends(auth.current_user),
                         s: AsyncSession = Depends(get_session, scope="function")) -> Appearance:
    await accounts.set_appearance(s, user.id, body.model_dump())
    await s.commit()
    return body
