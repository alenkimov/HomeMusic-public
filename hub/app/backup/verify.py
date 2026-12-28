"""Dry-run backup verification (`BK-03`): SHA-256 manifest check + scratch PostgreSQL `pg_restore`."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

import psycopg
from psycopg import sql
from pydantic import BaseModel, Field

from app.backup import drive, manifest
from app.config import get_settings
from app.db import get_database_url
from app.errors import ExternalError
from app.library.layout import library_abs
from app.models.base import utcnow

VerifySource = Literal["local", "drive"]


class BackupVerifyError(ExternalError):
    """Raised when a backup fails SHA-256, path-safety, or scratch-database restore verification."""


class VerifyResult(BaseModel):
    ok: bool
    snapshot_id: str
    day: str
    source: VerifySource
    verified_at: datetime
    sha256: str
    tables: dict[str, int] = Field(default_factory=dict)
    files_checked: int = 0


def _verify_scratch_restore(dump_path: Path, mf: manifest.BackupManifest) -> dict[str, int]:
    """Create a disposable PostgreSQL scratch DB, run `pg_restore`, assert counts & zero secrets, and drop in finally."""
    base_url = get_database_url().set(drivername="postgresql")
    admin_dsn = base_url.render_as_string(hide_password=False)
    scratch_name = f"hm_verify_{uuid4().hex[:12]}"
    scratch_ident = sql.Identifier(scratch_name)

    with psycopg.connect(admin_dsn, autocommit=True) as admin_conn:
        admin_conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(scratch_ident))
    try:
        scratch_url = base_url.set(database=scratch_name)
        scratch_target = scratch_url._replace(password=None).render_as_string()
        env = os.environ | {"PGPASSWORD": scratch_url.password or ""}
        try:
            subprocess.run(
                [
                    "pg_restore",
                    "--no-owner",
                    "--no-privileges",
                    "--exit-on-error",
                    f"--dbname={scratch_target}",
                    str(dump_path),
                ],
                env=env,
                check=True,
                timeout=1800,
                capture_output=True,
            )
        except subprocess.CalledProcessError as e:
            stderr = (e.stderr or b"").decode("utf-8", errors="replace").strip()
            detail = stderr.splitlines()[-1] if stderr else f"код {e.returncode}"
            raise BackupVerifyError(f"Дамп не разворачивается через pg_restore: {detail[:240]}") from e

        scratch_dsn = scratch_url.render_as_string(hide_password=False)
        with psycopg.connect(scratch_dsn) as conn:
            existing = {
                str(row[0])
                for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()
            }
            restored_counts: dict[str, int] = {}
            for table, expected in mf.tables.items():
                if table not in existing:
                    raise BackupVerifyError(f"В развёрнутом дампе отсутствует таблица «{table}»")
                row = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()
                actual = int(row[0]) if row is not None else 0
                if actual != expected:
                    raise BackupVerifyError(
                        f"Количество строк в таблице «{table}» не совпало: в дампе {actual}, в манифесте {expected}"
                    )
                restored_counts[table] = actual

            # Keep pre-upgrade backups restorable while always asserting auth/session tables empty.
            for ephemeral in dict.fromkeys((*manifest.SECURITY_NOT_KEPT, *mf.excluded_tables)):
                if ephemeral in existing:
                    row = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(ephemeral))).fetchone()
                    actual = int(row[0]) if row is not None else 0
                    if actual != 0:
                        raise BackupVerifyError(
                            f"Нарушение BK-01: эфемерная таблица «{ephemeral}» содержит {actual} строк в дампе"
                        )

            if "app_settings" in existing:
                for key, raw_val in conn.execute("SELECT key, value_json FROM app_settings").fetchall():
                    val = json.loads(raw_val) if isinstance(raw_val, str) else raw_val
                    if key == "backup_oauth":
                        raise BackupVerifyError("Нарушение BK-01: OAuth-секреты попали в таблицу app_settings дампа")
                    if key == "backup" and isinstance(val, dict) and ("token" in val or "client_secret" in val):
                        raise BackupVerifyError("Нарушение BK-01: OAuth-токен попал в таблицу app_settings дампа")

        return restored_counts
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as cleanup_conn:
            cleanup_conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(scratch_ident))


def verify_staged_files(
    *,
    manifest_path: Path,
    dump_path: Path,
    source: VerifySource,
    config_digest: tuple[str, int] | None = None,
    file_digests: dict[str, tuple[str, int]] | None = None,
) -> VerifyResult:
    """Validate manifest safety, 100% SHA-256 checksums, and scratch-DB `pg_restore`."""
    try:
        mf = manifest.read_manifest(manifest_path)
    except manifest.ManifestError as e:
        raise BackupVerifyError(str(e)) from e

    if not dump_path.is_file():
        raise BackupVerifyError(f"Файл дампа БД не найден: {dump_path.name}")

    dump_sha, dump_size = manifest.sha256_file(dump_path)
    if dump_sha != mf.dump.sha256 or dump_size != mf.dump.size:
        raise BackupVerifyError(
            "Контрольная сумма SHA-256 дампа базы не совпала с manifest.json — резервная копия повреждена"
        )

    if mf.config is not None and config_digest is not None:
        cfg_sha, cfg_size = config_digest
        if cfg_sha != mf.config.sha256 or cfg_size != mf.config.size:
            raise BackupVerifyError("Контрольная сумма SHA-256 файла config.yaml не совпала с manifest.json")

    digests = file_digests or {}
    checked_files = 0
    for entry in mf.files:
        try:
            manifest.validate_not_secret_path(entry.rel_path)
            manifest.validate_not_secret_path(entry.drive_name)
        except manifest.ManifestError as e:
            raise BackupVerifyError(str(e)) from e
        got = digests.get(entry.key)
        if got is None:
            raise BackupVerifyError(f"В резервной копии отсутствует файл «{entry.rel_path}» ({entry.key})")
        f_sha, f_size = got
        if f_sha != entry.sha256 or f_size != entry.size:
            raise BackupVerifyError(
                f"Контрольная сумма SHA-256 файла «{entry.rel_path}» не совпала с manifest.json — файл повреждён"
            )
        checked_files += 1

    restored_counts = _verify_scratch_restore(dump_path, mf)
    return VerifyResult(
        ok=True,
        snapshot_id=mf.snapshot_id,
        day=mf.day,
        source=source,
        verified_at=utcnow(),
        sha256=dump_sha,
        tables=restored_counts,
        files_checked=checked_files,
    )


def find_local_dump(snapshot_id: str | None = None) -> tuple[str, Path] | None:
    """Locate a local dump by `snapshot_id` (or the newest scheduled local dump if omitted)."""
    hub_dir = get_settings().backups_dir / "hub"
    if not hub_dir.is_dir():
        return None
    found: list[tuple[str, str, manifest.SnapshotKind, Path]] = []
    for p in sorted(hub_dir.glob("hub-*.dump")):
        parsed = manifest.parse_dump_filename(p.name)
        if parsed is not None:
            sid, day, kind = parsed
            found.append((sid, day, kind, p))
    if not found:
        return None
    if snapshot_id is not None:
        hit = next((item for item in found if item[0] == snapshot_id), None)
        return (hit[0], hit[3]) if hit is not None else None
    scheduled = [item for item in found if item[2] == "scheduled"]
    pool = scheduled or found
    pool.sort(key=lambda item: (item[1], item[0]))
    newest = pool[-1]
    return newest[0], newest[3]


def verify_local_snapshot_sync(snapshot_id: str | None = None) -> VerifyResult:
    """Verify a local snapshot on disk against its `manifest-<id>.json` + scratch-DB `pg_restore`."""
    hit = find_local_dump(snapshot_id)
    if hit is None:
        raise BackupVerifyError("Локальная резервная копия не найдена на диске сервера")
    sid, dump_path = hit
    mf_path = dump_path.parent / manifest.manifest_filename(sid)
    if not mf_path.is_file():
        raise BackupVerifyError(f"Для локальной копии {sid} нет manifest.json — создайте свежий бэкап")
    try:
        mf = manifest.read_manifest(mf_path)
    except manifest.ManifestError as e:
        raise BackupVerifyError(str(e)) from e

    cfg_digest: tuple[str, int] | None = None
    cfg_path = get_settings().config_file
    if mf.config is not None and cfg_path.is_file():
        cfg_digest = manifest.sha256_file(cfg_path)

    file_digests: dict[str, tuple[str, int]] = {}
    for entry in mf.files:
        p = library_abs(entry.rel_path)
        if p.is_file():
            file_digests[entry.key] = manifest.sha256_file(p)

    return verify_staged_files(
        manifest_path=mf_path,
        dump_path=dump_path,
        source="local",
        config_digest=cfg_digest,
        file_digests=file_digests,
    )


async def verify_remote_snapshot(
    token: str,
    *,
    root_name: str,
    db_folder_name: str,
    files_folder_name: str,
    snapshot_id: str | None = None,
) -> VerifyResult:
    """Download `manifest` + `.dump` from Google Drive, stream-hash remote files, and run scratch-DB `pg_restore`."""
    staging_parent = get_settings().staging_dir / "backup-verify"
    staging_parent.mkdir(parents=True, exist_ok=True)

    async with drive.Drive(token) as d:
        root_id = await d.find_folder(root_name, None)
        if root_id is None:
            raise BackupVerifyError(f"На Google Диске не найдена папка «{root_name}»")
        db_id = await d.find_folder(db_folder_name, root_id)
        if db_id is None:
            raise BackupVerifyError("На Google Диске не найдена папка database с дампами БД")
        db_items = await d.list(db_id)
        by_name = {item.name: item for item in db_items}

        chosen_sid = snapshot_id
        if chosen_sid is None:
            days: list[str] = []
            for item in db_items:
                parsed = manifest.parse_dump_filename(item.name)
                if parsed is not None and parsed[2] == "scheduled":
                    days.append(parsed[0])
            if not days:
                raise BackupVerifyError("В папке копий на Google Диске нет ни одного дампа базы")
            chosen_sid = sorted(days)[-1]

        dump_remote = by_name.get(manifest.dump_filename(chosen_sid))
        if dump_remote is None:
            raise BackupVerifyError(f"На Google Диске нет дампа за {chosen_sid}")
        mf_remote = by_name.get(manifest.manifest_filename(chosen_sid))
        if mf_remote is None:
            raise BackupVerifyError(f"На Google Диске для копии {chosen_sid} нет manifest.json — создайте свежий бэкап")

        with TemporaryDirectory(dir=staging_parent, prefix="verify-") as tmp_str:
            tmp_dir = Path(tmp_str)
            mf_local = tmp_dir / mf_remote.name
            dump_local = tmp_dir / dump_remote.name
            await d.download(mf_remote.id, mf_local)
            try:
                mf = manifest.read_manifest(mf_local)
            except manifest.ManifestError as e:
                raise BackupVerifyError(str(e)) from e

            await d.download(dump_remote.id, dump_local)

            cfg_digest: tuple[str, int] | None = None
            if mf.config is not None:
                root_items = {item.name: item for item in await d.list(root_id)}
                if cfg_remote := root_items.get("config.yaml"):
                    cfg_digest = (
                        (cfg_remote.sha256, cfg_remote.size)
                        if cfg_remote.sha256 is not None
                        else await d.digest(cfg_remote.id)
                    )

            file_digests: dict[str, tuple[str, int]] = {}
            if mf.files:
                files_id = await d.find_folder(files_folder_name, root_id)
                remote_files = {item.name: item for item in (await d.list(files_id) if files_id else [])}
                for entry in mf.files:
                    rf = remote_files.get(entry.drive_name)
                    if rf is not None:
                        file_digests[entry.key] = (
                            (rf.sha256, rf.size) if rf.sha256 is not None else await d.digest(rf.id)
                        )

            return await asyncio.to_thread(
                verify_staged_files,
                manifest_path=mf_local,
                dump_path=dump_local,
                source="drive",
                config_digest=cfg_digest,
                file_digests=file_digests,
            )
