"""Windows Desktop companion app distribution (`/api/windows/latest`, `/api/windows/exe`, `/api/windows/portable`)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app import version as hub_version
from app.config import get_settings
from app.schema import Schema

router = APIRouter(tags=["windows"])
_VER_RE = re.compile(r"^(\d{4})\.(\d{1,2})\.(\d+)$")


class WindowsLatestOut(Schema):
    available: bool
    version_name: str | None = None
    version_code: int = 0
    size_bytes: int | None = None
    sha256: str | None = None
    download_url: str | None = None
    portable_url: str | None = None
    portable_size_bytes: int | None = None
    portable_sha256: str | None = None


def _version_code_from_name(vname: str) -> int:
    m = _VER_RE.match(vname.strip())
    if not m:
        return 1
    return int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3))


def _win_dir() -> Path:
    return get_settings().data_dir / "windows"


def _setup_path() -> Path:
    return _win_dir() / "HomeMusic-Setup.exe"


def _portable_path() -> Path:
    return _win_dir() / "HomeMusic-Portable.exe"


def _read_meta() -> dict[str, object]:
    meta_file = _win_dir() / "meta.json"
    if not meta_file.is_file():
        return {}
    try:
        parsed = json.loads(meta_file.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, ValueError):
        return {}


@router.get("/api/windows/latest", response_model=WindowsLatestOut)
async def latest() -> WindowsLatestOut:
    setup = _setup_path()
    portable = _portable_path()
    primary = setup if setup.is_file() else (portable if portable.is_file() else None)
    if primary is None:
        return WindowsLatestOut(available=False)

    cur_ver = hub_version.version()
    cur_code = _version_code_from_name(cur_ver)
    meta = _read_meta()
    raw_code = meta.get("version_code")
    v_code = raw_code if isinstance(raw_code, int) else cur_code
    raw_name = meta.get("version_name")
    v_name = str(raw_name) if isinstance(raw_name, str) and raw_name else cur_ver
    raw_sha = meta.get("sha256")
    sha256 = str(raw_sha) if isinstance(raw_sha, str) and raw_sha else None
    raw_port_sha = meta.get("portable_sha256")
    portable_sha256 = str(raw_port_sha) if isinstance(raw_port_sha, str) and raw_port_sha else None
    try:
        size_bytes: int | None = primary.stat().st_size
    except OSError:
        size_bytes = None
    try:
        portable_size_bytes: int | None = portable.stat().st_size if portable.is_file() else None
    except OSError:
        portable_size_bytes = None

    dl_url = "/api/windows/HomeMusic-Setup.exe" if setup.is_file() else "/api/windows/HomeMusic-Portable.exe"
    port_url = "/api/windows/HomeMusic-Portable.exe" if portable.is_file() else None
    return WindowsLatestOut(
        available=True,
        version_name=v_name,
        version_code=v_code,
        size_bytes=size_bytes,
        sha256=sha256,
        download_url=dl_url,
        portable_url=port_url,
        portable_size_bytes=portable_size_bytes,
        portable_sha256=portable_sha256,
    )


@router.api_route("/api/windows/exe", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/api/windows/HomeMusic-Setup.exe", methods=["GET", "HEAD"], include_in_schema=False)
async def download_setup() -> FileResponse:
    setup = _setup_path()
    target = setup if setup.is_file() else _portable_path()
    if not target.is_file():
        raise HTTPException(404, "Установщик Windows не найден на сервере — скачайте его из GitHub Releases")
    return FileResponse(
        target,
        media_type="application/vnd.microsoft.portable-executable",
        filename=target.name,
        headers={"Cache-Control": "no-cache"},
    )


@router.api_route("/api/windows/portable", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/api/windows/HomeMusic-Portable.exe", methods=["GET", "HEAD"], include_in_schema=False)
async def download_portable() -> FileResponse:
    portable = _portable_path()
    if not portable.is_file():
        raise HTTPException(404, "Портативная сборка Windows не найдена на сервере — скачайте её из GitHub Releases")
    return FileResponse(
        portable,
        media_type="application/vnd.microsoft.portable-executable",
        filename="HomeMusic-Portable.exe",
        headers={"Cache-Control": "no-cache"},
    )
