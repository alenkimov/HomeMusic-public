"""Safe UI and CLI restore from local or Google Drive snapshots (`BK-06`).

Before mutating live state, `restore_from_ui`:
1. Verifies the target snapshot (`BK-03`: path-traversal & secret guard, SHA-256 checksums, scratch-DB `pg_restore`).
2. Creates an automatic local `pre-restore` safety snapshot (`hub-pre-restore-YYYYMMDD-HHMMSS.dump` + `manifest`).
3. Restores the selected components (PostgreSQL schema, manual uploads/covers, `config.yaml`) atomically.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import subprocess
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db as hub_db
from app import relay
from app.backup import drive, manifest, service, verify
from app.catalog.models import CatalogTrack
from app.config import get_settings
from app.db import get_database_url, session_scope
from app.errors import ExternalError
from app.jobs.download_meta import meta_from_catalog
from app.jobs.queue import PRIORITY_IMPORT, enqueue, handler, notify
from app.library import files as library_files
from app.library.importer import album_reldir
from app.library.layout import library_abs
from app.library.navidrome import NavidromeAdmin, NavidromeUserExists
from app.models.accounts import ND_USERNAME_KEY, Session, User, nd_username_key
from app.models.base import utcnow
from app.models.downloads import DownloadBatch, DownloadItem
from app.models.library import Album, Track, TrackFile
from app.models.system import BackupFile, Job
from app.permissions import effective_role
from app.providers.base import TrackQuery
from app.security import decrypt, encrypt

log = logging.getLogger(__name__)

ACCOUNTS_JOB = "restore_accounts"


class RestoreError(ExternalError):
    """Raised when a restore request is invalid or fails pre-flight safety checks."""


class RestoreOutcome(BaseModel):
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


@relay.on("db.pool_reset")
def _on_pool_reset(_msg: dict[str, object]) -> None:
    if hub_db._engine is not None:
        hub_db._engine.sync_engine.dispose(close=False)


def say(text: str) -> None:
    print(text, flush=True)


async def sign_in() -> str:
    """Interactive Device OAuth sign-in used by `python -m app.backup restore` on a new host."""
    code = await drive.device_start()
    say(
        f"\nОткройте {code.url} и введите код:  {code.user_code}\n"
        "Войдите в тот Google-аккаунт, куда сохранялись копии, и разрешите доступ.\n"
    )
    waited = 0
    while waited < code.expires_in:
        await asyncio.sleep(code.interval)
        waited += code.interval
        grant = await drive.device_poll(code.device_code)
        if grant is not None:
            say(f"Вход выполнен: {grant.email or 'аккаунт Google'}")
            return grant.refresh_token
    raise drive.DriveError("Код устарел — запустите восстановление заново")


async def find_copies(d: drive.Drive) -> tuple[str, list[drive.DriveFile]]:
    """Locate `HomeMusic backups/database` on Google Drive and return scheduled dumps newest-first."""
    root = await d.find_folder(service.ROOT, None)
    if root is None:
        raise drive.DriveError(f"На этом Google Drive нет папки «{service.ROOT}» с копиями HomeMusic")
    db = await d.find_folder(service.DB_FOLDER, root)
    dumps = [f for f in (await d.list(db)) if service._dump_day(f.name) is not None] if db else []
    if not dumps:
        raise drive.DriveError("В папке копий нет ни одной копии базы")
    return root, sorted(dumps, key=lambda f: f.name, reverse=True)


def load_dump(path: Path) -> None:
    """Wipe `public` schema, restore custom PostgreSQL dump, and run Alembic migrations to head."""
    database = get_database_url().set(drivername="postgresql")
    target = database._replace(password=None).render_as_string()
    env = os.environ | {"PGPASSWORD": database.password or ""}
    subprocess.run(
        ["psql", f"--dbname={target}", "-v", "ON_ERROR_STOP=1", "-c", "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"],
        env=env,
        check=True,
        timeout=600,
        capture_output=True,
    )
    subprocess.run(
        ["pg_restore", "--no-owner", "--no-privileges", "--exit-on-error", f"--dbname={target}", str(path)],
        env=env,
        check=True,
        timeout=3600,
        capture_output=True,
    )
    hub_db.run_migrations()


def _safe_library_dest(rel_path: str) -> Path:
    clean = manifest.validate_not_secret_path(rel_path)
    lib_root = get_settings().library_dir.resolve()
    dest = (lib_root / clean).resolve()
    if not dest.is_relative_to(lib_root):
        raise RestoreError(f"Путь файла выходит за пределы библиотеки: {rel_path!r}")
    return dest


async def put_back_files(s: AsyncSession, d: drive.Drive) -> tuple[int, int]:
    """Download missing manual uploads and user-set covers from Google Drive into `library_dir`."""
    lib_root = get_settings().library_dir.resolve()
    done = missing = 0
    for b in (await s.execute(select(BackupFile))).scalars().all():
        kind, _, uid = b.key.partition(":")
        dest: Path | None = None
        if kind == "upload":
            rel = await s.scalar(select(TrackFile.path).where(TrackFile.uid == uid))
            if rel:
                dest = _safe_library_dest(rel)
        elif kind == "cover":
            album = await s.scalar(select(Album).where(Album.uid == uid))
            if album is not None:
                raw_dest = (
                    library_abs(album.cover_path)
                    if album.cover_path
                    else library_abs(album_reldir(album)) / "cover.jpg"
                ).resolve()
                if not raw_dest.is_relative_to(lib_root):
                    raise RestoreError(f"Путь обложки выходит за пределы библиотеки: {raw_dest}")
                manifest.validate_not_secret_path(raw_dest.relative_to(lib_root).as_posix())
                dest = raw_dest
        if dest is None or dest.is_file():
            continue
        try:
            await d.download(b.drive_id, dest)
            done += 1
        except drive.DriveError as e:
            log.warning("restore: %s not on the Drive: %s", b.key, e)
            missing += 1
    return done, missing


async def queue_missing(s: AsyncSession) -> int:
    """Drop DB file pointers missing on disk and enqueue background downloads for re-downloadable tracks."""
    admin = await s.scalar(select(User.id).where(User.is_admin).order_by(User.id).limit(1))
    gone: dict[int, int | None] = {}
    for f in (await s.execute(select(TrackFile))).scalars().all():
        if not library_abs(f.path).is_file():
            gone.setdefault(f.track_id, f.added_by)
            await library_files.lost(s, f)
    await s.flush()
    left = (
        set((await s.execute(select(TrackFile.track_id).where(TrackFile.track_id.in_(list(gone))))).scalars())
        if gone
        else set()
    )
    by_user: dict[int, list[Track]] = defaultdict(list)
    for t in (await s.execute(select(Track).where(Track.id.in_([i for i in gone if i not in left])))).scalars():
        who = gone[t.id] or t.created_by or admin
        if who is not None:
            by_user[who].append(t)
    n = 0
    for user_id, tracks in by_user.items():
        batch = DownloadBatch(user_id=user_id, origin="hub", title="Восстановление из резервной копии")
        s.add(batch)
        await s.flush()
        for t in tracks:
            q = TrackQuery(
                artist=t.artist,
                title=t.title,
                album=t.album,
                duration_s=t.duration_s,
                isrc=t.isrc,
                explicit=t.explicit,
            )
            item = DownloadItem(
                batch_id=batch.id,
                user_id=user_id,
                query_json={"query": q.model_dump(), "meta": _meta(t)},
            )
            s.add(item)
            await s.flush()
            await enqueue(s, "download_item", {"item_id": item.id}, priority=PRIORITY_IMPORT)
            n += 1
    return n


def _meta(t: Track) -> dict[str, object]:
    meta: dict[str, object] = {}
    if t.catalog:
        try:
            meta = dict(meta_from_catalog(CatalogTrack.model_validate(t.catalog)))
        except ValueError:
            meta = {}
    return {**meta, "track_id": t.id}


@handler(ACCOUNTS_JOB)
async def handle_accounts(job: Job) -> None:
    """Re-create listeners' Navidrome accounts after a database restore."""
    _ = job
    async with session_scope() as s:
        users = [(u.nd_username, u.nd_password_enc) for u in (await s.execute(select(User))).scalars()]
    made = failed = 0
    async with NavidromeAdmin() as nd:
        for name, enc in users:
            if name == get_settings().navidrome_admin_user:
                continue
            try:
                password = decrypt(enc)
            except (RuntimeError, ValueError):
                log.warning("restore: password of %s cannot be decrypted — check HUB_SECRET_KEY", name)
                failed += 1
                continue
            with contextlib.suppress(NavidromeUserExists):
                await nd.create_user(name, password)
                made += 1
    log.info("restore: %s Navidrome accounts created, %s failed", made, failed)


