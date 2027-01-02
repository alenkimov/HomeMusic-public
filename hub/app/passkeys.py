"""FIDO2 / WebAuthn Passkeys (Face ID, Touch ID, Windows Hello, password managers) and iOS Safari auth handoff."""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from urllib.parse import urlparse

import webauthn
from fastapi import HTTPException, Request
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn.helpers import (
    base64url_to_bytes,
    bytes_to_base64url,
    options_to_json_dict,
    parse_client_data_json,
)
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app import auth, links
from app.models.accounts import AuthChallenge, User, UserPasskey
from app.models.base import utcnow
from app.security import hash_token, new_token

REG_CHALLENGE_TTL = timedelta(minutes=3)
AUTH_CHALLENGE_TTL = timedelta(minutes=10)  # covers Conditional UI autofill waiting on the login screen
IOS_HANDOFF_TTL = timedelta(seconds=90)

_BASE64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_VALID_TRANSPORTS = {t.value: t for t in AuthenticatorTransport}

# Well-known authenticator AAGUIDs -> natural Russian provider names
_AAGUID_NAMES: dict[str, str] = {
    "fbfc3007-154e-4ecc-8c0b-6e020557d7bd": "Связка ключей iCloud",
    "dd4ec289-e01d-41c9-bb89-70fa845d4bf2": "Связка ключей iCloud",
    "ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4": "Google Пароли",
    "adce0002-35bc-c60a-648b-0b25f1f05503": "Touch ID в Chrome",
    "08987058-cadc-4b81-b6e1-30de50dcbe96": "Windows Hello",
    "9ddd1817-af5a-4672-a2b9-3e3dd95000a9": "Windows Hello",
    "6028b017-b1d4-4c02-b4b3-afcdafc96bb2": "Windows Hello",
    "bada5566-a7aa-401f-bd96-45619a55120d": "1Password",
    "d548826e-79b4-db40-a3d8-11116f7e8349": "Bitwarden",
    "531126d6-e717-415c-9320-3d9aa6981239": "Dashlane",
    "f3809540-7f14-49c1-a8b3-8f813b225541": "Enpass",
    "bfc748bb-3429-4faa-b9f9-7cfa9f3b76d0": "Proton Pass",
}


def user_handle_bytes(user_id: int) -> bytes:
    return f"hm-user-{user_id}".encode("ascii")


def user_handle_b64(user_id: int) -> str:
    return bytes_to_base64url(user_handle_bytes(user_id))


def _hash_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _normalize_cred_id(cred_id: str) -> str:
    cleaned = cred_id.strip().rstrip("=")
    if not cleaned or len(cleaned) > 512 or not _BASE64URL_RE.match(cleaned):
        raise HTTPException(400, "Некорректный идентификатор ключа доступа")
    return cleaned


def resolve_rp(request: Request) -> tuple[str, str]:
    """Resolve server-controlled WebAuthn `(rp_id, expected_origin)` for production HTTPS and local development."""
    raw_host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.hostname
        or "localhost"
    ).split(",")[0].strip()
    host_only = raw_host.split(":")[0].strip().lower()
    scheme = "https" if auth.is_https(request) else "http"

    if host_only in {"localhost", "127.0.0.1", "test", "testserver", ""}:
        rp_id = "localhost"
        req_origin = (request.headers.get("origin") or "").strip().rstrip("/")
        if req_origin:
            parsed_orig = urlparse(req_origin)
            if (parsed_orig.hostname or "").lower() in {"localhost", "127.0.0.1"}:
                return rp_id, req_origin
        port_part = f":{raw_host.split(':', 1)[1]}" if ":" in raw_host else ""
        return rp_id, f"{scheme}://localhost{port_part}"

    pub = links.public_origin()
    if pub:
        parsed_pub = urlparse(pub)
        if parsed_pub.hostname:
            return parsed_pub.hostname.lower(), pub.rstrip("/")

    return host_only, f"{scheme}://{raw_host}"


def _default_passkey_name(aaguid: str | None, user_agent: str, existing_names: set[str]) -> str:
    key = (aaguid or "").strip().lower()
    base = _AAGUID_NAMES.get(key)
    if not base:
        ua = user_agent.lower()
        if "iphone" in ua:
            base = "Face ID (iPhone)"
        elif "ipad" in ua:
            base = "Ключ iPad"
        elif "macintosh" in ua or "mac os" in ua:
            base = "Связка ключей Mac"
        elif "windows" in ua:
            base = "Windows Hello"
        elif "android" in ua:
            base = "Ключ Android"
        else:
            base = "Ключ доступа"
    if base not in existing_names:
        return base
    idx = 2
    while f"{base} ({idx})" in existing_names:
        idx += 1
    return f"{base} ({idx})"


