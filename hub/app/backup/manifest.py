"""Atomic SHA-256 manifests, path-traversal guards, and secret exclusion rules for Hub backups."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import Literal

import psycopg
from psycopg import sql
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_database_url
from app.errors import ExternalError
from app.library.importer import album_reldir
from app.library.layout import library_abs
from app.models.base import utcnow
from app.models.library import Album, LibraryEvent, TrackFile

SnapshotKind = Literal["scheduled", "pre_restore"]
log = logging.getLogger(__name__)

# Auth/session and short-lived operational tables always asserted empty on verify (`BK-01`), even for older manifests.
SECURITY_NOT_KEPT: tuple[str, ...] = (
    "sessions",
    "auth_challenges",
    "email_codes",
    "catalog_cache",
    "jobs",
    "integration_auth_attempts",
    "relay_messages",
)

# High-volume logs and lazily re-fetched caches with zero inbound FKs.
# `catalog_releases` and `catalog_release_refs` are intentionally kept because
# `artist_catalog_releases`, `catalog_release_track_links`, and `catalog_clean_isrcs`
# reference them via FKs and they store user/Tidy merges and edition folding.
CACHE_NOT_KEPT: tuple[str, ...] = (
    "outbound_requests",
    "artist_banners",
    "catalog_release_matches",
)

NOT_KEPT: tuple[str, ...] = SECURITY_NOT_KEPT + CACHE_NOT_KEPT

# Core listener and library tables recorded in manifest.json and verified after scratch-DB pg_restore.
CORE_TABLES: tuple[str, ...] = (
    "users",
    "tracks",
    "track_files",
    "albums",
    "artists",
    "playlists",
    "playlist_items",
    "play_events",
    "lyrics",
)

_SECRET_EXTS = frozenset({".pem", ".key", ".p12", ".pfx", ".kdbx"})
_CONFIG_LIKE_EXTS = frozenset({".json", ".yaml", ".yml", ".txt", ".ini", ".conf", ".cfg", ".toml", ".db", ".enc", ""})
_SECRET_TOKENS = (
    "client_secret",
    "secret_key",
    "hub_secret",
    "master_key",
    "cookie",
    "oauth",
    "token",
    "credential",
    "passwd",
    "backup_drive",
)
_PRE_RESTORE_RE = re.compile(r"^pre-restore-(\d{4})(\d{2})(\d{2})-(\d{6})$")
_COMPACT_DAY_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")


class ManifestError(ExternalError):
    """Manifest is missing, malformed, or references an unsafe or secret path."""


class ManifestBlob(BaseModel):
    name: str
    sha256: str
    size: int


class ManifestFileEntry(BaseModel):
    key: str
    rel_path: str
    drive_name: str
    sha256: str
    size: int


class BackupManifest(BaseModel):
    version: int = 1
    snapshot_id: str
    day: str
    kind: SnapshotKind = "scheduled"
    created_at: datetime
    dump: ManifestBlob
    config: ManifestBlob | None = None
    tables: dict[str, int] = Field(default_factory=dict)
    excluded_tables: list[str] = Field(default_factory=lambda: list(NOT_KEPT))
    files: list[ManifestFileEntry] = Field(default_factory=list)


def validate_safe_relpath(rel_path: str) -> str:
    """Reject traversal (`..`), absolute paths, backslashes, drive letters, and null bytes."""
    if not rel_path or "\x00" in rel_path or "\\" in rel_path:
        raise ManifestError(f"Небезопасный путь в резервной копии: {rel_path!r}")
    if rel_path.startswith(("/", "~")) or ":" in rel_path:
        raise ManifestError(f"Абсолютный путь запрещён в резервной копии: {rel_path!r}")
    parts = PurePosixPath(rel_path).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ManifestError(f"Обход каталога запрещён в резервной копии: {rel_path!r}")
    return "/".join(parts)


def validate_not_secret_path(rel_path: str) -> str:
    """Enforce BK-01 hard exclusion of `.env`, keys, cookies, OAuth tokens, and vault files."""
    clean = validate_safe_relpath(rel_path)
    parts = [p.lower() for p in PurePosixPath(clean).parts]
    if any(p in (".git", "vault", ".ssh") for p in parts[:-1]):
        raise ManifestError(f"Секретный каталог запрещён в резервной копии: {rel_path!r}")
    leaf = parts[-1]
    if leaf == ".env" or leaf.startswith((".env.", "id_rsa", "id_ed25519")):
        raise ManifestError(f"Файл секретов запрещён в резервной копии: {rel_path!r}")
    suffix = PurePosixPath(leaf).suffix
    if suffix in _SECRET_EXTS:
        raise ManifestError(f"Ключ шифрования запрещён в резервной копии: {rel_path!r}")
    if suffix in _CONFIG_LIKE_EXTS and any(tok in leaf for tok in _SECRET_TOKENS):
        raise ManifestError(f"Токены и учётные данные запрещены в резервной копии: {rel_path!r}")
    return clean


def validate_manifest(manifest: BackupManifest) -> BackupManifest:
    """Validate all paths and checksum formats inside a parsed manifest."""
    validate_not_secret_path(manifest.dump.name)
    if "/" in manifest.dump.name:
        raise ManifestError(f"Некорректное имя файла дампа: {manifest.dump.name!r}")
    if manifest.config is not None:
        validate_not_secret_path(manifest.config.name)
        if "/" in manifest.config.name:
            raise ManifestError(f"Некорректное имя файла конфигурации: {manifest.config.name!r}")
    for entry in manifest.files:
        validate_not_secret_path(entry.rel_path)
        validate_not_secret_path(entry.drive_name)
        if "/" in entry.drive_name:
            raise ManifestError(f"Некорректное имя файла в облаке: {entry.drive_name!r}")
    return manifest


def sha256_file(path: Path) -> tuple[str, int]:
    """Stream SHA-256 digest and exact byte size of `path`."""
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
        size = os.fstat(f.fileno()).st_size
    return digest, size


def atomic_write_bytes(dest: Path, payload: bytes) -> Path:
    """Write `payload` to a `.part` sibling, fsync, and atomically `replace` `dest`."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent, prefix=f".{dest.stem}-", suffix=".part", delete=False) as f:
        tmp = Path(f.name)
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    try:
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def manifest_filename(snapshot_id: str) -> str:
    return f"manifest-{snapshot_id}.json"