async def _stage_and_verify_target(
    snapshot_id: str,
    tmp_dir: Path,
    *,
    need_files: bool,
    need_config: bool,
) -> tuple[Path, manifest.BackupManifest, Path | None, dict[str, Path], verify.VerifyResult, int]:
    """Stage `dump`, `manifest`, and requested files/config into `tmp_dir` and run full `BK-03` verification."""
    local_hit = verify.find_local_dump(snapshot_id)
    token = drive.vault_refresh_token()
    can_drive = bool(token and drive.configured() and not snapshot_id.startswith("pre-restore-"))

    dump_staged = tmp_dir / manifest.dump_filename(snapshot_id)
    mf_staged = tmp_dir / manifest.manifest_filename(snapshot_id)
    source: verify.VerifySource = "local"

    if local_hit is not None:
        _sid, local_dump = local_hit
        local_mf = local_dump.parent / manifest.manifest_filename(snapshot_id)
        if not local_mf.is_file():
            raise verify.BackupVerifyError(f"Для локальной копии {snapshot_id} нет manifest.json")
        dump_staged = local_dump
        mf_staged = local_mf
        source = "local"
    elif can_drive and token is not None:
        source = "drive"
        async with drive.Drive(token) as d:
            root_id = await d.find_folder(service.ROOT, None)
            db_id = await d.find_folder(service.DB_FOLDER, root_id) if root_id else None
            if not root_id or not db_id:
                raise RestoreError("На Google Диске не найдена папка резервных копий HomeMusic")
            db_items = {item.name: item for item in await d.list(db_id)}
            r_dump = db_items.get(manifest.dump_filename(snapshot_id))
            r_mf = db_items.get(manifest.manifest_filename(snapshot_id))
            if r_dump is None:
                raise RestoreError(f"Копия {snapshot_id} не найдена ни на сервере, ни на Google Диске")
            if r_mf is None:
                raise verify.BackupVerifyError(
                    f"Для копии {snapshot_id} на Google Диске нет manifest.json — восстановление отклонено"
                )
            await d.download(r_mf.id, mf_staged)
            await d.download(r_dump.id, dump_staged)
    else:
        raise RestoreError(f"Резервная копия {snapshot_id} не найдена")

    try:
        mf = manifest.read_manifest(mf_staged)
    except manifest.ManifestError as e:
        raise verify.BackupVerifyError(str(e)) from e

    staged_cfg: Path | None = None
    cfg_digest: tuple[str, int] | None = None
    if mf.config is not None and need_config:
        if can_drive and token is not None:
            async with drive.Drive(token) as d:
                root_id = await d.find_folder(service.ROOT, None)
                tops = {item.name: item for item in (await d.list(root_id) if root_id else [])}
                if r_cfg := tops.get("config.yaml"):
                    staged_cfg = tmp_dir / "config.yaml"
                    await d.download(r_cfg.id, staged_cfg)
                    cfg_digest = await asyncio.to_thread(manifest.sha256_file, staged_cfg)
        if staged_cfg is None and get_settings().config_file.is_file():
            staged_cfg = get_settings().config_file
            cfg_digest = await asyncio.to_thread(manifest.sha256_file, staged_cfg)
        if staged_cfg is None:
            raise verify.BackupVerifyError("В резервной копии не найден файл config.yaml для восстановления")

    staged_files: dict[str, Path] = {}
    file_digests: dict[str, tuple[str, int]] = {}
    missing_files = 0
    if mf.files:
        remote_map: dict[str, drive.DriveFile] = {}
        if can_drive and token is not None:
            async with drive.Drive(token) as d:
                root_id = await d.find_folder(service.ROOT, None)
                files_id = await d.find_folder(service.FILES_FOLDER, root_id) if root_id else None
                if files_id:
                    remote_map = {item.name: item for item in await d.list(files_id)}

                for entry in mf.files:
                    local_dest = _safe_library_dest(entry.rel_path)
                    if local_dest.is_file():
                        dig = await asyncio.to_thread(manifest.sha256_file, local_dest)
                        if dig == (entry.sha256, entry.size):
                            file_digests[entry.key] = dig
                            continue
                    rf = remote_map.get(entry.drive_name)
                    if rf is not None:
                        if need_files:
                            dl_dest = tmp_dir / "files" / entry.drive_name
                            await d.download(rf.id, dl_dest)
                            staged_files[entry.rel_path] = dl_dest
                            file_digests[entry.key] = await asyncio.to_thread(manifest.sha256_file, dl_dest)
                        else:
                            file_digests[entry.key] = await d.digest(rf.id)
                    elif not need_files:
                        missing_files += 1
        else:
            for entry in mf.files:
                local_dest = _safe_library_dest(entry.rel_path)
                if local_dest.is_file():
                    file_digests[entry.key] = await asyncio.to_thread(manifest.sha256_file, local_dest)
                elif not need_files:
                    missing_files += 1

    mf_for_verify = mf_staged
    if not need_files and missing_files > 0:
        trimmed = mf.model_copy(update={"files": [e for e in mf.files if e.key in file_digests]})
        mf_for_verify = tmp_dir / "manifest-db-only.json"
        await asyncio.to_thread(manifest.write_manifest, mf_for_verify, trimmed)

    v_res = await asyncio.to_thread(
        verify.verify_staged_files,
        manifest_path=mf_for_verify,
        dump_path=dump_staged,
        source=source,
        config_digest=cfg_digest,
        file_digests=file_digests,
    )
    return dump_staged, mf, staged_cfg, staged_files, v_res, missing_files


