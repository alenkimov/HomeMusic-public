"""Google Drive + local 3-2-1 backup orchestration, GFS retention, and status reporting (`BK-01..BK-08`)."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.backup import drive, manifest, verify
from app.config import get_settings
from app.db import get_database_url, session_scope
from app.jobs.queue import PermanentError, enqueue, handler
from app.models.base import utcnow
from app.models.system import AppSetting, BackupFile, Job
from app.security import decrypt, encrypt

log = logging.getLogger(__name__)

KEY = "backup"
JOB = "backup_drive"
ROOT = "HomeMusic backups"
DB_FOLDER, FILES_FOLDER = "database", "files"
KEEP_DAILY, KEEP_WEEKLY = 7, 4
KEEP_PRE_RESTORE = 5
STALE_AFTER = timedelta(hours=48)
NOT_KEPT = manifest.NOT_KEPT

StorageLocation = Literal["local", "drive"]


class RemoteCopyMeta(BaseModel):
    day: str
    size: int
    sha256: str | None = None
    created_at: str | None = None


class SnapshotVerification(BaseModel):
    verified_at: str
    ok: bool
    source: verify.VerifySource
    error: str | None = None
    sha256: str | None = None


class BackupState(BaseModel):
    last_ok: str | None = None
    last_try: str | None = None
    error: str | None = None
    copies: list[RemoteCopyMeta] = Field(default_factory=list)
    files_count: int = 0
    files_size: int = 0
    drive_used: int | None = None
    drive_limit: int | None = None
    last_verified_at: str | None = None
    verify_ok: bool | None = None
    verify_error: str | None = None
    verified_id: str | None = None
    verifications: dict[str, SnapshotVerification] = Field(default_factory=dict)


class PendingDeviceInfo(BaseModel):
    user_code: str
    url: str


class SnapshotOut(BaseModel):
    id: str
    day: str
    created_at: datetime | None = None
    kind: manifest.SnapshotKind = "scheduled"
    size: int
    locations: list[StorageLocation]
    sha256: str | None = None
    verified_at: datetime | None = None
    verify_ok: bool | None = None
    verify_error: str | None = None
    tables: dict[str, int] = Field(default_factory=dict)
    files_count: int = 0


class ConnectInfo(BaseModel):
    user_code: str
    url: str
    interval: int


class StatusInfo(BaseModel):
    configured: bool
    credentials_source: drive.CredentialsSource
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
    copies: list[SnapshotOut] = Field(default_factory=list)
    files_count: int = 0
    files_size: int = 0
    drive_used: int | None = None
    drive_limit: int | None = None
    config_writable: bool = False
    pending: PendingDeviceInfo | None = None


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


async def _migrate_legacy_row(s: AsyncSession, row: AppSetting | None) -> BackupState:
    """Move any pre-BK-05 OAuth `token` / `pending` out of PostgreSQL `app_settings` into the local vault."""
    if row is None or not isinstance(row.value_json, dict):
        return BackupState()
    raw = dict(row.value_json)
    legacy_token = raw.pop("token", None)
    legacy_email = raw.pop("email", None)
    legacy_pending = raw.pop("pending", None)
    legacy_root = raw.pop("root", None)
    legacy_db = raw.pop("db", None)
    legacy_files = raw.pop("files", None)
    changed = any(x is not None for x in (legacy_token, legacy_pending, legacy_root, legacy_db, legacy_files))

    if changed:
        vault = drive.read_vault()
        if isinstance(legacy_token, str) and legacy_token and not vault.refresh_token_enc:
            vault.refresh_token_enc = legacy_token
        if isinstance(legacy_email, str) and legacy_email and not vault.email:
            vault.email = legacy_email
        if isinstance(legacy_root, str) and not vault.root_id:
            vault.root_id = legacy_root
        if isinstance(legacy_db, str) and not vault.db_id:
            vault.db_id = legacy_db
        if isinstance(legacy_files, str) and not vault.files_id:
            vault.files_id = legacy_files
        if isinstance(legacy_pending, dict) and not vault.pending and legacy_pending.get("code"):
            vault.pending = drive.PendingDeviceVault(
                code_enc=str(legacy_pending["code"]),
                user_code=str(legacy_pending.get("user_code") or ""),
                url=str(legacy_pending.get("url") or "https://www.google.com/device"),
                interval=int(legacy_pending.get("interval") or 5),
                until=str(legacy_pending.get("until") or utcnow().isoformat()),
            )
        drive.save_vault(vault)
        row.value_json = raw
        await s.flush()

    try:
        return BackupState.model_validate(raw)
    except ValidationError:
        return BackupState()


async def load_state(s: AsyncSession) -> BackupState:
    row = await s.get(AppSetting, KEY)
    return await _migrate_legacy_row(s, row)


async def save_state(s: AsyncSession, st: BackupState) -> BackupState:
    payload = st.model_dump(mode="json", exclude_none=True)
    row = await s.get(AppSetting, KEY)
    if row is None:
        s.add(AppSetting(key=KEY, value_json=payload))
    else:
        row.value_json = payload
    await s.flush()
    return st


def is_connected() -> bool:
    return drive.vault_refresh_token() is not None


async def connect_start(s: AsyncSession) -> ConnectInfo:
    """Request a Google Device OAuth code (`google.com/device`) and store it encrypted in the local vault."""
    _ = await load_state(s)
    code = await drive.device_start()
    vault = drive.read_vault()
    vault.pending = drive.PendingDeviceVault(
        code_enc=encrypt(code.device_code),
        user_code=code.user_code,
        url=code.url,
        interval=code.interval,
        until=(utcnow() + timedelta(seconds=code.expires_in)).isoformat(),
    )
    drive.save_vault(vault)
    return ConnectInfo(user_code=code.user_code, url=code.url, interval=code.interval)


async def connect_poll(s: AsyncSession) -> str:
    """Return `pending`, `connected`, or `failed:<reason>`. Queues initial backup on first connection."""
    st = await load_state(s)
    vault = drive.read_vault()
    pending = vault.pending
    if pending is None:
        return "connected" if drive.vault_refresh_token() else "failed:Вход не начат"
    until = _parse_iso(pending.until)
    if until is not None and until < utcnow():
        vault.pending = None
        drive.save_vault(vault)
        return "failed:Код устарел — начните заново"
    try:
        device_code = decrypt(pending.code_enc)
        grant = await drive.device_poll(device_code)
    except (drive.DriveError, RuntimeError, ValueError) as e:
        vault.pending = None
        drive.save_vault(vault)
        return f"failed:{e}"
    if grant is None:
        return "pending"

    old_token = drive.vault_refresh_token()
    old_email = vault.email
    if old_token and old_token != grant.refresh_token:
        await drive.revoke(old_token)

    vault.pending = None
    vault.refresh_token_enc = encrypt(grant.refresh_token)
    vault.email = grant.email
    vault.root_id = None
    vault.db_id = None
    vault.files_id = None
    drive.save_vault(vault)

    st.error = None
    await save_state(s, st)
    if old_email and grant.email and old_email != grant.email:
        await s.execute(delete(BackupFile))
    await request(s, dump=True)
    return "connected"


async def disconnect(s: AsyncSession) -> None:
    """Revoke Google Drive refresh token and clear connection state while keeping local & cloud snapshots."""
    _ = await load_state(s)
    vault = drive.read_vault()
    if token := drive.vault_refresh_token():
        await drive.revoke(token)
    vault.refresh_token_enc = None
    vault.email = None
    vault.pending = None
    vault.root_id = None
    vault.db_id = None
    vault.files_id = None
    drive.save_vault(vault)


async def running(s: AsyncSession) -> bool:
    cnt = await s.scalar(select(func.count(Job.id)).where(Job.kind == JOB, Job.status.in_(("queued", "running"))))
    return int(cnt or 0) > 0


async def request(s: AsyncSession, *, dump: bool = False) -> bool:
    """Queue a backup job unless one is already running."""
    if await running(s):
        return False
    await enqueue(s, JOB, {"dump": dump}, max_attempts=3)
    return True


def keep(days: list[date]) -> set[date]:
    """GFS local retention: newest 7 daily snapshots + earliest snapshot of each of the 4 preceding ISO weeks."""
    days = sorted(set(days), reverse=True)
    daily = days[:KEEP_DAILY]
    first: dict[tuple[int, int], date] = {}
    for d in days:
        first[d.isocalendar()[:2]] = d
    weekly = [first[w] for w in sorted(first, reverse=True) if first[w] not in daily][:KEEP_WEEKLY]
    return set(daily) | set(weekly)


def _dump_day(name: str) -> date | None:
    parsed = manifest.parse_dump_filename(name)
    if parsed is None or parsed[2] != "scheduled":
        return None
    return date.fromisoformat(parsed[1])


def _run_pg_dump(dest: Path, *, snapshot_id: str | None = None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    database = get_database_url().set(drivername="postgresql")
    target = database._replace(password=None).render_as_string()
    env = os.environ | {"PGPASSWORD": database.password or ""}
    with NamedTemporaryFile(dir=dest.parent, prefix=".hub-backup-", suffix=".part", delete=False) as file:
        tmp = Path(file.name)
    cmd = [
        "pg_dump",
        "--format=custom",
        f"--dbname={target}",
        f"--file={tmp}",
        *(f"--exclude-table-data=public.{t}" for t in NOT_KEPT),
    ]
    if snapshot_id is not None:
        cmd.append(f"--snapshot={snapshot_id}")
    try:
        subprocess.run(
            cmd,
            env=env,
            check=True,
            timeout=3600,
            capture_output=True,
        )
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def _prune_local_snapshots(dest_dir: Path) -> None:
    scheduled: list[tuple[date, str, Path]] = []
    pre_restores: list[tuple[str, Path]] = []
    for p in sorted(dest_dir.glob("hub-*.dump")):
        parsed = manifest.parse_dump_filename(p.name)
        if parsed is None:
            continue
        sid, day, kind = parsed
        if kind == "pre_restore":
            pre_restores.append((sid, p))
        else:
            scheduled.append((date.fromisoformat(day), sid, p))

    kept_days = keep([d for d, _sid, _p in scheduled])
    for d, sid, old in scheduled:
        if d not in kept_days:
            old.unlink(missing_ok=True)
            (dest_dir / manifest.manifest_filename(sid)).unlink(missing_ok=True)

    for p in sorted(dest_dir.glob("manifest-*.json")):
        if (m_day := manifest.parse_manifest_day(p.name)) is not None and m_day not in kept_days:
            p.unlink(missing_ok=True)

    for sid, old in sorted(pre_restores, key=lambda x: x[0])[:-KEEP_PRE_RESTORE]:
        old.unlink(missing_ok=True)
        (dest_dir / manifest.manifest_filename(sid)).unlink(missing_ok=True)


def _dump_with_manifest(
    *,
    snapshot_id: str,
    day: str,
    kind: manifest.SnapshotKind,
    dest_dir: Path,
    wanted_files: Sequence[tuple[str, Path, str]] = (),
) -> tuple[Path, manifest.BackupManifest]:
    dest = dest_dir / manifest.dump_filename(snapshot_id)
    with manifest.export_snapshot(tables=manifest.CORE_TABLES) as (pg_snapshot_id, counts):
        dump_path = _run_pg_dump(dest, snapshot_id=pg_snapshot_id)
    _mf_path, mf = manifest.build_and_write_manifest(
        snapshot_id=snapshot_id,
        day=day,
        kind=kind,
        dump_path=dump_path,
        wanted_files=wanted_files,
        table_counts=counts,
    )
    _prune_local_snapshots(dest_dir)
    return dump_path, mf


def backup_hub_db() -> Path:
    """Create a local custom PostgreSQL dump + atomic SHA-256 `manifest.json` from one MVCC snapshot."""
    dest_dir = get_settings().backups_dir / "hub"
    today = date.today().isoformat()
    dest, _mf = _dump_with_manifest(snapshot_id=today, day=today, kind="scheduled", dest_dir=dest_dir)
    return dest


async def create_local_snapshot(*, kind: manifest.SnapshotKind = "scheduled") -> tuple[Path, manifest.BackupManifest]:
    """Create a full local snapshot (`hub-*.dump` + `manifest-*.json`) including library upload checksums."""
    async with session_scope() as s:
        wanted = await manifest.collect_wanted_files(s)
    wanted_seq = [(key, p, rel) for key, (p, rel, _stamp) in wanted.items()]
    now = datetime.now()
    day = now.date().isoformat()
    sid = f"pre-restore-{now:%Y%m%d-%H%M%S}" if kind == "pre_restore" else day
    dest_dir = get_settings().backups_dir / "hub"
    return await asyncio.to_thread(
        _dump_with_manifest,
        snapshot_id=sid,
        day=day,
        kind=kind,
        dest_dir=dest_dir,
        wanted_files=wanted_seq,
    )


async def _ensure_manifest_for_dump(dump_path: Path, s: AsyncSession) -> tuple[Path, manifest.BackupManifest]:
    parsed = manifest.parse_dump_filename(dump_path.name)
    sid, day, kind = parsed if parsed is not None else (date.today().isoformat(), date.today().isoformat(), "scheduled")
    wanted = await manifest.collect_wanted_files(s)
    wanted_seq = [(key, p, rel) for key, (p, rel, _stamp) in wanted.items()]

    def _resolve() -> tuple[Path, manifest.BackupManifest]:
        dump_sha, dump_size = manifest.sha256_file(dump_path)
        mf_path = dump_path.parent / manifest.manifest_filename(sid)
        existing: manifest.BackupManifest | None = None
        if mf_path.is_file():
            try:
                existing = manifest.read_manifest(mf_path)
            except manifest.ManifestError as e:
                log.warning("backup: unreadable manifest %s, rebuilding: %s", mf_path.name, e)
        if existing is not None:
            if (
                existing.dump.name != dump_path.name
                or existing.dump.size != dump_size
                or existing.dump.sha256 != dump_sha
            ):
                # Never overwrite a valid manifest over a mismatched dump; let BK-03 verification report the corruption.
                return mf_path, existing
            cfg_blob = manifest.build_config_blob()
            entries = manifest.build_file_entries(wanted_seq)
            if existing.files == entries and existing.config == cfg_blob:
                return mf_path, existing
            return manifest.build_and_write_manifest(
                snapshot_id=sid,
                day=day,
                kind=kind,
                dump_path=dump_path,
                table_counts=existing.tables,
                excluded_tables=existing.excluded_tables,
                dump_digest=(dump_sha, dump_size),
                config_blob=cfg_blob,
                config_resolved=True,
                file_entries=entries,
            )
        return manifest.build_and_write_manifest(
            snapshot_id=sid,
            day=day,
            kind=kind,
            dump_path=dump_path,
            wanted_files=wanted_seq,
            dump_digest=(dump_sha, dump_size),
        )

    return await asyncio.to_thread(_resolve)


async def _folders(d: drive.Drive) -> tuple[str, str, str]:
    vault = drive.read_vault()
    root = vault.root_id or await d.folder(ROOT)
    db = vault.db_id or await d.folder(DB_FOLDER, root)
    files = vault.files_id or await d.folder(FILES_FOLDER, root)
    if (root, db, files) != (vault.root_id, vault.db_id, vault.files_id):
        vault.root_id, vault.db_id, vault.files_id = root, db, files
        drive.save_vault(vault)
    return root, db, files


def _record_verification(
    st: BackupState,
    *,
    snapshot_id: str,
    ok: bool,
    source: verify.VerifySource,
    sha256: str | None = None,
    error: str | None = None,
) -> None:
    now_iso = utcnow().isoformat()
    st.last_verified_at = now_iso
    st.verify_ok = ok
    st.verify_error = error
    st.verified_id = snapshot_id
    st.verifications[snapshot_id] = SnapshotVerification(
        verified_at=now_iso,
        ok=ok,
        source=source,
        error=error,
        sha256=sha256,
    )


async def verify_and_record(
    snapshot_id: str | None = None,
    *,
    prefer_remote: bool = True,
) -> verify.VerifyResult:
    """Run `BK-03` verification (Drive or local), persist outcome into `AppSetting('backup')`, and return result."""
    token = drive.vault_refresh_token() if prefer_remote else None
    use_remote = bool(token and drive.configured() and prefer_remote)
    if use_remote and snapshot_id is not None and snapshot_id.startswith("pre-restore-"):
        use_remote = False

    source: verify.VerifySource = "drive" if use_remote else "local"
    try:
        if use_remote and token is not None:
            res = await verify.verify_remote_snapshot(
                token,
                root_name=ROOT,
                db_folder_name=DB_FOLDER,
                files_folder_name=FILES_FOLDER,
                snapshot_id=snapshot_id,
            )
        else:
            res = await asyncio.to_thread(verify.verify_local_snapshot_sync, snapshot_id)
    except (verify.BackupVerifyError, drive.DriveError) as e:
        failed_id = snapshot_id or "latest"
        async with session_scope() as s:
            st = await load_state(s)
            _record_verification(st, snapshot_id=failed_id, ok=False, source=source, error=str(e))
            await save_state(s, st)
        if isinstance(e, verify.BackupVerifyError):
            raise
        raise verify.BackupVerifyError(str(e)) from e

    async with session_scope() as s:
        st = await load_state(s)
        _record_verification(st, snapshot_id=res.snapshot_id, ok=True, source=res.source, sha256=res.sha256)
        await save_state(s, st)
    return res


def _latest_scheduled_local_dump() -> Path | None:
    hit = verify.find_local_dump(None)
    return hit[1] if hit is not None else None


async def _record_error(error: str) -> None:
    async with session_scope() as s:
        st = await load_state(s)
        st.error = error
        await save_state(s, st)


@dataclass(frozen=True, slots=True)
class _SyncFilesResult:
    files_count: int
    files_size: int
    synced: dict[str, tuple[Path, str, str]]
    changed: bool


def _reconcile_manifest_files(
    dump_path: Path,
    mf_path: Path,
    mf: manifest.BackupManifest,
    synced: dict[str, tuple[Path, str, str]],
) -> tuple[Path, manifest.BackupManifest, bool]:
    """Rebuild `mf.files` from `synced` if files vanished or changed mid-backup, preserving `mf.tables`."""
    dump_sha, dump_size = manifest.sha256_file(dump_path)
    if (
        mf.dump.name != dump_path.name
        or mf.dump.size != dump_size
        or mf.dump.sha256 != dump_sha
    ):
        return mf_path, mf, False
    synced_seq = [(key, p, rel) for key, (p, rel, _stamp) in synced.items()]
    entries = manifest.build_file_entries(synced_seq)
    if entries == mf.files:
        return mf_path, mf, False
    new_path, new_mf = manifest.build_and_write_manifest(
        snapshot_id=mf.snapshot_id,
        day=mf.day,
        kind=mf.kind,
        dump_path=dump_path,
        table_counts=mf.tables,
        excluded_tables=mf.excluded_tables,
        dump_digest=(dump_sha, dump_size),
        config_blob=mf.config,
        config_resolved=True,
        file_entries=entries,
    )
    return new_path, new_mf, True


async def _sync_drive_files(d: drive.Drive, s: AsyncSession, files_folder: str) -> _SyncFilesResult:
    wanted = await manifest.collect_wanted_files(s)
    have = {b.key: b for b in (await s.execute(select(BackupFile))).scalars()}
    synced: dict[str, tuple[Path, str, str]] = {}
    changed = False
    for key, (p, rel, stamp) in wanted.items():
        old = have.get(key)
        if old is not None and old.stamp == stamp:
            if old.gone_at is not None:
                old.gone_at = None
            synced[key] = (p, rel, stamp)
            continue
        if not await asyncio.to_thread(p.is_file):
            log.warning("backup: skipping missing local file %s (%s)", key, p)
            changed = True
            continue
        try:
            up = await d.upload(p, key.replace(":", "-") + p.suffix, files_folder)
        except FileNotFoundError:
            log.warning("backup: skipping missing local file %s (%s)", key, p)
            changed = True
            continue
        synced[key] = (p, rel, stamp)
        changed = True
        if old is not None:
            await d.delete(old.drive_id)
        await s.execute(
            insert(BackupFile)
            .values(
                key=key,
                drive_id=up.id,
                size=up.size,
                stamp=stamp,
                uploaded_at=utcnow(),
                gone_at=None,
            )
            .on_conflict_do_update(
                index_elements=[BackupFile.key],
                set_={
                    "drive_id": up.id,
                    "size": up.size,
                    "stamp": stamp,
                    "uploaded_at": utcnow(),
                    "gone_at": None,
                },
            )
        )
        await s.commit()

    now = utcnow()
    await s.execute(
        update(BackupFile)
        .where(BackupFile.key.not_in(list(synced) or [""]), BackupFile.gone_at.is_(None))
        .values(gone_at=now)
    )
    keep_for = timedelta(days=get_settings().cfg.library.trash_days)
    for b in (await s.execute(select(BackupFile).where(BackupFile.gone_at < now - keep_for))).scalars().all():
        await d.delete(b.drive_id)
        await s.delete(b)

    stored = await s.scalar(select(func.coalesce(func.sum(BackupFile.size), 0)))
    files_total = await s.scalar(select(func.count()).select_from(BackupFile))
    return _SyncFilesResult(
        files_count=int(files_total or 0),
        files_size=int(stored or 0),
        synced=synced,
        changed=changed,
    )


async def _prune_older_remote_dumps(
    d: drive.Drive,
    db_folder: str,
    *,
    keep_dump_id: str,
    keep_mf_id: str,
) -> list[drive.DriveFile]:
    db_items = await d.list(db_folder)
    for f in db_items:
        if f.id != keep_dump_id and f.id != keep_mf_id and (
            _dump_day(f.name) is not None or manifest.parse_manifest_day(f.name) is not None
        ):
            await d.delete(f.id)
    return await d.list(db_folder)


def _build_remote_copies(
    items: Sequence[drive.DriveFile],
    *,
    current_day: str,
    current_sha256: str,
) -> list[RemoteCopyMeta]:
    copies: list[RemoteCopyMeta] = []
    for f in items:
        if (d_item := _dump_day(f.name)) is not None:
            iso_day = d_item.isoformat()
            copies.append(
                RemoteCopyMeta(
                    day=iso_day,
                    size=f.size,
                    sha256=current_sha256 if iso_day == current_day else None,
                    created_at=f.created or None,
                )
            )
    copies.sort(key=lambda c: c.day, reverse=True)
    return copies


async def run(*, dump: bool = False) -> BackupState:
    """Create/refresh today's snapshot + manifest, sync to Google Drive if connected, and run BK-03 verification."""
    async with session_scope() as s:
        st = await load_state(s)
        st.last_try = utcnow().isoformat()
        await save_state(s, st)

    token = drive.vault_refresh_token()
    has_drive = bool(token and drive.configured())

    existing_path = None if dump else _latest_scheduled_local_dump()
    if existing_path is None:
        path, mf = await create_local_snapshot(kind="scheduled")
        mf_path = path.parent / manifest.manifest_filename(mf.snapshot_id)
    else:
        path = existing_path
        async with session_scope() as s:
            mf_path, mf = await _ensure_manifest_for_dump(path, s)

    if not has_drive or token is None:
        try:
            await verify_and_record(mf.snapshot_id, prefer_remote=False)
        except (drive.DriveError, verify.BackupVerifyError) as e:
            await _record_error(str(e))
            raise
        async with session_scope() as s:
            st = await load_state(s)
            st.last_ok = utcnow().isoformat()
            st.error = None
            return await save_state(s, st)

    day = date.fromisoformat(mf.day)
    try:
        async with drive.Drive(token) as d, session_scope() as s:
            st = await load_state(s)
            root, db_folder, files_folder = await _folders(d)

            dump_name = manifest.dump_filename(day.isoformat())
            mf_name = manifest.manifest_filename(day.isoformat())
            sent_dump = await d.upload(path, dump_name, db_folder)
            sent_mf = await d.upload(mf_path, mf_name, db_folder)

            # Remove only same-day duplicates before remote verification; older dumps stay intact until it passes.
            db_items = await d.list(db_folder)
            for f in db_items:
                if (f.name == dump_name and f.id != sent_dump.id) or (f.name == mf_name and f.id != sent_mf.id):
                    await d.delete(f.id)

            tops = await d.list(root)
            latest_mf_up = await d.upload(mf_path, "manifest.json", root)
            for f in tops:
                if f.name == "manifest.json" and f.id != latest_mf_up.id:
                    await d.delete(f.id)

            cfg = get_settings().config_file
            if cfg.is_file():
                new_cfg = await d.upload(cfg, "config.yaml", root)
                for f in tops:
                    if f.name == "config.yaml" and f.id != new_cfg.id:
                        await d.delete(f.id)

            sync_res = await _sync_drive_files(d, s, files_folder)
            if sync_res.changed or {e.key for e in mf.files} != set(sync_res.synced):
                mf_path, mf, mf_changed = await asyncio.to_thread(
                    _reconcile_manifest_files, path, mf_path, mf, sync_res.synced
                )
                if mf_changed:
                    prev_mf_id, prev_latest_id = sent_mf.id, latest_mf_up.id
                    sent_mf = await d.upload(mf_path, mf_name, db_folder)
                    await d.delete(prev_mf_id)
                    latest_mf_up = await d.upload(mf_path, "manifest.json", root)
                    await d.delete(prev_latest_id)

            about = await d.about()
            if about.email:
                vault = drive.read_vault()
                if vault.email != about.email:
                    vault.email = about.email
                    drive.save_vault(vault)

            st.files_count = sync_res.files_count
            st.files_size = sync_res.files_size
            st.drive_used = about.used
            st.drive_limit = about.limit
            await save_state(s, st)

        await verify_and_record(day.isoformat(), prefer_remote=True)

        async with drive.Drive(token) as d, session_scope() as s:
            refreshed_items = await _prune_older_remote_dumps(
                d,
                db_folder,
                keep_dump_id=sent_dump.id,
                keep_mf_id=sent_mf.id,
            )
            about = await d.about()
            st = await load_state(s)
            st.last_ok = utcnow().isoformat()
            st.error = None
            st.copies = _build_remote_copies(
                refreshed_items,
                current_day=day.isoformat(),
                current_sha256=mf.dump.sha256,
            )
            st.drive_used = about.used
            st.drive_limit = about.limit
            return await save_state(s, st)
    except (drive.DriveError, verify.BackupVerifyError) as e:
        await _record_error(str(e))
        raise


