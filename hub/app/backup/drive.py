"""Google Drive client (`drive.file` scope) and local Fernet-encrypted OAuth vault.

The Hub signs in using OAuth 2.0 for TV and Limited-Input devices (`google.com/device`) with narrow `drive.file`
scope so it only ever sees files created by HomeMusic itself. OAuth client credentials (`client_secret.json` uploaded
in the UI) and the refresh token are encrypted with `HUB_SECRET_KEY` inside `DATA_DIR/vault/backup_drive.json`,
staying completely out of PostgreSQL dumps and cloud backups (`BK-01`, `BK-05`).
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import hashlib
import json
import logging
import os
import time
from base64 import urlsafe_b64decode
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO, Literal

import httpx
from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.errors import ExternalError
from app.net import make_client
from app.security import decrypt, encrypt

log = logging.getLogger(__name__)

DEVICE_URL = "https://oauth2.googleapis.com/device/code"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.file openid email"
FOLDER = "application/vnd.google-apps.folder"
CHUNK = 8 * 1024 * 1024  # 8 MiB (multiple of 256 KiB required by Google Drive resumable upload)

CredentialsSource = Literal["ui", "env", "none"]


class DriveError(ExternalError):
    """Google answered with an error, or could not be reached."""


class Unauthorized(DriveError):
    """Access was revoked or the refresh token expired: the admin needs to reconnect Google Drive."""


class PendingDeviceVault(BaseModel):
    code_enc: str
    user_code: str
    url: str
    interval: int
    until: str


class DriveVault(BaseModel):
    client_id_enc: str | None = None
    client_secret_enc: str | None = None
    refresh_token_enc: str | None = None
    email: str | None = None
    pending: PendingDeviceVault | None = None
    root_id: str | None = None
    db_id: str | None = None
    files_id: str | None = None


def _vault_path() -> Path:
    return get_settings().data_dir / "vault" / "backup_drive.json"


def read_vault() -> DriveVault:
    path = _vault_path()
    if not path.is_file():
        return DriveVault()
    try:
        return DriveVault.model_validate_json(path.read_bytes())
    except (OSError, ValidationError, ValueError) as e:
        log.warning("drive: failed to read local vault %s: %r", path, e)
        return DriveVault()


def save_vault(vault: DriveVault) -> DriveVault:
    path = _vault_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (vault.model_dump_json(indent=2, exclude_none=True) + "\n").encode("utf-8")
    with NamedTemporaryFile(dir=path.parent, prefix=".backup-drive-", suffix=".part", delete=False) as f:
        tmp = Path(f.name)
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    try:
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return vault


def _decrypt_opt(enc_val: str | None) -> str | None:
    if not enc_val:
        return None
    try:
        return decrypt(enc_val)
    except (RuntimeError, ValueError):
        return None


def client_credentials() -> tuple[str, str, CredentialsSource]:
    """Resolve `(client_id, client_secret, source)` preferring UI-saved vault credentials over `.env`."""
    vault = read_vault()
    cid = _decrypt_opt(vault.client_id_enc)
    secret = _decrypt_opt(vault.client_secret_enc)
    if cid and secret:
        return cid, secret, "ui"
    s = get_settings()
    if s.google_drive_client_id.strip() and s.google_drive_client_secret.strip():
        return s.google_drive_client_id.strip(), s.google_drive_client_secret.strip(), "env"
    return "", "", "none"


def credentials_source() -> CredentialsSource:
    return client_credentials()[2]


def configured() -> bool:
    return credentials_source() != "none"


def mask_client_id(cid: str) -> str:
    clean = cid.strip()
    if not clean:
        return ""
    prefix, sep, domain = clean.partition(".apps.googleusercontent.com")
    if sep and len(prefix) > 10:
        return f"{prefix[:6]}…{prefix[-4:]}{sep}{domain}"
    if len(clean) > 12:
        return f"{clean[:6]}…{clean[-4:]}"
    return f"{clean[:3]}…"


def masked_client_id() -> str | None:
    cid, _secret, src = client_credentials()
    return mask_client_id(cid) if src != "none" and cid else None


def parse_client_secret_json(raw: str) -> tuple[str, str]:
    """Extract `(client_id, client_secret)` from Google Cloud Console `client_secret.json`."""
    text = raw.strip()
    if not text:
        raise DriveError("Вставьте содержимое client_secret.json из Google Cloud Console")
    try:
        parsed = json.loads(text)
    except ValueError as e:
        raise DriveError("Файл client_secret.json не является корректным JSON") from e
    if not isinstance(parsed, dict):
        raise DriveError("В client_secret.json ожидался JSON-объект с полями OAuth-клиента")
    if parsed.get("type") == "service_account":
        raise DriveError(
            "Это ключ сервисного аккаунта. Создайте OAuth Client ID типа «Телевизоры и устройства с ограниченным вводом»"
        )
    section: object = parsed.get("installed") or parsed.get("web") or parsed
    if not isinstance(section, dict):
        raise DriveError("В client_secret.json не найден блок «installed» или «web»")
    cid = section.get("client_id")
    secret = section.get("client_secret")
    if not isinstance(cid, str) or not cid.strip() or not isinstance(secret, str) or not secret.strip():
        raise DriveError("В JSON отсутствуют обязательные поля client_id и client_secret")
    return cid.strip(), secret.strip()


def save_client_credentials(raw_json: str) -> str:
    """Validate and encrypt `client_secret.json` into the local vault; returns masked `client_id`."""
    cid, secret = parse_client_secret_json(raw_json)
    vault = read_vault()
    vault.client_id_enc = encrypt(cid)
    vault.client_secret_enc = encrypt(secret)
    save_vault(vault)
    return mask_client_id(cid)


def clear_client_credentials() -> None:
    vault = read_vault()
    vault.client_id_enc = None
    vault.client_secret_enc = None
    save_vault(vault)


def vault_refresh_token() -> str | None:
    return _decrypt_opt(read_vault().refresh_token_enc)


def _client(timeout: float = 60) -> httpx.AsyncClient:
    return make_client(timeout=timeout, http2=False)


def _email(id_token: str | None) -> str | None:
    try:
        body = (id_token or "").split(".")[1]
        data = json.loads(urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        email = data.get("email") if isinstance(data, dict) else None
        return email if isinstance(email, str) else None
    except (IndexError, ValueError):
        return None


@dataclass
class DeviceCode:
    device_code: str
    user_code: str
    url: str
    interval: int
    expires_in: int


@dataclass
class Grant:
    refresh_token: str
    email: str | None


@dataclass
class DriveAbout:
    email: str | None
    used: int
    limit: int | None


async def device_start() -> DeviceCode:
    cid, _secret, src = client_credentials()
    if src == "none":
        raise DriveError("Сначала загрузите client_secret.json от Google Cloud Console")
    async with _client(30) as c:
        r = await c.post(DEVICE_URL, data={"client_id": cid, "scope": SCOPE})
    if r.status_code != 200:
        raise DriveError(f"Google не выдал код входа: {r.text[:200]}")
    d = r.json()
    return DeviceCode(
        str(d["device_code"]),
        str(d["user_code"]),
        str(d.get("verification_url") or "https://www.google.com/device"),
        int(d.get("interval") or 5),
        int(d.get("expires_in") or 1800),
    )


async def device_poll(device_code: str) -> Grant | None:
    """Return `Grant` once the admin allows access, `None` while pending, or raise `DriveError`."""
    cid, secret, src = client_credentials()
    if src == "none":
        raise DriveError("OAuth-клиент Google Drive не настроен")
    async with _client(30) as c:
        r = await c.post(
            TOKEN_URL,
            data={
                "client_id": cid,
                "client_secret": secret,
                "device_code": device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
        )
    d = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code == 200 and d.get("refresh_token"):
        return Grant(str(d["refresh_token"]), _email(d.get("id_token")))
    error = d.get("error")
    if error in ("authorization_pending", "slow_down"):
        return None
    if error == "access_denied":
        raise DriveError("Доступ не разрешён")
    if error == "expired_token":
        raise DriveError("Код устарел — начните заново")
    raise DriveError(f"Google не принял вход: {error or r.status_code}")


async def revoke(refresh_token: str) -> None:
    try:
        async with _client(15) as c:
            await c.post(REVOKE_URL, data={"token": refresh_token})
    except httpx.HTTPError as e:
        log.debug("drive: token revoke failed: %r", e)


@dataclass
class DriveFile:
    id: str
    name: str
    size: int
    created: str


class Drive:
    """Google Drive client scoped strictly to files created by HomeMusic (`drive.file`)."""

    def __init__(self, refresh_token: str) -> None:
        self.refresh_token = refresh_token
        self._access: str | None = None
        self._until = 0.0
        self._http = _client(300)

    async def __aenter__(self) -> Drive:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self._http.aclose()

    async def _token(self) -> str:
        if self._access and time.monotonic() < self._until:
            return self._access
        cid, secret, src = client_credentials()
        if src == "none":
            raise DriveError("OAuth-клиент Google Drive не настроен")
        r = await self._http.post(
            TOKEN_URL,
            data={
                "client_id": cid,
                "client_secret": secret,
                "refresh_token": self.refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if r.status_code in (400, 401):
            raise Unauthorized("Доступ к Google Drive отозван — подключите его заново")
        if r.status_code != 200:
            raise DriveError(f"Google не выдал доступ: HTTP {r.status_code}")
        d = r.json()
        self._access = str(d["access_token"])
        self._until = time.monotonic() + int(d.get("expires_in") or 3600) - 60
        return self._access

    async def _call(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str | int] | None = None,
        json_body: dict[str, object] | None = None,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        for attempt in range(4):
            req_headers = {"Authorization": f"Bearer {await self._token()}", **(headers or {})}
            try:
                r = await self._http.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    content=content,
                    headers=req_headers,
                )
            except httpx.HTTPError as e:
                if attempt == 3:
                    raise DriveError(f"Нет связи с Google Drive: {e!r}") from e
                await _sleep(2**attempt)
                continue
            if r.status_code == 401:
                self._access = None
                if attempt:
                    raise Unauthorized("Доступ к Google Drive отозван — подключите его заново")
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                await _sleep(2**attempt)
                continue
            if r.status_code >= 400 and r.status_code != 308:
                raise DriveError(f"Google Drive: HTTP {r.status_code} {r.text[:200]}")
            return r
        raise DriveError("Google Drive не отвечает")

    async def about(self) -> DriveAbout:
        d = (
            await self._call(
                "GET",
                f"{API}/about",
                params={"fields": "user(emailAddress),storageQuota(usage,limit)"},
            )
        ).json()
        q = d.get("storageQuota") or {}
        user = d.get("user") or {}
        email = user.get("emailAddress")
        return DriveAbout(
            email=str(email) if email else None,
            used=int(q.get("usage") or 0),
            limit=int(q["limit"]) if q.get("limit") else None,
        )

    async def find_folder(self, name: str, parent: str | None = None) -> str | None:
        q = f"name = '{_quote(name)}' and mimeType = '{FOLDER}' and trashed = false"
        q += f" and '{parent}' in parents" if parent else " and 'root' in parents"
        found = (
            await self._call("GET", f"{API}/files", params={"q": q, "fields": "files(id)", "spaces": "drive"})
        ).json()
        files = found.get("files") or []
        return str(files[0]["id"]) if files else None

    async def folder(self, name: str, parent: str | None = None) -> str:
        existing = await self.find_folder(name, parent)
        if existing is not None:
            return existing
        meta: dict[str, object] = {"name": name, "mimeType": FOLDER}
        if parent:
            meta["parents"] = [parent]
        created = (await self._call("POST", f"{API}/files", json_body=meta, params={"fields": "id"})).json()
        return str(created["id"])

    async def list(self, folder: str) -> builtins.list[DriveFile]:
        out: list[DriveFile] = []
        page_token: str | None = None
        while True:
            params: dict[str, str | int] = {
                "q": f"'{folder}' in parents and trashed = false",
                "pageSize": 1000,
                "fields": "nextPageToken,files(id,name,size,createdTime)",
                "spaces": "drive",
            }
            if page_token:
                params["pageToken"] = page_token
            d = (await self._call("GET", f"{API}/files", params=params)).json()
            for f in d.get("files") or []:
                out.append(
                    DriveFile(
                        str(f["id"]),
                        str(f["name"]),
                        int(f.get("size") or 0),
                        str(f.get("createdTime") or ""),
                    )
                )
            nxt = d.get("nextPageToken")
            if not nxt:
                return out
            page_token = str(nxt)

    async def upload(self, path: Path, name: str, folder: str) -> DriveFile:
        """Upload `path` into `folder` via 8 MiB resumable chunks with retry support."""
        size = (await asyncio.to_thread(path.stat)).st_size
        r = await self._call(
            "POST",
            UPLOAD,
            params={"uploadType": "resumable", "fields": "id,name,size,createdTime"},
            json_body={"name": name, "parents": [folder]},
            headers={"X-Upload-Content-Length": str(size)},
        )
        session = r.headers["Location"]
        f = await asyncio.to_thread(_open_rb, path)
        with f:
            offset = 0
            while True:
                chunk = await asyncio.to_thread(f.read, CHUNK)
                end = offset + len(chunk) - 1
                rng = f"bytes {offset}-{end}/{size}" if chunk else f"bytes */{size}"
                r = await self._call("PUT", session, content=chunk, headers={"Content-Range": rng})
                if r.status_code in (200, 201):
                    d = r.json()
                    return DriveFile(
                        str(d["id"]),
                        str(d["name"]),
                        int(d.get("size") or size),
                        str(d.get("createdTime") or ""),
                    )
                offset = end + 1
                if not chunk:
                    raise DriveError("Google Drive не принял файл целиком")

    async def download(self, file_id: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        try:
            async for _ in self._stream(file_id, part):
                pass
            part.replace(dest)
        finally:
            part.unlink(missing_ok=True)

    async def digest(self, file_id: str) -> tuple[str, int]:
        """Stream a file from Google Drive and compute `(sha256_hex, size_bytes)` without temp disk storage."""
        headers = {"Authorization": f"Bearer {await self._token()}"}
        hasher = hashlib.sha256()
        total = 0
        async with self._http.stream("GET", f"{API}/files/{file_id}", params={"alt": "media"}, headers=headers) as r:
            if r.status_code >= 400:
                raise DriveError(f"Google Drive не отдал файл для проверки: HTTP {r.status_code}")
            async for chunk in r.aiter_bytes(CHUNK):
                hasher.update(chunk)
                total += len(chunk)
        return hasher.hexdigest(), total

    async def _stream(self, file_id: str, dest: Path) -> AsyncIterator[int]:
        headers = {"Authorization": f"Bearer {await self._token()}"}
        async with self._http.stream("GET", f"{API}/files/{file_id}", params={"alt": "media"}, headers=headers) as r:
            if r.status_code >= 400:
                raise DriveError(f"Google Drive не отдал файл: HTTP {r.status_code}")
            f = await asyncio.to_thread(_open_wb, dest)
            try:
                async for chunk in r.aiter_bytes(CHUNK):
                    await asyncio.to_thread(f.write, chunk)
                    yield len(chunk)
            finally:
                f.close()

    async def delete(self, file_id: str) -> None:
        try:
            await self._call("DELETE", f"{API}/files/{file_id}")
        except DriveError as e:
            if "HTTP 404" not in str(e):
                raise


def _open_rb(path: Path) -> BinaryIO:
    return path.open("rb")


def _open_wb(path: Path) -> BinaryIO:
    return path.open("wb")


def _quote(name: str) -> str:
    return name.replace("\\", "\\\\").replace("'", "\\'")


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)