async def restore_from_ui(
    *,
    snapshot_id: str,
    restore_db: bool = True,
    restore_files: bool = True,
    restore_config: bool = False,
    admin_username: str | None = None,
    admin_session_hash: str | None = None,
) -> RestoreOutcome:
    """Verify snapshot (`BK-03`), create local `pre-restore` snapshot (`BK-06`), and restore selected components."""
    if not (restore_db or restore_files or restore_config):
        raise RestoreError("Выберите хотя бы один компонент для восстановления")

    async with session_scope() as s:
        if await service.running(s):
            raise RestoreError("Дождитесь завершения текущего резервного копирования")
        prior_state = await service.load_state(s)

    staging_root = get_settings().staging_dir / "restore"
    staging_root.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(dir=staging_root, prefix="ui-restore-") as tmp_str:
        tmp_dir = Path(tmp_str)
        try:
            dump_path, _mf, staged_cfg, staged_files, v_res, missing_files = await _stage_and_verify_target(
                snapshot_id,
                tmp_dir,
                need_files=restore_files,
                need_config=restore_config,
            )
        except verify.BackupVerifyError as e:
            async with session_scope() as s:
                st = await service.load_state(s)
                service._record_verification(
                    st,
                    snapshot_id=snapshot_id,
                    ok=False,
                    source="local",
                    error=str(e),
                )
                await service.save_state(s, st)
            raise

        _pre_path, pre_mf = await service.create_local_snapshot(kind="pre_restore")
        pre_restore_id = pre_mf.snapshot_id
        service._record_verification(
            prior_state,
            snapshot_id=snapshot_id,
            ok=True,
            source=v_res.source,
            sha256=v_res.sha256,
        )

        reauth_required = False
        tracks_queued = 0

        if restore_db:
            relay.send("db.pool_reset")
            if hub_db._engine is not None:
                hub_db._engine.sync_engine.dispose(close=False)
            try:
                await asyncio.to_thread(load_dump, dump_path)
            except subprocess.CalledProcessError as e:
                stderr = (e.stderr or b"").decode("utf-8", errors="replace").strip()
                raise RestoreError(f"База данных не восстановилась: {stderr[-400:]}") from e
            if hub_db._engine is not None:
                hub_db._engine.sync_engine.dispose(close=False)
            relay.send("db.pool_reset")

            async with session_scope() as s:
                await service.save_state(s, prior_state)
                await s.execute(delete(Job).where(Job.kind == service.JOB))
                if admin_username and admin_session_hash:
                    restored_admin = await s.scalar(
                        select(User).where(ND_USERNAME_KEY == nd_username_key(admin_username))
                    )
                    if restored_admin is not None and effective_role(restored_admin) == "admin":
                        s.add(
                            Session(
                                id=admin_session_hash,
                                user_id=restored_admin.id,
                                expires_at=utcnow() + timedelta(days=get_settings().session_days),
                            )
                        )
                    else:
                        reauth_required = True
                else:
                    reauth_required = True
        else:
            async with session_scope() as s:
                await service.save_state(s, prior_state)

        files_restored = 0
        if restore_files:
            for rel_path, staged_file in staged_files.items():
                dest = _safe_library_dest(rel_path)
                payload = await asyncio.to_thread(staged_file.read_bytes)
                await asyncio.to_thread(manifest.atomic_write_bytes, dest, payload)
                files_restored += 1

        config_restored = False
        config_note: str | None = None
        if restore_config and staged_cfg is not None:
            cfg_bytes = await asyncio.to_thread(staged_cfg.read_bytes)
            live_cfg = get_settings().config_file
            if service._config_is_writable() and staged_cfg.resolve() != live_cfg.resolve():
                await asyncio.to_thread(manifest.atomic_write_bytes, live_cfg, cfg_bytes)
                config_restored = True
            elif service._config_is_writable() and staged_cfg.resolve() == live_cfg.resolve():
                config_restored = True
            else:
                fallback_cfg = get_settings().backups_dir / "hub" / f"config-restored-{snapshot_id}.yaml"
                await asyncio.to_thread(manifest.atomic_write_bytes, fallback_cfg, cfg_bytes)
                config_restored = True
                config_note = (
                    f"В контейнере config.yaml подключён только для чтения — копия сохранена в {fallback_cfg.name}"
                )

        if restore_db:
            async with session_scope() as s:
                tracks_queued = await queue_missing(s)
                await enqueue(s, ACCOUNTS_JOB, {})
            notify()

        return RestoreOutcome(
            ok=True,
            snapshot_id=snapshot_id,
            pre_restore_id=pre_restore_id,
            restored_db=restore_db,
            files_restored=files_restored,
            files_missing=missing_files,
            tracks_queued=tracks_queued,
            config_restored=config_restored,
            config_note=config_note,
            reauth_required=reauth_required,
        )