async def _store_challenge(
    s: AsyncSession,
    *,
    challenge_id: str,
    kind: str,
    ttl: timedelta,
    user_id: int | None = None,
    rp_id: str | None = None,
    origin: str | None = None,
) -> None:
    now = utcnow()
    await s.execute(delete(AuthChallenge).where(AuthChallenge.expires_at < now))
    s.add(
        AuthChallenge(
            id=challenge_id,
            kind=kind,
            user_id=user_id,
            rp_id=rp_id,
            origin=origin,
            created_at=now,
            expires_at=now + ttl,
        )
    )
    await s.flush()


async def _consume_challenge(
    s: AsyncSession,
    *,
    challenge_id: str,
    kind: str,
    user_id: int | None = None,
) -> AuthChallenge:
    now = utcnow()
    conds = [
        AuthChallenge.id == challenge_id,
        AuthChallenge.kind == kind,
        AuthChallenge.expires_at >= now,
    ]
    if user_id is not None:
        conds.append(AuthChallenge.user_id == user_id)
    row = (await s.scalars(delete(AuthChallenge).where(*conds).returning(AuthChallenge))).first()
    if row is None:
        raise HTTPException(400, "Время подтверждения истекло — попробуйте ещё раз")
    return row


def _extract_client_challenge(credential: dict[str, object]) -> bytes:
    resp = credential.get("response")
    client_data_b64 = resp.get("clientDataJSON") if isinstance(resp, dict) else None
    if not isinstance(client_data_b64, str) or not client_data_b64:
        raise HTTPException(400, "Некорректный ответ ключа доступа")
    try:
        parsed = parse_client_data_json(base64url_to_bytes(client_data_b64))
    except (WebAuthnException, ValueError) as e:
        raise HTTPException(400, "Не удалось проверить данные ключа доступа") from e
    return parsed.challenge


async def list_user_passkeys(s: AsyncSession, user_id: int) -> list[UserPasskey]:
    return list(
        (
            await s.scalars(
                select(UserPasskey)
                .where(UserPasskey.user_id == user_id)
                .order_by(UserPasskey.created_at.asc())
            )
        ).all()
    )


async def begin_registration(
    s: AsyncSession,
    user: User,
    request: Request,
) -> dict[str, object]:
    rp_id, origin = resolve_rp(request)
    existing = await list_user_passkeys(s, user.id)
    exclude: list[PublicKeyCredentialDescriptor] = []
    for pk in existing:
        transports = [_VALID_TRANSPORTS[t] for t in (pk.transports or []) if t in _VALID_TRANSPORTS]
        exclude.append(
            PublicKeyCredentialDescriptor(
                id=base64url_to_bytes(pk.id),
                transports=transports or None,
            )
        )

    opts = webauthn.generate_registration_options(
        rp_id=rp_id,
        rp_name="HomeMusic",
        user_id=user_handle_bytes(user.id),
        user_name=user.nd_username,
        user_display_name=user.nd_username,
        attestation=AttestationConveyancePreference.NONE,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            require_resident_key=True,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
        exclude_credentials=exclude,
    )
    await _store_challenge(
        s,
        challenge_id=_hash_bytes(opts.challenge),
        kind="webauthn_reg",
        ttl=REG_CHALLENGE_TTL,
        user_id=user.id,
        rp_id=rp_id,
        origin=origin,
    )
    await s.commit()
    return options_to_json_dict(opts)


async def complete_registration(
    s: AsyncSession,
    user: User,
    request: Request,
    credential: dict[str, object],
    custom_name: str | None = None,
) -> UserPasskey:
    raw_challenge = _extract_client_challenge(credential)
    chal = await _consume_challenge(
        s,
        challenge_id=_hash_bytes(raw_challenge),
        kind="webauthn_reg",
        user_id=user.id,
    )
    if not chal.rp_id or not chal.origin:
        raise HTTPException(400, "Сессия привязки ключа повреждена")

    try:
        verified = webauthn.verify_registration_response(
            credential=credential,
            expected_challenge=raw_challenge,
            expected_rp_id=chal.rp_id,
            expected_origin=chal.origin,
            require_user_verification=False,
        )
    except WebAuthnException as e:
        raise HTTPException(400, "Не удалось подтвердить ключ доступа") from e

    cred_id = bytes_to_base64url(verified.credential_id)
    if await s.get(UserPasskey, cred_id) is not None:
        raise HTTPException(409, "Этот ключ доступа уже добавлен")

    existing = await list_user_passkeys(s, user.id)
    existing_names = {pk.name for pk in existing}
    chosen_name = (custom_name or "").strip()[:128] or _default_passkey_name(
        verified.aaguid,
        request.headers.get("user-agent", ""),
        existing_names,
    )

    resp_obj = credential.get("response")
    raw_transports = resp_obj.get("transports") if isinstance(resp_obj, dict) else None
    transports = (
        [t for t in raw_transports if isinstance(t, str) and t in _VALID_TRANSPORTS]
        if isinstance(raw_transports, list)
        else []
    )
    now = utcnow()
    pk = UserPasskey(
        id=cred_id,
        user_id=user.id,
        public_key=verified.credential_public_key,
        sign_count=verified.sign_count,
        name=chosen_name,
        aaguid=verified.aaguid or None,
        transports=transports,
        device_type=verified.credential_device_type.value,
        backed_up=verified.credential_backed_up,
        created_at=now,
        last_used_at=now,
    )
    s.add(pk)
    await s.commit()
    return pk


