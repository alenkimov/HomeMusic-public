import asyncio
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from PIL import Image
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import (
    account_recovery,
    account_security,
    accounts,
    api_tokens,
    appearance,
    auth,
    avatars,
    events,
    guard,
    links,
    mailer,
    passkeys,
)
from app.api.schemas.auth import (
    ApiTokenCreatedOut,
    ApiTokenCreateIn,
    ApiTokenOut,
    AppearanceOut,
    AppearanceUpdateIn,
    AuthOptionsOut,
    EmailBindCodeIn,
    EmailBindVerifyIn,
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
    PasswordChangeIn,
    PasswordConfirmIn,
    PasswordForgotIn,
    PasswordForgotOut,
    PasswordResetIn,
    RegisterIn,
    RevokeSessionsOut,
    SecurityStatusOut,
    TelegramLoginPollIn,
    TelegramLoginPollOut,
    TelegramLoginStartOut,
)
from app.api.schemas.common import OkOut
from app.config import get_settings
from app.db import get_session
from app.models.accounts import ApiToken, User, UserPasskey
from app.permissions import effective_permissions, effective_role
from app.schema import Schema

router = APIRouter(prefix="/api/auth", tags=["auth"])


class SessionItemOut(Schema):
    session_key: str
    platform: str | None = None
    device_name: str | None = None
    client_label: str | None = None
    location_label: str | None = None
    created_at: datetime
    last_seen_at: datetime
    is_online: bool
    is_current: bool


class SessionsListOut(Schema):
    idle_days: int
    current: SessionItemOut | None = None
    others: list[SessionItemOut]


class SessionIdleTtlIn(Schema):
    idle_days: Literal[7, 30, 90, 180, 365]


class QrLoginStartOut(Schema):
    poll_token: str
    qr_code: str
    qr_url: str
    expires_in: int


class QrLoginPollIn(Schema):
    poll_token: str = Field(min_length=16, max_length=128)


class QrLoginPollOut(Schema):
    status: Literal["pending", "approved", "rejected", "expired"]
    username: str | None = None


class QrLoginInspectOut(Schema):
    valid: bool
    device_name: str | None = None
    client_label: str | None = None
    location_label: str | None = None
    expires_at: datetime | None = None


class QrLoginApproveIn(Schema):
    code: str = Field(max_length=1024)
    approve: bool = True


class QrLoginApproveOut(Schema):
    status: Literal["approved", "rejected"]


def _sessions_out(snap: account_security.SessionsSnapshot) -> SessionsListOut:
    def _item(item: account_security.SessionItem) -> SessionItemOut:
        return SessionItemOut(
            session_key=item.session_key,
            platform=item.platform,
            device_name=item.device_name,
            client_label=item.client_label,
            location_label=item.location_label,
            created_at=item.created_at,
            last_seen_at=item.last_seen_at,
            is_online=item.is_online,
            is_current=item.is_current,
        )

    return SessionsListOut(
        idle_days=snap.idle_days,
        current=_item(snap.current) if snap.current is not None else None,
        others=[_item(item) for item in snap.others],
    )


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
    tg_info = await account_security.get_telegram_bot_info()
    return AuthOptionsOut(
        invites=True,
        email_signup=mailer.configured(),
        music_url=settings.public_music_url,
        telegram_login=tg_info is not None,
        telegram_bot_username=tg_info[1] if tg_info is not None else None,
    )


def _security_out(status: account_security.SecurityStatus) -> SecurityStatusOut:
    return SecurityStatusOut(
        email=status.email,
        email_configured=status.email_configured,
        telegram_configured=status.telegram_configured,
        telegram_linked=status.telegram_linked,
        telegram_name=status.telegram_name,
        telegram_bot_username=status.telegram_bot_username,
        passkeys_count=status.passkeys_count,
        sessions_count=status.sessions_count,
    )


