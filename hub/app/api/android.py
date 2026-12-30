"""Android companion APK distribution (`/api/android/latest`, `/api/android/apk`) and App Links (`/.well-known/assetlinks.json`)."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from app.config import get_settings
from app.native_releases import file_exists, meta_str, probe_release, read_lines, resolve_version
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


async def _cert_fingerprints() -> list[str]:
    raw: list[str] = []
    env_val = get_settings().android_app_sha256.strip()
    if env_val:
        raw.extend(part.strip() for part in env_val.split(",") if part.strip())
    sha_file = _android_dir() / "sha256.txt"
    try:
        for line in await read_lines(sha_file):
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
    (apk_probe,), meta = await probe_release(_android_dir(), apk)
    if not apk_probe.exists:
        return AndroidLatestOut(available=False, package_id=s.android_app_package)
    version_name, version_code = resolve_version(meta)
    return AndroidLatestOut(
        available=True,
        package_id=s.android_app_package,
        version_name=version_name,
        version_code=version_code,
        size_bytes=apk_probe.size_bytes,
        sha256=meta_str(meta, "sha256"),
        download_url="/api/android/apk",
    )


@router.api_route("/api/android/apk", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/api/android/HomeMusic.apk", methods=["GET", "HEAD"], include_in_schema=False)
async def download_apk():
    apk = _apk_path()
    if not await file_exists(apk):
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
    fingerprints = await _cert_fingerprints()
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
