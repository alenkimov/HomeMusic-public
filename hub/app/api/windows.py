"""Windows Desktop companion app distribution (`/api/windows/latest`, `/api/windows/exe`, `/api/windows/portable`)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.config import get_settings
from app.native_releases import file_exists, meta_str, pick_existing, probe_release, resolve_version
from app.schema import Schema

router = APIRouter(tags=["windows"])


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


def _win_dir() -> Path:
    return get_settings().data_dir / "windows"


def _setup_path() -> Path:
    return _win_dir() / "HomeMusic-Setup.exe"


def _portable_path() -> Path:
    return _win_dir() / "HomeMusic-Portable.exe"


@router.get("/api/windows/latest", response_model=WindowsLatestOut)
async def latest() -> WindowsLatestOut:
    (setup_probe, port_probe), meta = await probe_release(_win_dir(), _setup_path(), _portable_path())
    primary_probe = setup_probe if setup_probe.exists else (port_probe if port_probe.exists else None)
    if primary_probe is None:
        return WindowsLatestOut(available=False)

    v_name, v_code = resolve_version(meta)
    dl_url = "/api/windows/HomeMusic-Setup.exe" if setup_probe.exists else "/api/windows/HomeMusic-Portable.exe"
    port_url = "/api/windows/HomeMusic-Portable.exe" if port_probe.exists else None
    return WindowsLatestOut(
        available=True,
        version_name=v_name,
        version_code=v_code,
        size_bytes=primary_probe.size_bytes,
        sha256=meta_str(meta, "sha256"),
        download_url=dl_url,
        portable_url=port_url,
        portable_size_bytes=port_probe.size_bytes,
        portable_sha256=meta_str(meta, "portable_sha256"),
    )


@router.api_route("/api/windows/exe", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/api/windows/HomeMusic-Setup.exe", methods=["GET", "HEAD"], include_in_schema=False)
async def download_setup() -> FileResponse:
    target = await pick_existing(_setup_path(), _portable_path())
    if target is None:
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
    if not await file_exists(portable):
        raise HTTPException(404, "Портативная сборка Windows не найдена на сервере — скачайте её из GitHub Releases")
    return FileResponse(
        portable,
        media_type="application/vnd.microsoft.portable-executable",
        filename="HomeMusic-Portable.exe",
        headers={"Cache-Control": "no-cache"},
    )