@handler(JOB)
async def handle_backup(job: Job) -> None:
    try:
        await run(dump=bool(job.payload_json.get("dump")))
    except drive.Unauthorized as e:
        raise PermanentError(str(e)) from e
    log.info("backup: completed and verified")


def _config_is_writable() -> bool:
    cfg = get_settings().config_file
    if cfg.exists():
        return os.access(cfg, os.W_OK) and os.access(cfg.parent, os.W_OK)
    return cfg.parent.is_dir() and os.access(cfg.parent, os.W_OK)


def _merge_snapshots(st: BackupState, *, connected: bool) -> list[SnapshotOut]:
    merged: dict[str, SnapshotOut] = {}
    hub_dir = get_settings().backups_dir / "hub"
    if hub_dir.is_dir():
        for p in sorted(hub_dir.glob("hub-*.dump")):
            parsed = manifest.parse_dump_filename(p.name)
            if parsed is None:
                continue
            sid, day, kind = parsed
            st_stat = p.stat()
            created = datetime.fromtimestamp(st_stat.st_mtime)
            mf_path = hub_dir / manifest.manifest_filename(sid)
            mf: manifest.BackupManifest | None = None
            if mf_path.is_file():
                try:
                    mf = manifest.read_manifest(mf_path)
                except manifest.ManifestError:
                    mf = None
            v_rec = st.verifications.get(sid)
            merged[sid] = SnapshotOut(
                id=sid,
                day=day,
                created_at=mf.created_at if mf is not None else created,
                kind=kind,
                size=st_stat.st_size,
                locations=["local"],
                sha256=mf.dump.sha256 if mf is not None else (v_rec.sha256 if v_rec else None),
                verified_at=_parse_iso(v_rec.verified_at) if v_rec else None,
                verify_ok=v_rec.ok if v_rec else None,
                verify_error=v_rec.error if v_rec else None,
                tables=mf.tables if mf is not None else {},
                files_count=len(mf.files) if mf is not None else 0,
            )

    if connected:
        for rc in st.copies:
            sid = rc.day
            v_rec = st.verifications.get(sid)
            if sid in merged:
                existing = merged[sid]
                if "drive" not in existing.locations:
                    existing.locations.append("drive")
                if not existing.sha256 and rc.sha256:
                    existing.sha256 = rc.sha256
            else:
                merged[sid] = SnapshotOut(
                    id=sid,
                    day=rc.day,
                    created_at=_parse_iso(rc.created_at.removesuffix("Z")) if rc.created_at else None,
                    kind="scheduled",
                    size=rc.size,
                    locations=["drive"],
                    sha256=rc.sha256 or (v_rec.sha256 if v_rec else None),
                    verified_at=_parse_iso(v_rec.verified_at) if v_rec else None,
                    verify_ok=v_rec.ok if v_rec else None,
                    verify_error=v_rec.error if v_rec else None,
                    tables={},
                    files_count=st.files_count,
                )

    return sorted(merged.values(), key=lambda item: (item.day, item.created_at or datetime.min, item.id), reverse=True)