def dump_filename(snapshot_id: str) -> str:
    return f"hub-{snapshot_id}.dump"


def parse_dump_filename(name: str) -> tuple[str, str, SnapshotKind] | None:
    """Parse `hub-YYYY-MM-DD.dump`, legacy `hub-YYYYMMDD.dump`, or `hub-pre-restore-YYYYMMDD-HHMMSS.dump`."""
    if not (name.startswith("hub-") and name.endswith(".dump")):
        return None
    stem = name.removeprefix("hub-").removesuffix(".dump")
    if m := _PRE_RESTORE_RE.match(stem):
        day = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        try:
            date.fromisoformat(day)
        except ValueError:
            return None
        return stem, day, "pre_restore"
    if m := _COMPACT_DAY_RE.match(stem):
        day = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        try:
            date.fromisoformat(day)
        except ValueError:
            return None
        return day, day, "scheduled"
    try:
        d = date.fromisoformat(stem)
    except ValueError:
        return None
    return d.isoformat(), d.isoformat(), "scheduled"


def parse_manifest_day(name: str) -> date | None:
    """Return the date for a scheduled `manifest-YYYY-MM-DD.json` file, or None."""
    if not (name.startswith("manifest-") and name.endswith(".json")):
        return None
    stem = name.removeprefix("manifest-").removesuffix(".json")
    try:
        return date.fromisoformat(stem)
    except ValueError:
        return None


def write_manifest(dest: Path, manifest: BackupManifest) -> Path:
    validate_manifest(manifest)
    payload = (manifest.model_dump_json(indent=2) + "\n").encode("utf-8")
    return atomic_write_bytes(dest, payload)


def read_manifest(path: Path) -> BackupManifest:
    if not path.is_file():
        raise ManifestError(f"Файл манифеста не найден: {path.name}")
    try:
        parsed = BackupManifest.model_validate_json(path.read_bytes())
    except (OSError, ValidationError, ValueError) as e:
        raise ManifestError(f"Повреждён manifest.json ({path.name}): {e}") from e
    return validate_manifest(parsed)


