"""Creating an import: the service's sign-in (a token, a code, a captcha), then the first fetch
(job `import_auth`)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app import integrations
from app.db import session_scope
from app.imports.import_state import PRIORITY_ASKED, publish, set_status
from app.imports.sources import spotify, vk, yandex
from app.imports.sources.base import AuthPending, SourceError
from app.jobs.queue import RetryLater, enqueue, handler, notify
from app.models.base import utcnow
from app.models.imports import Import
from app.models.integrations import IntegrationConnection
from app.models.system import Job
from app.security import decrypt, encrypt

VK_AUTH_S = 15 * 60  # how long a sign-in to VK waits for its code; the password is kept (encrypted) only so long


def _vk_asks(imp: Import, e: Exception, *, login: str, password: str) -> None:
    """VK wants a code or its captcha passed: the import waits for the user's answer (`answer_auth`)."""
    was = imp.auth_json or {}
    captcha = isinstance(e, vk.NeedCaptcha)
    imp.status = "auth"
    imp.auth_json = {
        "kind": "captcha" if captcha else "code",
        "hint": "ВК просит подтвердить, что вы не робот" if captcha else e.hint,
        "verification_url": e.url if captcha else "",
        "wrong": bool(getattr(e, "wrong", False)),
        "login": encrypt(login), "password": encrypt(password),
        "expires_at": was.get("expires_at") or (utcnow() + timedelta(seconds=VK_AUTH_S)).isoformat(),
    }


async def _create_vk(s: AsyncSession, user_id: int, *, method: str, token: str | None, login: str | None,
                     password: str | None) -> Import:
    imp = Import(user_id=user_id, source="vk", method=method, status="fetching", auth_json={}, options_json={})
    if method == "token":
        if not (token or "").strip():
            raise SourceError("Вставьте токен")
        await integrations.set_import_credential(s, imp, token.strip())
    elif method == "password":
        login, password = (login or "").strip(), password or ""
        if not login or not password:
            raise SourceError("Введите логин и пароль от ВК")
        try:
            await integrations.set_import_credential(s, imp, await vk.sign_in(login, password))
        except (vk.NeedCode, vk.NeedCaptcha) as e:
            _vk_asks(imp, e, login=login, password=password)
    else:
        raise SourceError("Неизвестный способ")
    s.add(imp)
    await s.flush()
    if imp.status == "auth":  # ends the sign-in if its code never comes
        await enqueue(s, "import_auth", {"import_id": imp.id}, delay_s=VK_AUTH_S, priority=PRIORITY_ASKED)
    else:
        await enqueue(s, "import_fetch", {"import_id": imp.id}, priority=PRIORITY_ASKED)
    return imp


async def answer_auth(s: AsyncSession, imp: Import, *, code: str | None, captcha: str | None) -> None:
    """The user's answer to what VK asked at the sign-in: the code, or what its captcha page gave. The sign-in is made
    again with it; VK may ask once more (a wrong code, a captcha after the code)."""
    auth = dict(imp.auth_json or {})
    if imp.source != "vk" or imp.status != "auth" or not auth.get("login"):
        raise SourceError("Этот вход ничего не ждёт")
    if utcnow().isoformat() > auth["expires_at"]:
        imp.status, imp.error, imp.auth_json = "failed", "Вход не завершён вовремя — начните заново", {}
        return
    login, password = decrypt(auth["login"]), decrypt(auth["password"])
    try:
        token = await vk.sign_in(login, password, code=(code or "").strip() or None,
                                 captcha=(captcha or "").strip() or None)
    except (vk.NeedCode, vk.NeedCaptcha) as e:
        _vk_asks(imp, e, login=login, password=password)
        return
    except SourceError as e:
        imp.status, imp.error, imp.auth_json = "failed", str(e), {}
        return
    await integrations.set_import_credential(s, imp, token)
    imp.auth_json, imp.status = {}, "fetching"
    await enqueue(s, "import_fetch", {"import_id": imp.id}, priority=PRIORITY_ASKED)