async def status(s: AsyncSession) -> StatusInfo:
    st = await load_state(s)
    vault = drive.read_vault()
    connected = drive.vault_refresh_token() is not None
    last_ok = _parse_iso(st.last_ok)
    last_verified = _parse_iso(st.last_verified_at)
    copies = _merge_snapshots(st, connected=connected)
    if last_ok is None and copies:
        newest_local = next((c for c in copies if c.created_at is not None), None)
        if newest_local is not None and not connected:
            last_ok = newest_local.created_at
    stale = (st.verify_ok is False) or (connected and (last_ok is None or utcnow() - last_ok > STALE_AFTER))
    return StatusInfo(
        configured=drive.configured(),
        credentials_source=drive.credentials_source(),
        masked_client_id=drive.masked_client_id(),
        connected=connected,
        email=vault.email if connected else None,
        running=await running(s),
        last_ok=last_ok,
        last_try=_parse_iso(st.last_try),
        error=st.error,
        stale=stale,
        last_verified_at=last_verified,
        verify_ok=st.verify_ok,
        verify_error=st.verify_error,
        verified_id=st.verified_id,
        copies=copies,
        files_count=st.files_count,
        files_size=st.files_size,
        drive_used=st.drive_used,
        drive_limit=st.drive_limit,
        config_writable=_config_is_writable(),
        pending=(
            PendingDeviceInfo(user_code=vault.pending.user_code, url=vault.pending.url)
            if vault.pending is not None
            else None
        ),
    )
