"""User-owned provider sessions and the Hub's common credentials."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from html import escape
from secrets import token_urlsafe
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app import integrations, outbound, security
from app.api.schemas.common import OkOut
from app.auth import admin_user, current_user
from app.catalog import spotify_session
from app.catalog.spotify import resource
from app.catalog.yandex import yandex_client
from app.catalog.ym import YandexError
from app.db import get_session
from app.errors import EXTERNAL_ERRORS
from app.imports.sources import yandex
from app.imports.sources.base import AuthPending, SourceError
from app.mixes.sources import SourceDown, _lastfm
from app.models.accounts import User
from app.models.base import utcnow
from app.models.integrations import AuthStage, IntegrationAuthAttempt, IntegrationConnection, IntegrationProvider
from app.schema import Schema
from app.services import svc
from app.tidy import isrc_requests

router = APIRouter(prefix="/api/integrations", tags=["integrations"])
callback_router = APIRouter(include_in_schema=False)
log = logging.getLogger(__name__)


class IntegrationConnectIn(Schema):
    shared: bool = False


class TicketIn(Schema):
    ticket: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class KeyIn(Schema):
    key: SecretStr = Field(min_length=1, max_length=256)


class CheckIn(Schema):
    playlist: str = Field(default="", max_length=512)


class IntegrationConnectionOut(Schema):
    id: int
    provider: IntegrationProvider
    owner: str | None
    account: str | None
    plan: str | None
    shared: bool
    can_manage: bool
    state: str
    connected_at: datetime | None
    checked_at: datetime | None


class BuiltInIntegrationOut(Schema):
    service: str
    available: bool


class IntegrationsOut(Schema):
    connections: list[IntegrationConnectionOut]
    catalogs: list[BuiltInIntegrationOut]
    sources: list[BuiltInIntegrationOut]


def _out(row: IntegrationConnection, user: User, name: str | None = None) -> IntegrationConnectionOut:
    mine = row.owner_user_id == user.id
    manageable = mine or (row.provider == "lastfm" and user.is_admin)
    return IntegrationConnectionOut(
        id=row.id, provider=row.provider, owner=name or (user.nd_username if mine else None),
        account=row.account if mine else None, plan=row.plan, shared=row.shared,
        can_manage=manageable, state=row.state, connected_at=row.connected_at, checked_at=row.checked_at,
    )


@router.get("", response_model=IntegrationsOut)
async def list_connections(user: User = Depends(current_user),
                           s: AsyncSession = Depends(get_session, scope="function")):
    connections = await integrations.visible(s, user)
    catalogs = [BuiltInIntegrationOut(service=key, available=client is not None) for key, client in (
        ("deezer", svc.deezer), ("spotify", svc.spotify), ("yandex", svc.yandex), ("musicbrainz", svc.musicbrainz),
    )]
    sources = [BuiltInIntegrationOut(service=key, available=name in svc.providers) for key, name in (
        ("hitmoz", "hitmoz"), ("hitmos_fm", "hitmos_fm"), ("youtube", "ytdlp"), ("soundcloud", "soundcloud"),
    )]
    return IntegrationsOut(connections=[_out(entry, user, owner) for entry, owner in connections],
                          catalogs=catalogs, sources=sources)


async def _editable(s: AsyncSession, user: User, connection_id: int) -> IntegrationConnection:
    row = await s.get(IntegrationConnection, connection_id)
    if row is None or row.provider == "vk" or not row.retained:
        raise HTTPException(404, "Подключение не найдено")
    if row.owner_user_id == user.id or (row.provider == "lastfm" and user.is_admin):
        return row
    raise HTTPException(404, "Подключение не найдено")


@router.patch("/{connection_id:int}", response_model=IntegrationConnectionOut)
async def change_access(connection_id: int, body: IntegrationConnectIn, user: User = Depends(current_user),
                        s: AsyncSession = Depends(get_session, scope="function")):
    row = await _editable(s, user, connection_id)
    if row.provider not in integrations.SHAREABLE or row.owner_user_id != user.id:
        raise HTTPException(409, "Доступ к этому подключению изменить нельзя")
    if body.shared and not user.is_admin:
        raise HTTPException(403, "Сделать подключение общим для всего сервера может только администратор")
    row.shared = body.shared
    if row.provider == "spotify" and row.shared:
        await isrc_requests.request(s)
    return _out(row, user)


@router.delete("/{connection_id:int}")
async def disconnect(connection_id: int, user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")) -> OkOut:
    row = await _editable(s, user, connection_id)
    await integrations.remove(s, row)
    await outbound.delete_account_slot(connection_id)
    return OkOut()


@router.post("/lastfm", response_model=IntegrationConnectionOut)
async def connect_lastfm(body: KeyIn, user: User = Depends(admin_user),
                         s: AsyncSession = Depends(get_session, scope="function")):
    key = body.key.get_secret_value().strip()
    if not key:
        raise HTTPException(400, "Укажите ключ Last.fm")
    try:
        await _lastfm("artist.getInfo", artist="The Beatles", key=key)
    except SourceDown:
        raise HTTPException(400, "Last.fm не подтвердил ключ. Проверьте его и попробуйте снова.") from None
    row = await integrations.save(s, provider="lastfm", owner_id=None, secret=key)
    return _out(row, user)


class IntegrationGrantOut(Schema):
    """A sign-in started: the ticket it is asked about by. Yandex: `user_code` is entered at `verification_url`;
    Spotify: the browser goes to `authorization_url`."""

    ticket: str
    expires_at: datetime
    interval: int  # seconds between two asks
    user_code: str | None
    verification_url: str | None
    authorization_url: str | None


class AuthStageOut(Schema):
    stage: AuthStage
    error: str | None = None


_SPOTIFY_ERROR_MESSAGES: dict[str, str] = {
    "TravelRestriction": (
        "Spotify отклонил вход: страна прокси не совпадает со страной профиля аккаунта (TravelRestriction). "
        "На Free-аккаунте смените страну в профиле Spotify или выберите прокси той же страны."
    ),
    "BadCredentials": "Spotify не принял токен входа. Попробуйте войти ещё раз.",
    "CouldNotValidateCredentials": "Spotify не смог проверить токен входа. Попробуйте войти ещё раз.",
    "ExtraVerificationRequired": "Spotify запросил дополнительную проверку аккаунта — подтвердите её на сайте Spotify и повторите вход.",
    "PremiumAccountRequired": "Spotify потребовал подписку Premium для этого входа.",
    "TryAnotherAP": "Сервер Spotify временно недоступен — попробуйте войти ещё раз.",
}


def _spotify_error_message(reason: object) -> str | None:
    if not isinstance(reason, str) or not reason:
        return None
    return _SPOTIFY_ERROR_MESSAGES.get(reason, f"Spotify не завершил вход ({reason}).")


@router.post("/{provider}/connect")
async def start_auth(provider: Literal["spotify", "yandex"], body: IntegrationConnectIn,
                     user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")) -> IntegrationGrantOut:
    payload: dict = {}
    seconds = 300
    ticket, digest = security.new_token()
    authorization_url = None
    if provider == "yandex":
        try:
            response = await yandex.device_start(f"homemusic-services-{user.id}")
        except SourceError:
            raise HTTPException(502, "Яндекс не выдал код входа") from None
        address = response.get("verification_url") or "https://ya.ru/device"
        parsed = urlsplit(address)
        if parsed.scheme != "https" or parsed.netloc not in {"ya.ru", "oauth.yandex.ru", "yandex.ru"}:
            address = "https://ya.ru/device"
        payload = {"device_code": security.encrypt(response["device_code"]), "user_code": response["user_code"],
                   "url": address, "interval": max(3, int(response.get("interval") or 5))}
        seconds = min(600, int(response.get("expires_in") or 300))
    else:
        verifier = token_urlsafe(48)
        payload = {"verifier": security.encrypt(verifier)}
        authorization_url = spotify_session.authorize(ticket, verifier)
    now = utcnow()
    await integrations.forget_attempts(s, user, provider, now)
    attempt = IntegrationAuthAttempt(
        digest=digest, provider=provider, owner_user_id=user.id, shared=body.shared,
        expires_at=now + timedelta(seconds=seconds), next_poll_at=now + timedelta(seconds=payload.get("interval", 0)),
        payload=payload)
    s.add(attempt)
    return IntegrationGrantOut(ticket=ticket, expires_at=attempt.expires_at, interval=payload.get("interval", 3),
                               user_code=payload.get("user_code"), verification_url=payload.get("url"),
                               authorization_url=authorization_url)


async def _auth(s: AsyncSession, ticket: str, *, owner_id: int | None = None,
                provider: str | None = None) -> IntegrationAuthAttempt:
    row = await s.get(IntegrationAuthAttempt, security.hash_token(ticket))
    if (row is None or row.expires_at <= utcnow() or (owner_id is not None and row.owner_user_id != owner_id)
            or (provider is not None and row.provider != provider)):
        raise HTTPException(404, "Ссылка для подключения истекла")
    return row


async def _yandex_identity(token: str) -> tuple[str, str | None, str | None]:
    subject, account, plan = yandex.account_details(await yandex_client(token).init())
    if not subject:
        raise ValueError("Yandex account identifier missing")
    return subject, account, plan


@router.post("/auth/poll")
async def poll_auth(body: TicketIn, user: User = Depends(current_user),
                    s: AsyncSession = Depends(get_session, scope="function")) -> AuthStageOut:
    row = await _auth(s, body.ticket, owner_id=user.id)
    if row.provider == "spotify" or row.stage != "waiting" or (row.next_poll_at and row.next_poll_at > utcnow()):
        err = row.payload.get("error") if row.stage == "failed" and isinstance(row.payload, dict) else None
        return AuthStageOut(stage=row.stage, error=err if isinstance(err, str) else None)
    if not await integrations.advance(s, row, "waiting", "validating"):
        return AuthStageOut(stage="validating")
    pending = None
    try:
        token = await yandex.device_poll(security.decrypt(row.payload["device_code"]))
        subject, name, plan = await _yandex_identity(token)
    except AuthPending as error:
        pending = error
    except (*EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError):
        if current := await integrations.pending_result(s, row.digest):
            current.stage, current.payload = "failed", {}
        return AuthStageOut(stage="failed")
    if (current := await integrations.pending_result(s, row.digest)) is None:
        raise HTTPException(404, "Код входа устарел")
    if pending is not None:
        interval = current.payload["interval"] + (5 if str(pending) == "slow_down" else 0)
        current.payload = {**current.payload, "interval": interval}
        current.next_poll_at, current.stage = utcnow() + timedelta(seconds=interval), "waiting"
    else:
        await integrations.save(s, provider="yandex", owner_id=user.id, secret=token, subject=subject,
                                account=name, plan=plan, shared=current.shared)
        current.stage, current.payload = "connected", {}
    return AuthStageOut(stage=current.stage)


async def _finish_spotify(s: AsyncSession, state: str, code: str,
                          owner_id: int | None = None) -> tuple[bool, str | None]:
    """The end of a sign-in to Spotify: its `code` for the session, the account kept. Returns (ok, error_message)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", state):
        raise HTTPException(400, "Ссылка для входа недействительна")
    row = await _auth(s, state, provider="spotify", owner_id=owner_id)
    if not await integrations.advance(s, row, "waiting", "validating"):
        raise HTTPException(403, "Ссылка для входа уже использована")
    identity = None
    err_msg: str | None = None
    try:
        if code:
            identity = await spotify_session.exchange(code, security.decrypt(row.payload["verifier"]))
    except (*EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError) as error:
        reason = getattr(error, "reason", None)
        err_msg = _spotify_error_message(reason)
        log.info("Spotify sign-in failed (%s%s)", type(error).__name__, f": {reason}" if reason else "")
    if (current := await integrations.pending_result(s, row.digest)) is None:
        raise HTTPException(404, "Ссылка для подключения истекла")
    if identity:
        await integrations.save(s, provider="spotify", owner_id=current.owner_user_id, subject=identity["subject"],
                                account=identity["subject"], plan=identity["plan"], shared=current.shared,
                                secret=identity["credential"])
        if current.shared:
            await isrc_requests.request(s)
    current.stage = "connected" if identity else "failed"
    current.payload = {} if identity else ({"error": err_msg} if err_msg else {})
    return bool(identity), err_msg


