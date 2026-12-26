from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.main import app


@pytest.mark.asyncio
async def test_windows_latest_and_downloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = get_settings()
    monkeypatch.setattr(s, "data_dir", tmp_path)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        empty = await client.get("/api/windows/latest")
        assert empty.status_code == 200
        assert empty.json()["available"] is False

        missing = await client.get("/api/windows/exe")
        assert missing.status_code == 404

        win_dir = tmp_path / "windows"
        win_dir.mkdir(parents=True, exist_ok=True)
        setup_bytes = b"MZ-homemusic-setup-stub"
        portable_bytes = b"MZ-homemusic-portable-stub"
        (win_dir / "HomeMusic-Setup.exe").write_bytes(setup_bytes)
        (win_dir / "HomeMusic-Portable.exe").write_bytes(portable_bytes)
        (win_dir / "meta.json").write_text(
            json.dumps(
                {
                    "version_name": "2026.12.71",
                    "version_code": 20261271,
                    "sha256": "abc123setup",
                    "portable_sha256": "def456portable",
                }
            ),
            encoding="utf-8",
        )

        latest = await client.get("/api/windows/latest")
        assert latest.status_code == 200
        body = latest.json()
        assert body["available"] is True
        assert body["version_name"] == "2026.12.71"
        assert body["version_code"] == 20261271
        assert body["size_bytes"] == len(setup_bytes)
        assert body["sha256"] == "abc123setup"
        assert body["download_url"] == "/api/windows/HomeMusic-Setup.exe"
        assert body["portable_url"] == "/api/windows/HomeMusic-Portable.exe"
        assert body["portable_size_bytes"] == len(portable_bytes)
        assert body["portable_sha256"] == "def456portable"

        dl_setup = await client.get("/api/windows/HomeMusic-Setup.exe")
        assert dl_setup.status_code == 200
        assert dl_setup.content == setup_bytes

        dl_portable = await client.get("/api/windows/HomeMusic-Portable.exe")
        assert dl_portable.status_code == 200
        assert dl_portable.content == portable_bytes