def _count_tables(conn: psycopg.Connection, tables: Sequence[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    existing = {
        str(row[0])
        for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()
    }
    for table in tables:
        if table in existing:
            row = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()
            counts[table] = int(row[0]) if row is not None else 0
    return counts


def query_table_counts(conninfo: str | None = None, tables: Sequence[str] = CORE_TABLES) -> dict[str, int]:
    """Read exact row counts for `tables` from PostgreSQL via psycopg identifier quoting."""
    dsn = conninfo or get_database_url().set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(dsn) as conn:
        return _count_tables(conn, tables)


@contextmanager
def export_snapshot(
    conninfo: str | None = None,
    tables: Sequence[str] = CORE_TABLES,
) -> Generator[tuple[str, dict[str, int]]]:
    """Hold a `REPEATABLE READ READ ONLY` transaction, export its MVCC snapshot, and count `tables` within it."""
    dsn = conninfo or get_database_url().set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(dsn) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
        row = conn.execute("SELECT pg_export_snapshot()").fetchone()
        if row is None or not row[0]:
            raise ManifestError("PostgreSQL не вернул идентификатор снимка транзакции")
        yield str(row[0]), _count_tables(conn, tables)


def _inspect_library_file(
    key: str,
    p: Path,
    lib_root: Path,
    outside_msg: str,
) -> tuple[Path, str, str] | None:
    if not p.is_file():
        log.warning("backup: skipping missing local file %s (%s)", key, p)
        return None
    try:
        resolved = p.resolve()
        if not resolved.is_relative_to(lib_root):
            raise ManifestError(outside_msg)
        clean_rel = validate_not_secret_path(resolved.relative_to(lib_root).as_posix())
        st = resolved.stat()
    except FileNotFoundError:
        log.warning("backup: skipping missing local file %s (%s)", key, p)
        return None
    return resolved, clean_rel, f"{st.st_size}:{st.st_mtime_ns}"


async def collect_wanted_files(s: AsyncSession) -> dict[str, tuple[Path, str, str]]:
    """Return `key -> (abs_path, rel_posix_path, stamp)` for manual uploads and user-set covers."""
    lib_root = get_settings().library_dir.resolve()
    out: dict[str, tuple[Path, str, str]] = {}
    upload_rows = (await s.execute(select(TrackFile.uid, TrackFile.path).where(TrackFile.source == "upload"))).all()
    for uid, rel in upload_rows:
        p = library_abs(rel)
        key = f"upload:{uid}"
        if entry := _inspect_library_file(key, p, lib_root, f"Файл трека выходит за пределы библиотеки: {rel!r}"):
            out[key] = entry
    covered = select(LibraryEvent.entity_id).where(
        LibraryEvent.entity_type == "album",
        LibraryEvent.kind == "cover.changed",
    )
    for album in (await s.execute(select(Album).where(Album.id.in_(covered)))).scalars():
        p = library_abs(album.cover_path) if album.cover_path else library_abs(album_reldir(album)) / "cover.jpg"
        key = f"cover:{album.uid}"
        if entry := _inspect_library_file(key, p, lib_root, f"Обложка выходит за пределы библиотеки: {p}"):
            out[key] = entry
    return out


def build_config_blob() -> ManifestBlob | None:
    cfg_path = get_settings().config_file
    if not cfg_path.is_file():
        return None
    validate_not_secret_path("config.yaml")
    cfg_sha, cfg_size = sha256_file(cfg_path)
    return ManifestBlob(name="config.yaml", sha256=cfg_sha, size=cfg_size)


def build_file_entries(wanted_files: Sequence[tuple[str, Path, str]]) -> list[ManifestFileEntry]:
    entries: list[ManifestFileEntry] = []
    for key, abs_path, rel_path in sorted(wanted_files, key=lambda item: item[0]):
        if not abs_path.is_file():
            log.warning("backup: skipping missing local file %s (%s)", key, abs_path)
            continue
        clean_rel = validate_not_secret_path(rel_path)
        drive_name = validate_not_secret_path(key.replace(":", "-") + abs_path.suffix)
        try:
            f_sha, f_size = sha256_file(abs_path)
        except FileNotFoundError:
            log.warning("backup: skipping missing local file %s (%s)", key, abs_path)
            continue
        entries.append(
            ManifestFileEntry(
                key=key,
                rel_path=clean_rel,
                drive_name=drive_name,
                sha256=f_sha,
                size=f_size,
            )
        )
    return entries


def build_and_write_manifest(
    *,
    snapshot_id: str,
    day: str,
    kind: SnapshotKind,
    dump_path: Path,
    wanted_files: Sequence[tuple[str, Path, str]] = (),
    conninfo: str | None = None,
    table_counts: dict[str, int] | None = None,
    excluded_tables: Sequence[str] | None = None,
    dump_digest: tuple[str, int] | None = None,
    config_blob: ManifestBlob | None = None,
    config_resolved: bool = False,
    file_entries: list[ManifestFileEntry] | None = None,
) -> tuple[Path, BackupManifest]:
    """Build `BackupManifest` with SHA-256 digests and DB counts, and write it next to `dump_path`."""
    dump_sha, dump_size = dump_digest if dump_digest is not None else sha256_file(dump_path)
    cfg_blob = config_blob if config_resolved else build_config_blob()
    entries = file_entries if file_entries is not None else build_file_entries(wanted_files)
    tables = dict(table_counts) if table_counts is not None else query_table_counts(conninfo, CORE_TABLES)
    excluded = list(excluded_tables) if excluded_tables is not None else list(NOT_KEPT)

    manifest = BackupManifest(
        snapshot_id=snapshot_id,
        day=day,
        kind=kind,
        created_at=utcnow(),
        dump=ManifestBlob(name=dump_path.name, sha256=dump_sha, size=dump_size),
        config=cfg_blob,
        tables=tables,
        excluded_tables=excluded,
        files=entries,
    )
    dest = dump_path.parent / manifest_filename(snapshot_id)
    write_manifest(dest, manifest)
    if kind == "scheduled":
        write_manifest(dump_path.parent / "manifest.json", manifest)
    return dest, manifest