@callback_router.get("/login")
async def spotify_callback(request: Request, state: str = Query(default="", max_length=43),
                           code: str = Query(default="", max_length=4096),
                           s: AsyncSession = Depends(get_session, scope="function")):
    """Where Spotify sends the browser back: `127.0.0.1` — the Hub itself only on the computer it runs on (Spotify's
    client allows no other address). Elsewhere (a phone) the address is pasted into the Hub (`finish`)."""
    if request.headers.get("host") != f"127.0.0.1:{spotify_session.PORT}":
        raise HTTPException(404, "Страница не найдена")
    ok, err_msg = await _finish_spotify(s, state, code)
    message = "Spotify подключён" if ok else "Вход в Spotify не завершился"
    detail = f"<p>{escape(err_msg)}</p>" if not ok and err_msg else ""
    return HTMLResponse(
        "<!doctype html><html lang='ru'><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
        "<title>Spotify · Хаб</title><body style='color-scheme:dark;font:1rem system-ui;margin:4rem 1.5rem'>"
        f"<h1>{message}</h1>{detail}<p>Закройте вкладку и вернитесь в Хаб.</p></body></html>",
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


class SpotifyFinishIn(Schema):
    url: str = Field(min_length=10, max_length=6000)


@router.post("/spotify/finish")
async def spotify_finish(body: SpotifyFinishIn, user: User = Depends(current_user),
                         s: AsyncSession = Depends(get_session, scope="function")) -> AuthStageOut:
    """The sign-in finished elsewhere than on the Hub's computer: the address the browser was sent to after it
    («http://127.0.0.1:4381/login?code=…&state=…», which a phone cannot open), pasted."""
    parts = urlsplit(body.url.strip())
    if parts.path.rstrip("/") != "/login":
        raise HTTPException(422, "Это не адрес страницы после входа в Spotify")
    query = parse_qs(parts.query)
    if query.get("error"):
        raise HTTPException(422, "Spotify не разрешил вход")
    state, code = (query.get("state") or [""])[0], (query.get("code") or [""])[0]
    if not code:
        raise HTTPException(422, "В адресе нет кода входа — скопируйте его целиком")
    ok, err_msg = await _finish_spotify(s, state, code, owner_id=user.id)
    return AuthStageOut(stage="connected" if ok else "failed", error=err_msg)


class ConnectionCheckOut(Schema):
    """An account checked: its state now, and what it was asked to read — a playlist's name, or how many liked
    tracks it gives — or why that could not be read."""

    connection: IntegrationConnectionOut
    playlist: str | None = None
    liked_read: int | None = None
    playlist_error: str | None = None


@router.post("/{connection_id:int}/check")
async def check_connection(connection_id: int, body: CheckIn, user: User = Depends(current_user),
                           s: AsyncSession = Depends(get_session, scope="function")) -> ConnectionCheckOut:
    row = await _editable(s, user, connection_id)
    if row.owner_user_id != user.id or row.provider not in integrations.SHAREABLE:
        raise HTTPException(409, "Проверка доступна владельцу аккаунта")
    link = body.playlist.strip()
    target = resource(link) if link and row.provider == "spotify" else None
    if link and (target is None or target[0] != "playlist"):
        raise HTTPException(422, "Вставьте ссылку на плейлист Spotify")
    playlist: str | None = None
    liked_read: int | None = None
    playlist_error: str | None = None
    token = await integrations.credential(s, row.id)
    if not token:
        row.state, row.checked_at = "reauth", utcnow()
        return ConnectionCheckOut(connection=_out(row, user))
    try:
        if row.provider == "spotify":
            checked = await spotify_session.check(token, target[1] if target else None)
            subject = name = checked["subject"]
            plan = checked["plan"]
            if target:
                playlist = checked["playlist"]
            else:
                liked_read = checked["liked_read"]
        else:
            subject, name, plan = await _yandex_identity(token)
        if row.subject and row.subject != subject:
            raise ValueError("account identity changed")
        row.account, row.plan = name, plan
        row.state = "connected"
    except YandexError as error:
        if error.kind != "auth":
            raise
        row.state = "reauth"
    except spotify_session.SessionError as error:
        if error.expired:
            row.state = "reauth"
        elif target:
            playlist_error = "Не удалось прочитать этот плейлист"
        else:
            row.state = "unavailable"
    except (*EXTERNAL_ERRORS, RuntimeError, ValueError, KeyError):
        row.state = "unavailable"
    row.checked_at = utcnow()
    return ConnectionCheckOut(
        connection=_out(row, user),
        playlist=playlist,
        liked_read=liked_read,
        playlist_error=playlist_error,
    )