async def restore(day: str | None = None, *, yes: bool = False) -> None:
    """CLI disaster-recovery entrypoint (`python -m app.backup restore`)."""
    if not drive.configured():
        raise SystemExit(
            "В .env нет GOOGLE_DRIVE_CLIENT_ID и GOOGLE_DRIVE_CLIENT_SECRET — "
            "перенесите .env со старого сервера (README, «Резервные копии»)"
        )
    token = await sign_in()
    staging = get_settings().staging_dir / "restore"
    staging.mkdir(parents=True, exist_ok=True)
    async with drive.Drive(token) as d:
        root, dumps = await find_copies(d)
        days_list = [d_val for f in dumps if (d_val := service._dump_day(f.name)) is not None]
        say("Копии базы: " + ", ".join(d_val.strftime("%d.%m.%Y") for d_val in days_list))
        chosen = dumps[0]
        if day:
            wanted = date.fromisoformat(day)
            picked = next((f for f in dumps if service._dump_day(f.name) == wanted), None)
            if picked is None:
                raise SystemExit(f"Копии за {wanted:%d.%m.%Y} нет")
            chosen = picked
        when = service._dump_day(chosen.name)
        if when is None:
            raise SystemExit("Некорректное имя файла дампа")
        if not yes:
            answer = await asyncio.to_thread(
                input,
                f"\nВосстановить копию за {when:%d.%m.%Y}? Всё, что сейчас в базе этого сервера, "
                "будет заменено. Введите «да»: ",
            )
            if answer.strip().lower() not in ("да", "yes", "y"):
                raise SystemExit("Отменено")
        say(f"Скачиваю копию за {when:%d.%m.%Y} ({chosen.size / 1e6:.1f} МБ)…")
        dump = staging / chosen.name
        await d.download(chosen.id, dump)

        db_folder = await d.find_folder(service.DB_FOLDER, root)
        if db_folder:
            db_items = {item.name: item for item in await d.list(db_folder)}
            if mf_remote := db_items.get(manifest.manifest_filename(when.isoformat())):
                say("Проверяю контрольную сумму SHA-256 и целостность дампа (dry-run)…")
                mf_local = staging / mf_remote.name
                await d.download(mf_remote.id, mf_local)
                try:
                    mf = manifest.read_manifest(mf_local)
                    trimmed = mf.model_copy(update={"files": [], "config": None})
                    mf_db = staging / "manifest-cli-verify.json"
                    manifest.write_manifest(mf_db, trimmed)
                    await asyncio.to_thread(
                        verify.verify_staged_files,
                        manifest_path=mf_db,
                        dump_path=dump,
                        source="drive",
                    )
                except (manifest.ManifestError, verify.BackupVerifyError) as e:
                    dump.unlink(missing_ok=True)
                    raise SystemExit(f"Проверка копии провалилась — восстановление отменено: {e}") from e
                finally:
                    mf_local.unlink(missing_ok=True)
                    (staging / "manifest-cli-verify.json").unlink(missing_ok=True)

        say("Восстанавливаю базу…")
        try:
            await asyncio.to_thread(load_dump, dump)
        except subprocess.CalledProcessError as e:
            raise SystemExit(f"База не восстановилась: {(e.stderr or b'').decode(errors='replace')[-800:]}") from e
        hub_db.init_engine()
        say("Возвращаю загруженные файлы и обложки…")
        async with session_scope() as s:
            done, missing = await put_back_files(s, d)
        say(f"  возвращено: {done}" + (f", не нашлось на Drive: {missing}" if missing else ""))

    vault = drive.read_vault()
    vault.refresh_token_enc = encrypt(token)
    vault.root_id = None
    vault.db_id = None
    vault.files_id = None
    drive.save_vault(vault)

    async with session_scope() as s:
        queued = await queue_missing(s)
        await enqueue(s, ACCOUNTS_JOB, {})
        await s.execute(delete(Job).where(Job.kind == service.JOB))
        st = await service.load_state(s)
        st.error = None
        await service.save_state(s, st)
    dump.unlink(missing_ok=True)
    say(f"Поставлено на скачивание заново: {queued} треков. Они скачаются в фоне после запуска Хаба.")
    say("Готово. Запустите Хаб; всем пользователям нужно будет войти заново.")


def main(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="python -m app.backup", description="Резервные копии HomeMusic в Google Drive")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("restore", help="восстановить сервер из копии")
    r.add_argument("--day", help="дата копии, ГГГГ-ММ-ДД (по умолчанию — последняя)")
    r.add_argument("--yes", action="store_true", help="не спрашивать подтверждение")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    try:
        asyncio.run(restore(args.day, yes=args.yes))
    except drive.DriveError as e:
        raise SystemExit(str(e)) from e
