from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app import accounts, auth, avatars, guard, links, mailer, passkeys
from app.api.schemas.auth import (
    AuthOptionsOut,
    EmailCodeIn,
    EmailCodeOut,
    EmailRegisterIn,
    IosExchangeIn,
    IosHandoffOut,
    LoginIn,
    MeOut,
    PasskeyCreationOptionsOut,
    PasskeyListOut,
    PasskeyLoginVerifyIn,
    PasskeyOut,
    PasskeyRegisterVerifyIn,
    PasskeyRenameIn,
    PasskeyRequestOptionsOut,
    RegisterIn,
)
from app.api.schemas.common import OkOut
from app.config import get_settings
from app.db import get_session
from app.models.accounts import User, UserPasskey
from app.permissions import effective_permissions, effective_role
from app.schema import Schema

router = APIRouter(prefix="/api/auth", tags=["auth"])


async def me_out(user: User, s: AsyncSession | None = None) -> MeOut:
    settings = get_settings()
    role = effective_role(user)
    tg_key = (await avatars.load_tg_photo_key(s, user.id)) if (s is not None and not user.avatar_key) else None
    return MeOut(
        id=user.id,
        username=user.nd_username,
        is_admin=role == "admin",
        role=role,
        permissions=effective_permissions(user),
        avatar_url=avatars.avatar_url(user, tg_key),
        banner_url=avatars.banner_url(user),
        public_music_url=settings.public_music_url,
        public_hub_url=links.public_origin() or "",
        email=user.email,
        artist_map=True,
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
    return await me_out(user, s)


@router.post("/register", response_model=MeOut)
async def register(body: RegisterIn, request: Request, response: Response,
                   s: AsyncSession = Depends(get_session, scope="function")):
    user, token = await accounts.register(s, body.code, body.username, body.password)
    auth.set_session_cookie(request, response, token)
    return await me_out(user, s)


@router.post("/email/code", response_model=EmailCodeOut)
async def email_code(body: EmailCodeIn):
    return EmailCodeOut(resend_in=await accounts.send_email_code(body.email))


@router.post("/email/register", response_model=MeOut)
async def email_register(body: EmailRegisterIn, request: Request, response: Response,
                         s: AsyncSession = Depends(get_session, scope="function")):
    user, token = await accounts.register_by_email(s, body.email, body.code, body.username, body.password)
    auth.set_session_cookie(request, response, token)
    return await me_out(user, s)


@router.post("/logout")
async def logout(request: Request, response: Response, s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    await auth.logout(s, request, response)
    return OkOut()


@router.get("/me", response_model=MeOut)
async def me(
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
):
    return await me_out(user, s)


class Appearance(Schema):
    accent: Literal["green", "blue", "orange", "lavender", "pink", "mono"] = "green"


@router.get("/appearance")
async def appearance(user: User = Depends(auth.current_user),
                     s: AsyncSession = Depends(get_session, scope="function")) -> Appearance:
    val = await accounts.get_appearance(s, user.id)
    return Appearance.model_validate(val) if val else Appearance()


@router.put("/appearance")
async def set_appearance(body: Appearance, user: User = Depends(auth.current_user),
                         s: AsyncSession = Depends(get_session, scope="function")) -> Appearance:
    await accounts.set_appearance(s, user.id, body.model_dump())
    await s.commit()
    return body


def _passkey_out(pk: UserPasskey) -> PasskeyOut:
    return PasskeyOut(
        id=pk.id,
        name=pk.name,
        device_type=pk.device_type,
        backed_up=pk.backed_up,
        created_at=pk.created_at,
        last_used_at=pk.last_used_at,
    )


@router.get("/passkeys", response_model=PasskeyListOut)
async def list_passkeys(
    request: Request,
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> PasskeyListOut:
    rp_id, _ = passkeys.resolve_rp(request)
    rows = await passkeys.list_user_passkeys(s, user.id)
    return PasskeyListOut(
        rp_id=rp_id,
        user_id_b64=passkeys.user_handle_b64(user.id),
        credentials=[_passkey_out(r) for r in rows],
    )


@router.post("/passkeys/register/options", response_model=PasskeyCreationOptionsOut)
async def passkey_register_options(
    request: Request,
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> PasskeyCreationOptionsOut:
    raw = await passkeys.begin_registration(s, user, request)
    return PasskeyCreationOptionsOut.model_validate(raw)


@router.post("/passkeys/register/verify", response_model=PasskeyOut)
async def passkey_register_verify(
    body: PasskeyRegisterVerifyIn,
    request: Request,
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> PasskeyOut:
    payload = body.model_dump(exclude={"name"}, exclude_none=True)
    pk = await passkeys.complete_registration(s, user, request, payload, custom_name=body.name)
    return _passkey_out(pk)


@router.post("/passkeys/login/options", response_model=PasskeyRequestOptionsOut)
async def passkey_login_options(
    request: Request,
    s: AsyncSession = Depends(get_session, scope="function"),
) -> PasskeyRequestOptionsOut:
    raw = await passkeys.begin_login(s, request)
    return PasskeyRequestOptionsOut.model_validate(raw)


@router.post("/passkeys/login/verify", response_model=MeOut)
async def passkey_login_verify(
    body: PasskeyLoginVerifyIn,
    request: Request,
    response: Response,
    s: AsyncSession = Depends(get_session, scope="function"),
) -> MeOut:
    payload = body.model_dump(exclude_none=True)
    user, token = await passkeys.complete_login(s, payload)
    auth.set_session_cookie(request, response, token)
    return await me_out(user, s)


@router.patch("/passkeys/{cred_id}", response_model=PasskeyOut)
async def rename_passkey(
    cred_id: str,
    body: PasskeyRenameIn,
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> PasskeyOut:
    pk = await passkeys.rename_passkey(s, user.id, cred_id, body.name)
    return _passkey_out(pk)


@router.delete("/passkeys/{cred_id}", response_model=OkOut)
async def delete_passkey(
    cred_id: str,
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    await passkeys.delete_passkey(s, user.id, cred_id)
    return OkOut()


@router.post("/ios-handoff", response_model=IosHandoffOut)
async def ios_handoff(
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> IosHandoffOut:
    code, redirect_url = await passkeys.create_ios_handoff(s, user)
    return IosHandoffOut(code=code, redirect_url=redirect_url)


@router.post("/ios-exchange", response_model=MeOut)
async def ios_exchange(
    body: IosExchangeIn,
    request: Request,
    response: Response,
    s: AsyncSession = Depends(get_session, scope="function"),
) -> MeOut:
    user, token = await passkeys.exchange_ios_handoff(s, body.code)
    auth.set_session_cookie(request, response, token)
    return await me_out(user, s)
