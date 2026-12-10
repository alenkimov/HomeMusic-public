"""Android companion APK distribution (`/api/android/latest`, `/api/android/apk`) and App Links (`/.well-known/assetlinks.json`)."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from app.config import get_settings
from app.schema import Schema

log = logging.getLogger(__name__)
router = APIRouter(tags=["android"])
well_known_router = APIRouter(include_in_schema=False)

_SHA256_RE = re.compile(r"^(?:[0-9A-F]{2}:){31}[0-9A-F]{2}$")


class AndroidLatestOut(Schema):
    available: bool
    package_id: str
    version_name: str | None = None
    version_code: int = 0
    size_bytes: int | None = None
    sha256: str | None = None
    download_url: str | None = None


def _android_dir() -> Path:
    return get_settings().data_dir / "android"


def _apk_path() -> Path:
    return _android_dir() / "HomeMusic.apk"


def _read_meta() -> dict[str, object]:
    meta_file = _android_dir() / "meta.json"
    if not meta_file.is_file():
        return {}
    try:
        parsed = json.loads(meta_file.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, ValueError):
        return {}


def _cert_fingerprints() -> list[str]:
    raw: list[str] = []
    env_val = get_settings().android_app_sha256.strip()
    if env_val:
        raw.extend(part.strip() for part in env_val.split(",") if part.strip())
    sha_file = _android_dir() / "sha256.txt"
    if sha_file.is_file():
        try:
            for line in sha_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    raw.append(line)
        except OSError as exc:
            log.warning("android: failed to read %s: %s", sha_file, exc)
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        norm = item.upper()
        if _SHA256_RE.match(norm) and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


@router.get("/api/android/latest", response_model=AndroidLatestOut)
async def latest():
    s = get_settings()
    apk = _apk_path()
    if not apk.is_file():
        return AndroidLatestOut(available=False, package_id=s.android_app_package)
    meta = _read_meta()
    raw_code = meta.get("version_code")
    version_code = raw_code if isinstance(raw_code, int) else 1
    raw_name = meta.get("version_name")
    version_name = str(raw_name) if isinstance(raw_name, str) and raw_name else None
    raw_sha = meta.get("sha256")
    sha256 = str(raw_sha) if isinstance(raw_sha, str) and raw_sha else None
    try:
        size_bytes = apk.stat().st_size
    except OSError:
        size_bytes = None
    return AndroidLatestOut(
        available=True,
        package_id=s.android_app_package,
        version_name=version_name,
        version_code=version_code,
        size_bytes=size_bytes,
        sha256=sha256,
        download_url="/api/android/apk",
    )


@router.get("/api/android/apk", include_in_schema=False)
async def download_apk():
    apk = _apk_path()
    if not apk.is_file():
        raise HTTPException(404, "APK-файл ещё не собран")
    return FileResponse(
        apk,
        media_type="application/vnd.android.package-archive",
        filename="HomeMusic.apk",
        headers={"Cache-Control": "no-cache"},
    )


@well_known_router.get("/.well-known/assetlinks.json")
async def assetlinks():
    s = get_settings()
    fingerprints = _cert_fingerprints()
    payload = [
        {
            "relation": ["delegate_permission/common.handle_all_urls"],
            "target": {
                "namespace": "android_app",
                "package_name": s.android_app_package,
                "sha256_cert_fingerprints": fingerprints,
            },
        }
    ] if fingerprints else []
    return JSONResponse(payload, headers={"Cache-Control": "public, max-age=3600"})
