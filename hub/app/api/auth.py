import asyncio

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app import accounts, appearance, auth, avatars, events, guard, links, mailer, passkeys
from app.api.schemas.auth import (
    AppearanceOut,
    AppearanceUpdateIn,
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


@router.get("/appearance", response_model=AppearanceOut)
async def get_appearance(
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> AppearanceOut:
    return AppearanceOut.model_validate(await appearance.load_appearance(s, user.id))


@router.put("/appearance", response_model=AppearanceOut)
async def set_appearance(
    body: AppearanceUpdateIn,
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> AppearanceOut:
    try:
        updated = await appearance.update_appearance(
            s,
            user.id,
            accent=body.accent,
            custom_accents=body.custom_accents,
            icon=body.icon,
            translate_lyrics=body.translate_lyrics,
            translate_lang=body.translate_lang,
            translate_mode=body.translate_mode,
            translate_skip=body.translate_skip,
            beat_icon=body.beat_icon,
            player_card_style=body.player_card_style,
            player_card_unified=body.player_card_unified,
            for_you_style=body.for_you_style,
            seek_preview_style=body.seek_preview_style,
            dock_lyric=body.dock_lyric,
            pill_wave=body.pill_wave,
            filter_bar_style=body.filter_bar_style,
            queue_swipe_style=body.queue_swipe_style,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    await s.commit()
    events.bus.publish(user.id, "appearance", {})
    return AppearanceOut.model_validate(updated)


@router.post("/appearance/icons", response_model=AppearanceOut)
async def upload_appearance_icon(
    file: UploadFile = File(...),
    label: str = Form(""),
    tint: bool = Form(False),
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> AppearanceOut:
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Файл иконки пустой")
    if len(raw) > appearance.ICON_UPLOAD_MAX_BYTES:
        raise HTTPException(413, "Файл иконки слишком большой (максимум 5 МБ)")
    try:
        data_url = await asyncio.to_thread(appearance.prepare_custom_icon_data_url, raw)
    except ValueError as e:
        msg = str(e) if str(e).startswith("Размер иконки") else "Не удалось прочитать изображение — нужен PNG, JPEG или WebP"
        raise HTTPException(400, msg) from e
    except (OSError, Image.DecompressionBombError) as e:
        raise HTTPException(400, "Не удалось прочитать изображение — нужен PNG, JPEG или WebP") from e
    try:
        updated = await appearance.add_custom_icon(s, user.id, label=label, tint=tint, data_url=data_url)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    await s.commit()
    events.bus.publish(user.id, "appearance", {})
    return AppearanceOut.model_validate(updated)


@router.delete("/appearance/icons/{icon_id}", response_model=AppearanceOut)
async def delete_appearance_icon(
    icon_id: str,
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> AppearanceOut:
    updated = await appearance.delete_custom_icon(s, user.id, icon_id)
    await s.commit()
    events.bus.publish(user.id, "appearance", {})
    return AppearanceOut.model_validate(updated)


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