async def begin_login(s: AsyncSession, request: Request) -> dict[str, object]:
    rp_id, origin = resolve_rp(request)
    opts = webauthn.generate_authentication_options(
        rp_id=rp_id,
        allow_credentials=[],
        user_verification=UserVerificationRequirement.PREFERRED,
    )
    await _store_challenge(
        s,
        challenge_id=_hash_bytes(opts.challenge),
        kind="webauthn_auth",
        ttl=AUTH_CHALLENGE_TTL,
        rp_id=rp_id,
        origin=origin,
    )
    await s.commit()
    return options_to_json_dict(opts)


async def complete_login(
    s: AsyncSession,
    credential: dict[str, object],
    request: Request | None = None,
) -> tuple[User, str]:
    raw_challenge = _extract_client_challenge(credential)
    chal = await _consume_challenge(
        s,
        challenge_id=_hash_bytes(raw_challenge),
        kind="webauthn_auth",
    )
    if not chal.rp_id or not chal.origin:
        raise HTTPException(400, "Сессия входа повреждена")

    raw_id = credential.get("id")
    if not isinstance(raw_id, str):
        raise HTTPException(400, "Не передан идентификатор ключа доступа")
    cred_id = _normalize_cred_id(raw_id)

    pk = await s.get(UserPasskey, cred_id)
    if pk is None:
        # Commit challenge deletion before returning 404 so browsers purge orphaned credentials via Signal API
        await s.commit()
        raise HTTPException(404, "Этот ключ доступа больше не привязан к аккаунту")

    try:
        verified = webauthn.verify_authentication_response(
            credential=credential,
            expected_challenge=raw_challenge,
            expected_rp_id=chal.rp_id,
            expected_origin=chal.origin,
            credential_public_key=pk.public_key,
            credential_current_sign_count=pk.sign_count,
            require_user_verification=False,
        )
    except WebAuthnException as e:
        await s.commit()
        raise HTTPException(401, "Проверка ключа доступа не прошла") from e

    user = await s.get(User, pk.user_id)
    if user is None:
        await s.commit()
        raise HTTPException(404, "Аккаунт не найден")

    now = utcnow()
    pk.sign_count = verified.new_sign_count
    pk.device_type = verified.credential_device_type.value
    pk.backed_up = verified.credential_backed_up
    pk.last_used_at = now
    user.last_seen_at = now

    token = await auth.create_session(s, user.id, request=request)
    await s.commit()
    return user, token


async def rename_passkey(s: AsyncSession, user_id: int, cred_id: str, name: str) -> UserPasskey:
    norm_id = _normalize_cred_id(cred_id)
    pk = await s.get(UserPasskey, norm_id)
    if pk is None or pk.user_id != user_id:
        raise HTTPException(404, "Ключ доступа не найден")
    cleaned = name.strip()
    if not cleaned or len(cleaned) > 128:
        raise HTTPException(400, "Укажите название ключа (до 128 символов)")
    pk.name = cleaned
    await s.commit()
    return pk


async def delete_passkey(s: AsyncSession, user_id: int, cred_id: str) -> None:
    norm_id = _normalize_cred_id(cred_id)
    pk = await s.get(UserPasskey, norm_id)
    if pk is None or pk.user_id != user_id:
        raise HTTPException(404, "Ключ доступа не найден")
    await s.delete(pk)
    await s.commit()


async def create_ios_handoff(s: AsyncSession, user: User) -> tuple[str, str]:
    """Mint a 90-second single-use opaque code for handing off Safari / ASWebAuthenticationSession sign-in to iOS."""
    code, code_hash = new_token()
    await _store_challenge(
        s,
        challenge_id=code_hash,
        kind="ios_handoff",
        ttl=IOS_HANDOFF_TTL,
        user_id=user.id,
    )
    await s.commit()
    return code, f"homemusic://auth?code={code}"


async def exchange_ios_handoff(s: AsyncSession, code: str, request: Request | None = None) -> tuple[User, str]:
    """Atomically exchange a single-use iOS handoff code for a 365-day Hub session."""
    cleaned = code.strip()
    if not cleaned or len(cleaned) > 128:
        raise HTTPException(400, "Некорректный код входа")
    chal = await _consume_challenge(
        s,
        challenge_id=hash_token(cleaned),
        kind="ios_handoff",
    )
    if chal.user_id is None:
        await s.commit()
        raise HTTPException(401, "Код входа недействителен")
    user = await s.get(User, chal.user_id)
    if user is None:
        await s.commit()
        raise HTTPException(401, "Аккаунт не найден")
    user.last_seen_at = utcnow()
    token = await auth.create_session(s, user.id, request=request)
    await s.commit()
    return user, token
