"""iOS companion IPA distribution (`/api/ios/latest`, `/api/ios/ipa`) for GBox / Feather / AltStore."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.config import get_settings
from app.native_releases import file_exists, meta_str, probe_release, resolve_version
from app.schema import Schema

router = APIRouter(tags=["ios"])


class IosLatestOut(Schema):
    available: bool
    bundle_id: str = "ru.homemusic.app"
    version_name: str | None = None
    version_code: int = 0
    size_bytes: int | None = None
    sha256: str | None = None
    download_url: str | None = None


def _ios_dir() -> Path:
    return get_settings().data_dir / "ios"


def _ipa_path() -> Path:
    return _ios_dir() / "HomeMusic.ipa"


@router.get("/api/ios/latest", response_model=IosLatestOut)
async def latest() -> IosLatestOut:
    ipa = _ipa_path()
    (ipa_probe,), meta = await probe_release(_ios_dir(), ipa)
    if not ipa_probe.exists:
        return IosLatestOut(available=False)

    v_name, v_code = resolve_version(meta)
    return IosLatestOut(
        available=True,
        version_name=v_name,
        version_code=v_code,
        size_bytes=ipa_probe.size_bytes,
        sha256=meta_str(meta, "sha256"),
        download_url="/api/ios/HomeMusic.ipa",
    )


@router.api_route("/api/ios/ipa", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/api/ios/HomeMusic.ipa", methods=["GET", "HEAD"], include_in_schema=False)
async def download_ipa() -> FileResponse:
    ipa = _ipa_path()
    if not await file_exists(ipa):
        raise HTTPException(404, "IPA-файл не найден на диске сервера — скачайте его из GitHub Releases")
    return FileResponse(
        ipa,
        media_type="application/octet-stream",
        filename="HomeMusic.ipa",
        headers={"Cache-Control": "no-cache"},
    )