async def create(s: AsyncSession, user_id: int, *, source: str, method: str, token: str | None = None,
                 url: str | None = None, login: str | None = None, password: str | None = None,
                 connection_id: int | None = None) -> Import:
    if method == "saved":
        row = await s.get(IntegrationConnection, connection_id) if connection_id else None
        if (source not in {"spotify", "yandex", "vk"} or row is None or row.provider != source
                or row.owner_user_id != user_id or not row.retained or row.state == "reauth"):
            raise SourceError("Сохранённый вход не найден")
        data = {"url": spotify.link_target(url.strip())} if source == "spotify" and url and url.strip() else {}
        imp = Import(user_id=user_id, source=source, method=method, status="fetching", account=row.account,
                     connection_id=row.id, keep_token=True, auth_json=data, options_json={})
        s.add(imp)
        await s.flush()
        await enqueue(s, "import_fetch", {"import_id": imp.id}, priority=PRIORITY_ASKED)
        return imp
    if source == "vk":
        return await _create_vk(s, user_id, method=method, token=token, login=login, password=password)
    if source not in ("yandex", "spotify") or (source == "spotify" and method != "link"):
        raise SourceError("Этот сервис пока не поддерживается")
    imp = Import(user_id=user_id, source=source, method=method, status="fetching", auth_json={}, options_json={})
    if method == "device":
        s.add(imp)
        await s.flush()
        code = await yandex.device_start(f"homemusic-{user_id}-{imp.id}")
        expires = utcnow() + timedelta(seconds=int(code.get("expires_in") or 300))
        imp.status = "auth"
        imp.auth_json = {"device_code": encrypt(code["device_code"]), "user_code": code["user_code"],
                         "verification_url": code.get("verification_url") or "https://ya.ru/device",
                         "interval": int(code.get("interval") or 5), "expires_at": expires.isoformat()}
        await enqueue(s, "import_auth", {"import_id": imp.id}, delay_s=imp.auth_json["interval"],
                      priority=PRIORITY_ASKED)
        return imp
    if method == "token":
        if not (token or "").strip():
            raise SourceError("Вставьте токен")
        await integrations.set_import_credential(s, imp, token.strip())
    elif method == "profile":
        imp.account = yandex.profile_login(url or "")
    elif method == "link":  # one open playlist, read by its link: «Подтянуть новое» reads it again
        link = (url or "").strip()
        (spotify if source == "spotify" else yandex).link_target(link)
        imp.auth_json = {"url": link}
    else:
        raise SourceError("Неизвестный способ")
    s.add(imp)
    await s.flush()
    await enqueue(s, "import_fetch", {"import_id": imp.id}, priority=PRIORITY_ASKED)
    return imp


@handler("import_auth")
async def handle_auth(job: Job) -> None:
    import_id = int(job.payload_json["import_id"])
    async with session_scope() as s:
        imp = await s.get(Import, import_id)
        if imp is None or imp.status != "auth":
            return
        auth = dict(imp.auth_json or {})
        source = imp.source
    if source == "vk":  # its code is typed in the Hub: nothing to ask VK about, only the time to watch
        if utcnow().isoformat() > auth.get("expires_at", ""):
            await set_status(import_id, "failed", error="Вход не завершён вовремя — начните заново", auth_json={})
            return
        raise RetryLater(60, "vk sign-in waits for the user")
    try:
        token = await yandex.device_poll(decrypt(auth["device_code"]))
    except AuthPending as e:
        if utcnow().isoformat() > auth["expires_at"]:
            await set_status(import_id, "failed", error="Код входа устарел — получите новый", auth_json={})
            return
        raise RetryLater(auth.get("interval") or 5, str(e)) from e
    except SourceError as e:
        await set_status(import_id, "failed", error=str(e), auth_json={})
        return
    async with session_scope() as s:
        imp = await s.get(Import, import_id)
        if imp is None or imp.status != "auth":
            return
        await integrations.set_import_credential(s, imp, token)
        imp.auth_json = {}
        imp.status = "fetching"
        await enqueue(s, "import_fetch", {"import_id": imp.id}, priority=PRIORITY_ASKED)
    notify()
    publish(imp)
