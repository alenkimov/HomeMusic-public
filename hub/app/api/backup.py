"""«Резервные копии» admin API (`BK-01..BK-08`): status, OAuth setup, dry-run verify, and safe UI restore."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import COOKIE, admin_user
from app.backup import drive, manifest, restore, service, verify
from app.db import get_session, session_scope
from app.jobs.queue import notify
from app.models.accounts import User
from app.schema import Schema
from app.security import hash_token

router = APIRouter(prefix="/api/backup", tags=["backup"])


class BackupCopyOut(Schema):
    id: str
    day: str
    created_at: datetime | None = None
    kind: manifest.SnapshotKind = "scheduled"
    size: int
    locations: list[service.StorageLocation] = Field(default_factory=list)
    sha256: str | None = None
    verified_at: datetime | None = None
    verify_ok: bool | None = None
    verify_error: str | None = None
    tables: dict[str, int] = Field(default_factory=dict)
    files_count: int = 0


class BackupPendingOut(Schema):
    user_code: str
    url: str


class BackupOut(Schema):
    configured: bool
    credentials_source: drive.CredentialsSource = "none"
    masked_client_id: str | None = None
    connected: bool
    email: str | None = None
    running: bool
    last_ok: datetime | None = None
    last_try: datetime | None = None
    error: str | None = None
    stale: bool
    last_verified_at: datetime | None = None
    verify_ok: bool | None = None
    verify_error: str | None = None
    verified_id: str | None = None
    copies: list[BackupCopyOut] = Field(default_factory=list)
    files_count: int = 0
    files_size: int = 0
    drive_used: int | None = None
    drive_limit: int | None = None
    config_writable: bool = False
    pending: BackupPendingOut | None = None


class CredentialsIn(Schema):
    client_secret_json: str


class ConnectOut(Schema):
    user_code: str
    url: str
    interval: int


class PollOut(Schema):
    state: Literal["pending", "connected", "failed"]
    error: str | None = None
    backup: BackupOut


class VerifyIn(Schema):
    snapshot_id: str | None = None
    prefer_remote: bool = True


class VerifyResultOut(Schema):
    ok: bool
    snapshot_id: str
    day: str
    source: verify.VerifySource
    verified_at: datetime
    sha256: str
    tables: dict[str, int] = Field(default_factory=dict)
    files_checked: int = 0


class VerifyOut(Schema):
    result: VerifyResultOut
    backup: BackupOut


class RestoreIn(Schema):
    snapshot_id: str
    restore_db: bool = True
    restore_files: bool = True
    restore_config: bool = False
    confirm: str


class RestoreOut(Schema):
    ok: bool = True
    snapshot_id: str
    pre_restore_id: str
    restored_db: bool
    files_restored: int = 0
    files_missing: int = 0
    tracks_queued: int = 0
    config_restored: bool = False
    config_note: str | None = None
    reauth_required: bool = False
    backup: BackupOut


def _to_out(info: service.StatusInfo) -> BackupOut:
    return BackupOut.model_validate(info.model_dump())


@router.get("", response_model=BackupOut)
async def status(_: User = Depends(admin_user), s: AsyncSession = Depends(get_session, scope="function")) -> BackupOut:
    return _to_out(await service.status(s))


@router.post("/credentials", response_model=BackupOut)
async def save_credentials(
    body: CredentialsIn,
    _: User = Depends(admin_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> BackupOut:
    """Save and encrypt Google Cloud Console `client_secret.json` in the local vault (`BK-05`)."""
    try:
        drive.save_client_credentials(body.client_secret_json)
    except drive.DriveError as e:
        raise HTTPException(400, str(e)) from e
    return _to_out(await service.status(s))


@router.delete("/credentials", response_model=BackupOut)
async def delete_credentials(
    _: User = Depends(admin_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> BackupOut:
    drive.clear_client_credentials()
    return _to_out(await service.status(s))


@router.post("/connect", response_model=ConnectOut)
async def connect(
    _: User = Depends(admin_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> ConnectOut:
    """Start Google Device OAuth (`google.com/device`) with narrow `drive.file` scope."""
    if not drive.configured():
        raise HTTPException(400, "Сначала загрузите client_secret.json от Google Cloud Console в настройках Диска")
    try:
        out = await service.connect_start(s)
    except drive.DriveError as e:
        raise HTTPException(502, str(e)) from e
    await s.commit()
    return ConnectOut(user_code=out.user_code, url=out.url, interval=out.interval)


@router.post("/connect/poll", response_model=PollOut)
async def poll(
    _admin: User = Depends(admin_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> PollOut:
    state = await service.connect_poll(s)
    await s.commit()
    notify()
    raw_kind, _sep, why = state.partition(":")
    kind: Literal["pending", "connected", "failed"] = (
        "connected" if raw_kind == "connected" else "pending" if raw_kind == "pending" else "failed"
    )
    return PollOut(state=kind, error=why or None, backup=_to_out(await service.status(s)))


@router.delete("/connect", response_model=BackupOut)
async def disconnect(
    _: User = Depends(admin_user),
    s: AsyncSession = Depends(get_session, scope="function"),
) -> BackupOut:
    await service.disconnect(s)
    await s.commit()
    return _to_out(await service.status(s))


@router.post("/run", response_model=BackupOut)
async def run_now(_: User = Depends(admin_user), s: AsyncSession = Depends(get_session, scope="function")) -> BackupOut:
    """Create a fresh DB dump + SHA-256 manifest, upload to Google Drive if connected, and run BK-03 verification."""
    await service.request(s, dump=True)
    await s.commit()
    notify()
    return _to_out(await service.status(s))


@router.post("/verify", response_model=VerifyOut)
async def verify_now(body: VerifyIn, _: User = Depends(admin_user)) -> VerifyOut:
    """1-click dry-run verification (`BK-03`): SHA-256 manifest check + scratch-DB `pg_restore`."""
    try:
        res = await service.verify_and_record(body.snapshot_id, prefer_remote=body.prefer_remote)
    except verify.BackupVerifyError as e:
        raise HTTPException(422, str(e)) from e
    async with session_scope() as s:
        st = await service.status(s)
    return VerifyOut(result=VerifyResultOut.model_validate(res.model_dump()), backup=_to_out(st))


@router.post("/restore", response_model=RestoreOut)
async def restore_now(body: RestoreIn, request: Request, admin: User = Depends(admin_user)) -> RestoreOut:
    """Safe 2-step UI restore (`BK-06`) with mandatory `BK-03` pre-check and `pre-restore` safety snapshot."""
    if body.confirm.strip().upper() != "ВОССТАНОВИТЬ":
        raise HTTPException(400, "Для подтверждения введите слово ВОССТАНОВИТЬ")
    cookie_token = request.cookies.get(COOKIE)
    sess_hash = hash_token(cookie_token) if cookie_token else None
    try:
        outcome = await restore.restore_from_ui(
            snapshot_id=body.snapshot_id,
            restore_db=body.restore_db,
            restore_files=body.restore_files,
            restore_config=body.restore_config,
            admin_username=admin.nd_username,
            admin_session_hash=sess_hash,
        )
    except restore.RestoreError as e:
        raise HTTPException(400, str(e)) from e
    except verify.BackupVerifyError as e:
        raise HTTPException(422, str(e)) from e
    except drive.DriveError as e:
        raise HTTPException(502, str(e)) from e

    async with session_scope() as s:
        st = await service.status(s)
    return RestoreOut(**outcome.model_dump(), backup=_to_out(st))
