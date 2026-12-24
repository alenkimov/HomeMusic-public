"""Automated tests for `BACKUP_STANDARD` (`BK-01..BK-09`): Drive OAuth, SHA-256 manifest, dry-run verify, and UI restore."""

from __future__ import annotations

import base64
import json
import re
from datetime import date, timedelta
from itertools import count

import httpx
import psycopg
import pytest
import respx
from sqlalchemy import select

from tests.support import filed_track
from tests.test_flow import drain_jobs
from tests.test_flow import env as env
from tests.test_flow import src_mp3 as src_mp3


class FakeDrive:
    """In-memory Google OAuth Device flow + Drive v3 API (`drive.file`)."""

    def __init__(self) -> None:
        self.files: dict[str, dict[str, object]] = {}
        self.ids = count(1)
        self.allowed = False
        self.sessions: dict[str, dict[str, object]] = {}
        self.uploads = 0
        self.revoked = False

    def add(self, name: str, parent: str | None, data: bytes = b"", mime: str = "") -> str:
        fid = f"f{next(self.ids)}"
        self.files[fid] = {
            "name": name,
            "parents": [parent or "root"],
            "mime": mime,
            "data": data,
            "created": f"2026-12-24T04:00:{len(self.files) % 60:02d}Z",
        }
        return fid

    def named(self, name: str) -> list[dict[str, object]]:
        return [f for f in self.files.values() if f["name"] == name]

    def children(self, parent: str) -> list[str]:
        return sorted(
            str(f["name"])
            for f in self.files.values()
            if isinstance(f["parents"], list) and parent in f["parents"]
        )

    def folder_id(self, name: str) -> str:
        return next(
            i
            for i, f in self.files.items()
            if f["name"] == name and str(f["mime"]).endswith("folder")
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        url, path = request.url, request.url.path
        if path == "/device/code":
            return httpx.Response(
                200,
                json={
                    "device_code": "dev-1",
                    "user_code": "ABCD-EFGH",
                    "verification_url": "https://www.google.com/device",
                    "interval": 5,
                    "expires_in": 1800,
                },
            )
        if path == "/token":
            if self.revoked:
                return httpx.Response(400, json={"error": "invalid_grant"})
            form = dict(httpx.QueryParams(request.content.decode()))
            if form.get("grant_type") == "refresh_token":
                return httpx.Response(200, json={"access_token": "acc", "expires_in": 3600})
            if not self.allowed:
                return httpx.Response(428, json={"error": "authorization_pending"})
            payload = json.dumps({"email": "me@gmail.com"}).encode()
            idt = "x." + base64.urlsafe_b64encode(payload).decode().rstrip("=") + ".y"
            return httpx.Response(200, json={"access_token": "acc", "refresh_token": "refresh-1", "id_token": idt})
        if path == "/revoke":
            return httpx.Response(200)
        if path == "/drive/v3/about":
            used = sum(len(f["data"]) for f in self.files.values() if isinstance(f["data"], bytes))
            return httpx.Response(
                200,
                json={
                    "user": {"emailAddress": "me@gmail.com"},
                    "storageQuota": {"usage": str(used), "limit": str(15 * 2**30)},
                },
            )
        if path == "/drive/v3/files" and request.method == "GET":
            q = url.params["q"]
            m_parent = re.search(r"'([^']+)' in parents", q)
            assert m_parent is not None
            parent = m_parent.group(1)
            name = m.group(1) if (m := re.search(r"name = '([^']+)'", q)) else None
            hits = [
                {
                    "id": i,
                    "name": f["name"],
                    "size": str(len(f["data"]) if isinstance(f["data"], bytes) else 0),
                    "createdTime": f["created"],
                }
                for i, f in self.files.items()
                if isinstance(f["parents"], list)
                and parent in f["parents"]
                and (name is None or f["name"] == name)
                and ("mimeType" not in q or str(f["mime"]).endswith("folder"))
            ]
            return httpx.Response(200, json={"files": hits})
        if path == "/drive/v3/files" and request.method == "POST":
            meta = json.loads(request.content)
            fid = self.add(meta["name"], (meta.get("parents") or [None])[0], mime=meta["mimeType"])
            return httpx.Response(200, json={"id": fid})
        if path == "/upload/drive/v3/files":
            meta = json.loads(request.content)
            sid = f"s{len(self.sessions)}"
            self.sessions[sid] = {"meta": meta, "data": b""}
            return httpx.Response(200, headers={"Location": f"https://www.googleapis.com/upload/session/{sid}"})
        if path.startswith("/upload/session/"):
            sess = self.sessions[path.rsplit("/", 1)[1]]
            prev = sess["data"]
            assert isinstance(prev, bytes)
            updated = prev + request.content
            sess["data"] = updated
            total = int(request.headers["Content-Range"].rsplit("/", 1)[1])
            if len(updated) < total:
                return httpx.Response(308)
            self.uploads += 1
            meta = sess["meta"]
            assert isinstance(meta, dict)
            fid = self.add(str(meta["name"]), str(meta["parents"][0]), updated)
            return httpx.Response(
                200,
                json={"id": fid, "name": meta["name"], "size": str(total), "createdTime": "2026-12-24T04:00:00Z"},
            )
        if path.startswith("/drive/v3/files/"):
            fid = path.rsplit("/", 1)[1]
            if request.method == "DELETE":
                return httpx.Response(204 if self.files.pop(fid, None) else 404)
            if fid not in self.files:
                return httpx.Response(404)
            raw = self.files[fid]["data"]
            assert isinstance(raw, bytes)
            return httpx.Response(200, content=raw)
        return httpx.Response(404)


@pytest.fixture
def gdrive(env, monkeypatch):
    from app.config import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "google_drive_client_id", "cid-from-env")
    monkeypatch.setattr(s, "google_drive_client_secret", "secret-from-env")
    fake = FakeDrive()
    (s.backups_dir / "hub").mkdir(parents=True, exist_ok=True)
    with respx.mock(assert_all_called=False) as mock:
        mock.route(host="navidrome.test").pass_through()
        for host in ("oauth2.googleapis.com", "www.googleapis.com"):
            mock.route(host=host).mock(side_effect=fake.handler)
        yield fake


