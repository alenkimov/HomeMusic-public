"""iOS companion IPA distribution (`/api/ios/latest`, `/api/ios/ipa`) for GBox / Feather / AltStore."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app import version as hub_version
from app.config import get_settings
from app.schema import Schema

router = APIRouter(tags=["ios"])
_VER_RE = re.compile(r"^(\d{4})\.(\d{1,2})\.(\d+)$")


class IosLatestOut(Schema):
    available: bool
    bundle_id: str = "ru.homemusic.app"
    version_name: str | None = None
    version_code: int = 0
    size_bytes: int | None = None
    sha256: str | None = None
    download_url: str | None = None


def _version_code_from_name(vname: str) -> int:
    m = _VER_RE.match(vname.strip())
    if not m:
        return 1
    return int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3))


def _ios_dir() -> Path:
    return get_settings().data_dir / "ios"


def _ipa_path() -> Path:
    return _ios_dir() / "HomeMusic.ipa"


def _read_meta() -> dict[str, object]:
    meta_file = _ios_dir() / "meta.json"
    if not meta_file.is_file():
        return {}
    try:
        parsed = json.loads(meta_file.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, ValueError):
        return {}


@router.get("/api/ios/latest", response_model=IosLatestOut)
async def latest() -> IosLatestOut:
    s = get_settings()
    ipa = _ipa_path()
    cur_ver = hub_version.version()
    cur_code = _version_code_from_name(cur_ver)

    if ipa.is_file():
        meta = _read_meta()
        raw_code = meta.get("version_code")
        v_code = raw_code if isinstance(raw_code, int) else cur_code
        raw_name = meta.get("version_name")
        v_name = str(raw_name) if isinstance(raw_name, str) and raw_name else cur_ver
        raw_sha = meta.get("sha256")
        sha256 = str(raw_sha) if isinstance(raw_sha, str) and raw_sha else None
        try:
            size_bytes: int | None = ipa.stat().st_size
        except OSError:
            size_bytes = None
        return IosLatestOut(
            available=True,
            version_name=v_name,
            version_code=v_code,
            size_bytes=size_bytes,
            sha256=sha256,
            download_url="/api/ios/ipa",
        )

    repo = s.release_repo.strip()
    if repo:
        return IosLatestOut(
            available=True,
            version_name=cur_ver,
            version_code=cur_code,
            download_url=f"https://github.com/{repo}/releases/latest/download/HomeMusic.ipa",
        )
    return IosLatestOut(available=False)


@router.get("/api/ios/ipa", include_in_schema=False)
async def download_ipa() -> FileResponse:
    ipa = _ipa_path()
    if not ipa.is_file():
        raise HTTPException(404, "IPA-файл не найден на диске сервера — скачайте его из GitHub Releases")
    return FileResponse(
        ipa,
        media_type="application/octet-stream",
        filename="HomeMusic.ipa",
        headers={"Cache-Control": "no-cache"},
    )