@router.get("/security", response_model=SecurityStatusOut)
async def get_security(
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> SecurityStatusOut:
    return _security_out(await account_security.security_status(s, user))


@router.post("/email/bind/code", response_model=EmailCodeOut)
async def email_bind_code(
    body: EmailBindCodeIn,
    request: Request,
    user: User = Depends(auth.current_user),
) -> EmailCodeOut:
    address = request.client.host if request.client else None
    resend_in = await account_security.send_bind_email_code(user, body.email, body.current_password, address)
    return EmailCodeOut(resend_in=resend_in)


@router.post("/email/bind/verify", response_model=SecurityStatusOut)
async def email_bind_verify(
    body: EmailBindVerifyIn,
    request: Request,
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> SecurityStatusOut:
    address = request.client.host if request.client else None
    return _security_out(await account_security.verify_bind_email_code(s, user, body.email, body.code, address))


@router.post("/email/unbind", response_model=SecurityStatusOut)
async def email_unbind(
    body: PasswordConfirmIn,
    request: Request,
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> SecurityStatusOut:
    address = request.client.host if request.client else None
    return _security_out(await account_security.unbind_email(s, user, body.current_password, address))


@router.post("/password/change", response_model=SecurityStatusOut)
async def password_change(
    body: PasswordChangeIn,
    request: Request,
    user: User = Depends(auth.current_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> SecurityStatusOut:
    address = request.client.host if request.client else None
    status = await account_security.change_password(
        s,
        user,
        body.current_password,
        body.new_password,
        revoke_others=body.revoke_others,
        current_token=request.cookies.get(auth.COOKIE),
        address=address,
    )
    return _security_out(status)


@router.post("/password/forgot", response_model=PasswordForgotOut)
async def password_forgot(body: PasswordForgotIn, request: Request) -> PasswordForgotOut:
    address = request.client.host if request.client else None
    res = await account_recovery.forgot_password(body.identifier, body.channel, address)
    return PasswordForgotOut(
        sent_to=res.sent_to,
        masked_target=res.masked_target,
        available_channels=res.available_channels,
        resend_in=res.resend_in,
    )


@router.post("/password/reset", response_model=MeOut)
async def password_reset(
    body: PasswordResetIn,
    request: Request,
    response: Response,
    s: AsyncSession = Depends(get_session, scope="function"),
) -> MeOut:
    address = request.client.host if request.client else None
    user, token = await account_recovery.reset_password(
        s,
        body.identifier,
        body.channel,
        body.code,
        body.new_password,
        address,
    )
    auth.set_session_cookie(request, response, token)
    return await me_out(user, s)


@router.post("/telegram/start", response_model=TelegramLoginStartOut)
async def telegram_login_start(
    request: Request,
    s: AsyncSession = Depends(get_session, scope="function"),
) -> TelegramLoginStartOut:
    address = request.client.host if request.client else None
    res = await account_security.start_telegram_login(s, request.headers.get("user-agent", ""), address)
    return TelegramLoginStartOut(
        poll_token=res.poll_token,
        start_url=res.start_url,
        bot_username=res.bot_username,
        expires_in=res.expires_in,
    )


@router.post("/telegram/poll", response_model=TelegramLoginPollOut)
async def telegram_login_poll(
    body: TelegramLoginPollIn,
    request: Request,
    response: Response,
    s: AsyncSession = Depends(get_session, scope="function"),
) -> TelegramLoginPollOut:
    status, user, token = await account_security.poll_telegram_login(s, body.poll_token, request=request)
    if status == "approved" and user is not None and token is not None:
        auth.set_session_cookie(request, response, token)
        return TelegramLoginPollOut(status="approved", user=await me_out(user, s))
    return TelegramLoginPollOut(status=status)


@router.get("/sessions", response_model=SessionsListOut)
async def list_sessions(
    request: Request,
    user: User = Depends(auth.session_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> SessionsListOut:
    return _sessions_out(await account_security.list_user_sessions(s, user, request.cookies.get(auth.COOKIE)))


@router.put("/sessions/ttl", response_model=SessionsListOut)
async def set_sessions_idle_ttl(
    body: SessionIdleTtlIn,
    request: Request,
    user: User = Depends(auth.session_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> SessionsListOut:
    snap = await account_security.update_session_idle_ttl(s, user, body.idle_days, request.cookies.get(auth.COOKIE))
    return _sessions_out(snap)


@router.delete("/sessions/{session_key}", response_model=SessionsListOut)
async def revoke_session(
    session_key: str,
    request: Request,
    user: User = Depends(auth.session_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> SessionsListOut:
    snap = await account_security.revoke_user_session(s, user, session_key, request.cookies.get(auth.COOKIE))
    return _sessions_out(snap)


@router.post("/qr/start", response_model=QrLoginStartOut)
async def qr_login_start(
    request: Request,
    s: AsyncSession = Depends(get_session, scope="function"),
) -> QrLoginStartOut:
    address = request.client.host if request.client else None
    res = await account_security.start_qr_login(s, request, address)
    return QrLoginStartOut(
        poll_token=res.poll_token,
        qr_code=res.qr_code,
        qr_url=res.qr_url,
        expires_in=res.expires_in,
    )


@router.post("/qr/poll", response_model=QrLoginPollOut)
async def qr_login_poll(
    body: QrLoginPollIn,
    request: Request,
    response: Response,
    s: AsyncSession = Depends(get_session, scope="function"),
) -> QrLoginPollOut:
    address = request.client.host if request.client else None
    status, user, session_token = await account_security.poll_qr_login(
        s,
        body.poll_token,
        request=request,
        address=address,
    )
    if status == "approved" and user is not None and session_token is not None:
        auth.set_session_cookie(request, response, session_token)
        return QrLoginPollOut(status="approved", username=user.nd_username)
    return QrLoginPollOut(status=status)


@router.get("/qr/inspect", response_model=QrLoginInspectOut)
async def qr_login_inspect(
    request: Request,
    code: str = Query(min_length=1, max_length=1024),
    user: User = Depends(auth.session_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> QrLoginInspectOut:
    address = request.client.host if request.client else None
    info = await account_security.inspect_qr_login(s, code, user_id=user.id, address=address)
    return QrLoginInspectOut(
        valid=info.valid,
        device_name=info.device_name,
        client_label=info.client_label,
        location_label=info.location_label,
        expires_at=info.expires_at,
    )


@router.post("/qr/approve", response_model=QrLoginApproveOut)
async def qr_login_approve(
    body: QrLoginApproveIn,
    request: Request,
    user: User = Depends(auth.session_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> QrLoginApproveOut:
    address = request.client.host if request.client else None
    status = await account_security.approve_qr_login(s, user, body.code, body.approve, address=address)
    return QrLoginApproveOut(status=status)


@router.post("/sessions/revoke-others", response_model=RevokeSessionsOut)
async def revoke_other_sessions(
    request: Request,
    user: User = Depends(auth.session_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> RevokeSessionsOut:
    revoked, count = await account_security.revoke_other_sessions(s, user.id, request.cookies.get(auth.COOKIE))
    return RevokeSessionsOut(revoked=revoked, sessions_count=count)


def _api_token_out(row: ApiToken) -> ApiTokenOut:
    return ApiTokenOut(
        id=row.id,
        name=row.name,
        token_prefix=row.token_prefix,
        scopes=list(row.scopes or ()),
        created_at=row.created_at,
        last_used_at=row.last_used_at,
        expires_at=row.expires_at,
    )


@router.get("/tokens", response_model=list[ApiTokenOut])
async def list_api_tokens(
    user: User = Depends(auth.session_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> list[ApiTokenOut]:
    rows = await api_tokens.list_tokens(s, user.id)
    return [_api_token_out(r) for r in rows]


@router.post("/tokens", response_model=ApiTokenCreatedOut, status_code=201)
async def create_api_token(
    body: ApiTokenCreateIn,
    user: User = Depends(auth.session_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> ApiTokenCreatedOut:
    row, plaintext = await api_tokens.create_token(
        s,
        user,
        name=body.name,
        expires_in_days=body.expires_in_days,
        scopes=body.scopes,
    )
    return ApiTokenCreatedOut(**_api_token_out(row).model_dump(), token=plaintext)


@router.delete("/tokens/{token_id}", response_model=OkOut)
async def revoke_api_token(
    token_id: int,
    user: User = Depends(auth.session_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> OkOut:
    token_hash = await api_tokens.revoke_token(s, user.id, token_id)
    auth.invalidate_auth_cache(user_id=user.id, token_hash=token_hash)
    return OkOut()


@router.post("/login", response_model=MeOut)
async def login(body: LoginIn, request: Request, response: Response, s: AsyncSession = Depends(get_session, scope="function")):
    address = request.client.host if request.client else None
    guard.check(address, body.username)  # a guesser of passwords waits (app/guard.py)
    try:
        user, token = await auth.login(s, await accounts.username_for_login(s, body.username), body.password, request=request)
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
            list_rail_style=body.list_rail_style,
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
    raw = await file.read(appearance.ICON_UPLOAD_MAX_BYTES + 1)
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
    user, token = await passkeys.complete_login(s, payload, request=request)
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
    user, token = await passkeys.exchange_ios_handoff(s, body.code, request=request)
    auth.set_session_cookie(request, response, token)
    return await me_out(user, s)