async def _connect(c, fake: FakeDrive) -> dict[str, object]:
    r = await c.post("/api/backup/connect")
    assert r.status_code == 200 and r.json()["user_code"] == "ABCD-EFGH", r.text
    assert (await c.post("/api/backup/connect/poll")).json()["state"] == "pending"
    fake.allowed = True
    polled = (await c.post("/api/backup/connect/poll")).json()
    assert polled["state"] == "connected" and polled["backup"]["email"] == "me@gmail.com", polled
    return polled


async def _uploaded_track(name: str = "mine.mp3") -> tuple[int, str]:
    from app.db import session_scope
    from app.library.layout import library_abs

    p = library_abs(f"Me/{name}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"my own recording")
    async with session_scope() as s:
        t = filed_track(artist="Me", title="Mine", fingerprint="x", path=f"Me/{name}", source="upload")
        s.add(t)
        await s.flush()
        return t.id, t.files[0].uid


def test_seven_days_and_four_weeks_are_kept():
    from app.backup.service import keep

    days = [date(2026, 11, 26) - timedelta(days=i) for i in range(60)]
    kept = sorted(keep(days))
    assert kept[-7:] == days[:7][::-1]
    assert kept[:-7] == [date(2026, 10, 26), date(2026, 11, 2), date(2026, 11, 9), date(2026, 11, 16)]


async def test_without_a_client_in_env_the_page_says_so_and_accepts_ui_client_secret(env):
    """BK-05: In-UI `client_secret.json` onboarding encrypts credentials in local vault without `.env` edits."""
    from app.config import get_settings
    from app.db import session_scope
    from app.models.system import AppSetting

    c = env["client"]
    b = (await c.get("/api/backup")).json()
    assert (b["configured"], b["connected"], b["credentials_source"]) == (False, False, "none")
    assert (await c.post("/api/backup/connect")).status_code == 400

    # Reject service-account JSON with helpful Russian guidance
    bad_sa = await c.post("/api/backup/credentials", json={"client_secret_json": '{"type":"service_account"}'})
    assert bad_sa.status_code == 400 and "сервисного аккаунта" in bad_sa.json()["detail"]

    raw_secret = "GOCSPX-super-secret-oauth-value"
    raw_cid = "123456789012-abcdef9876.apps.googleusercontent.com"
    client_json = json.dumps({"installed": {"client_id": raw_cid, "client_secret": raw_secret}})
    saved = await c.post("/api/backup/credentials", json={"client_secret_json": client_json})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["configured"] is True
    assert body["credentials_source"] == "ui"
    assert body["masked_client_id"] == "123456…9876.apps.googleusercontent.com"

    vault_file = get_settings().data_dir / "vault" / "backup_drive.json"
    assert vault_file.is_file()
    vault_raw = vault_file.read_text(encoding="utf-8")
    assert raw_secret not in vault_raw and raw_cid not in vault_raw

    async with session_scope() as s:
        for row in (await s.execute(select(AppSetting))).scalars():
            assert raw_secret not in json.dumps(row.value_json)

    cleared = await c.delete("/api/backup/credentials")
    assert cleared.status_code == 200 and cleared.json()["configured"] is False


async def test_connected_the_database_manifest_and_own_files_go_to_drive_and_verify(gdrive, env):
    """BK-02 + BK-03 + BK-04: Dump + SHA-256 manifest upload once and pass automatic scratch-DB pg_restore."""
    from app.db import get_database_url, session_scope
    from app.models.system import BackupFile

    c = env["client"]
    _tid, uid = await _uploaded_track()
    await _connect(c, gdrive)
    await drain_jobs()
    b = (await c.get("/api/backup")).json()
    today = date.today().isoformat()

    assert b["last_ok"] and not b["error"] and not b["stale"] and b["files_count"] == 1, b
    assert b["verify_ok"] is True and b["last_verified_at"] and b["verified_id"] == today, b
    assert b["copies"][0]["id"] == today
    assert b["copies"][0]["locations"] == ["local", "drive"]
    assert len(b["copies"][0]["sha256"]) == 64
    assert b["copies"][0]["tables"]["tracks"] == 1

    root = gdrive.folder_id("HomeMusic backups")
    assert "database" in gdrive.children(root) and "files" in gdrive.children(root) and "manifest.json" in gdrive.children(root)
    assert gdrive.children(gdrive.folder_id("database")) == [f"hub-{today}.dump", f"manifest-{today}.json"]
    assert gdrive.children(gdrive.folder_id("files")) == [f"upload-{uid}.mp3"]
    assert gdrive.named(f"upload-{uid}.mp3")[0]["data"] == b"my own recording"
    async with session_scope() as s:
        assert [x.key for x in (await s.execute(select(BackupFile))).scalars()] == [f"upload:{uid}"]

    # Confirm scratch DB was dropped cleanly in `finally:`
    dsn = get_database_url().set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(dsn) as conn:
        leftover = conn.execute("SELECT datname FROM pg_database WHERE datname LIKE 'hm_verify_%'").fetchall()
    assert leftover == []

    # Re-running the same day replaces dump + manifest without re-uploading unchanged audio files
    sent = gdrive.uploads
    r = await c.post("/api/backup/run")
    assert r.status_code == 200 and r.json()["running"]
    await drain_jobs()
    assert gdrive.children(gdrive.folder_id("database")) == [f"hub-{today}.dump", f"manifest-{today}.json"]
    assert gdrive.uploads - sent <= 4  # dump, dated manifest, latest manifest.json (and optional config.yaml), NOT the mp3


async def test_old_copies_go_by_the_rule(gdrive, env):
    """BK-07: GFS retention keeps 7 daily + 4 weekly dumps and prunes stale manifests alongside dumps."""
    c = env["client"]
    await _connect(c, gdrive)
    await drain_jobs()
    db = gdrive.folder_id("database")
    for i in range(1, 40):
        d_iso = (date.today() - timedelta(days=i)).isoformat()
        gdrive.add(f"hub-{d_iso}.dump", db, b"old-dump")
        gdrive.add(f"manifest-{d_iso}.json", db, b"{}")
    await c.post("/api/backup/run")
    await drain_jobs()
    children = gdrive.children(db)
    dumps = [x for x in children if x.endswith(".dump")]
    manifests = [x for x in children if x.endswith(".json")]
    assert len(dumps) == 11
    assert len(manifests) == 11


async def test_a_revoked_access_is_said_and_not_retried(gdrive, env):
    c = env["client"]
    await _connect(c, gdrive)
    await drain_jobs()
    gdrive.revoked = True
    await c.post("/api/backup/run")
    await drain_jobs()
    b = (await c.get("/api/backup")).json()
    assert "отозван" in b["error"] and not b["running"]


async def test_bk01_hard_exclusion_of_secrets_sessions_codes_and_tokens(gdrive, env):
    """BK-01 & BK-09(a): `.env`, `HUB_SECRET_KEY`, OAuth tokens, sessions, and OTP codes never leak into backups."""
    from app.backup import drive, manifest
    from app.config import get_settings
    from app.db import session_scope
    from app.models.accounts import EmailCode
    from app.models.base import utcnow

    for forbidden in (
        ".env",
        ".env.production",
        "sub/.env.local",
        "client_secret.json",
        "cookies.txt",
        "oauth_tokens.json",
        "vault/backup_drive.json",
        "keys/private.key",
        "id_rsa",
    ):
        with pytest.raises(manifest.ManifestError):
            manifest.validate_not_secret_path(forbidden)

    # Normal music filenames containing words like "Secret" must remain allowed
    assert manifest.validate_not_secret_path("Madonna/Secret.mp3") == "Madonna/Secret.mp3"

    c = env["client"]
    oauth_secret = "GOCSPX-never-in-dump-secret-999"
    drive.save_client_credentials(
        json.dumps({"installed": {"client_id": "999-cid.apps.googleusercontent.com", "client_secret": oauth_secret}})
    )
    otp_marker = "otp_hmac_secret_marker_778899"
    async with session_scope() as s:
        s.add(
            EmailCode(
                email="friend@example.com",
                code_hash=otp_marker,
                expires_at=utcnow() + timedelta(minutes=15),
            )
        )

    await _connect(c, gdrive)
    await drain_jobs()

    today = date.today().isoformat()
    master_key = get_settings().hub_secret_key.encode("utf-8")
    dump_bytes = gdrive.named(f"hub-{today}.dump")[0]["data"]
    mf_bytes = gdrive.named(f"manifest-{today}.json")[0]["data"]
    assert isinstance(dump_bytes, bytes) and isinstance(mf_bytes, bytes)

    for payload in (dump_bytes, mf_bytes):
        assert master_key not in payload
        assert oauth_secret.encode("utf-8") not in payload
        assert b"refresh-1" not in payload
        assert otp_marker.encode("utf-8") not in payload


def test_bk03_path_traversal_and_zip_slip_rejected(tmp_path):
    """BK-03 & BK-09(c): Any traversal, backslash, drive-letter, or absolute path in manifest is blocked."""
    from app.backup import manifest
    from app.models.base import utcnow

    for unsafe in (
        "",
        "../evil.mp3",
        "Artist/../../.env",
        "/etc/passwd",
        "~root/x.mp3",
        "C:/Windows/system.ini",
        "Artist\\track.mp3",
        "Artist/bad\x00name.mp3",
    ):
        with pytest.raises(manifest.ManifestError):
            manifest.validate_safe_relpath(unsafe)

    bad_manifest = {
        "version": 1,
        "snapshot_id": "2026-12-24",
        "day": "2026-12-24",
        "kind": "scheduled",
        "created_at": utcnow().isoformat(),
        "dump": {"name": "hub-2026-12-24.dump", "sha256": "a" * 64, "size": 10},
        "tables": {},
        "excluded_tables": [],
        "files": [
            {
                "key": "upload:1",
                "rel_path": "../../outside.mp3",
                "drive_name": "upload-1.mp3",
                "sha256": "b" * 64,
                "size": 5,
            }
        ],
    }
    mf_file = tmp_path / "manifest-2026-12-24.json"
    mf_file.write_text(json.dumps(bad_manifest), encoding="utf-8")
    with pytest.raises(manifest.ManifestError):
        manifest.read_manifest(mf_file)


async def test_bk03_one_byte_tamper_fails_verification(gdrive, env):
    """BK-03 & BK-09(b): Flipping 1 byte in remote dump or uploaded file fails verification and flags stale."""
    c = env["client"]
    _tid, uid = await _uploaded_track()
    await _connect(c, gdrive)
    await drain_jobs()

    today = date.today().isoformat()
    ok_res = await c.post("/api/backup/verify", json={"snapshot_id": today, "prefer_remote": True})
    assert ok_res.status_code == 200 and ok_res.json()["result"]["ok"] is True

    # 1. Corrupt 1 byte in the remote PostgreSQL dump
    dump_entry = gdrive.named(f"hub-{today}.dump")[0]
    orig_dump = dump_entry["data"]
    assert isinstance(orig_dump, bytes)
    mid = len(orig_dump) // 2
    dump_entry["data"] = orig_dump[:mid] + bytes([orig_dump[mid] ^ 0xFF]) + orig_dump[mid + 1 :]

    bad_dump = await c.post("/api/backup/verify", json={"snapshot_id": today, "prefer_remote": True})
    assert bad_dump.status_code == 422 and "SHA-256" in bad_dump.json()["detail"]
    status_after_fail = (await c.get("/api/backup")).json()
    assert status_after_fail["verify_ok"] is False and status_after_fail["stale"] is True

    # Restore valid dump, then corrupt 1 byte in the uploaded mp3 file
    dump_entry["data"] = orig_dump
    file_entry = gdrive.named(f"upload-{uid}.mp3")[0]
    orig_file = file_entry["data"]
    assert isinstance(orig_file, bytes)
    file_entry["data"] = bytes([orig_file[0] ^ 0x01]) + orig_file[1:]

    bad_file = await c.post("/api/backup/verify", json={"snapshot_id": today, "prefer_remote": True})
    assert bad_file.status_code == 422 and "SHA-256" in bad_file.json()["detail"]


async def test_bk06_safe_ui_restore_precheck_pre_restore_snapshot_and_rollback(gdrive, env):
    """BK-06 & BK-09(d): UI restore aborts on corrupt copy, creates `pre-restore` snapshot, and supports rollback."""
    from app.config import get_settings
    from app.db import session_scope
    from app.library.layout import library_abs
    from app.models.downloads import DownloadItem
    from app.models.library import Track

    c = env["client"]
    mine_id, _uid = await _uploaded_track()
    async with session_scope() as s:
        dl_track = filed_track(
            artist="Кино",
            title="Группа крови",
            fingerprint="x2",
            path="Кино/x.mp3",
            source="hitmoz",
            catalog={"ref": "dz:1", "source": "dz", "id": "1", "title": "Группа крови", "artist": "Кино"},
        )
        s.add(dl_track)
        await s.flush()
        downloaded_id = dl_track.id

    await _connect(c, gdrive)
    await drain_jobs()
    today = date.today().isoformat()

    # Mutate live state after the backup: add a new track and delete local files
    async with session_scope() as s:
        later = filed_track(artist="Later", title="Added After Backup", fingerprint="y", path="Later/y.mp3", source="upload")
        s.add(later)
        await s.flush()
    library_abs("Me/mine.mp3").unlink()

    # Remove local daily dump so UI restore pulls & verifies from Google Drive, then tamper 1 byte to prove abort
    local_hub_dir = get_settings().backups_dir / "hub"
    (local_hub_dir / f"hub-{today}.dump").unlink(missing_ok=True)

    dump_entry = gdrive.named(f"hub-{today}.dump")[0]
    orig_dump = dump_entry["data"]
    assert isinstance(orig_dump, bytes)
    dump_entry["data"] = orig_dump[:-1] + bytes([orig_dump[-1] ^ 0xFF])

    aborted = await c.post(
        "/api/backup/restore",
        json={
            "snapshot_id": today,
            "restore_db": True,
            "restore_files": True,
            "restore_config": False,
            "confirm": "ВОССТАНОВИТЬ",
        },
    )
    assert aborted.status_code == 422
    async with session_scope() as s:
        titles = set((await s.execute(select(Track.title))).scalars())
    assert "Added After Backup" in titles  # live DB was NOT wiped when verification failed!

    # Fix remote dump and execute real UI restore
    dump_entry["data"] = orig_dump
    restored = await c.post(
        "/api/backup/restore",
        json={
            "snapshot_id": today,
            "restore_db": True,
            "restore_files": True,
            "restore_config": False,
            "confirm": "ВОССТАНОВИТЬ",
        },
    )
    assert restored.status_code == 200, restored.text
    out = restored.json()
    pre_id = out["pre_restore_id"]
    assert pre_id.startswith("pre-restore-")
    assert out["files_restored"] == 1
    assert out["tracks_queued"] == 1
    assert out["reauth_required"] is False
    assert any(cp["id"] == pre_id and cp["kind"] == "pre_restore" for cp in out["backup"]["copies"])

    # Uploaded file was restored byte-for-byte, downloaded track was queued, and post-backup track is gone
    assert library_abs("Me/mine.mp3").read_bytes() == b"my own recording"
    async with session_scope() as s:
        track_ids = set((await s.execute(select(Track.id))).scalars())
        items = (await s.execute(select(DownloadItem))).scalars().all()
    assert track_ids == {mine_id, downloaded_id}
    assert len(items) == 1 and items[0].query_json["meta"]["track_id"] == downloaded_id

    # Admin session stays alive and can roll back FROM the `pre-restore` safety snapshot!
    rolled_back = await c.post(
        "/api/backup/restore",
        json={
            "snapshot_id": pre_id,
            "restore_db": True,
            "restore_files": False,
            "restore_config": False,
            "confirm": "ВОССТАНОВИТЬ",
        },
    )
    assert rolled_back.status_code == 200, rolled_back.text
    async with session_scope() as s:
        titles_after_rollback = set((await s.execute(select(Track.title))).scalars())
    assert "Added After Backup" in titles_after_rollback
