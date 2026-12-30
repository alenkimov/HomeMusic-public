from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app import version as hub_version
from app.config import get_settings
from app.main import app
from app.native_releases import version_code_from_name


def test_version_code_from_name_handles_three_digit_patch_and_invalid() -> None:
    assert version_code_from_name("2026.12.127") == 202612127
    assert version_code_from_name("2026.1.5") == 202601005
    assert version_code_from_name("dev") == 1
    assert version_code_from_name("") == 1


@pytest.mark.asyncio
async def test_android_latest_and_apk_get_head(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = get_settings()
    monkeypatch.setattr(s, "data_dir", tmp_path)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        empty = await client.get("/api/android/latest")
        assert empty.status_code == 200
        assert empty.json()["available"] is False

        for route in ("/api/android/apk", "/api/android/HomeMusic.apk"):
            assert (await client.get(route)).status_code == 404
            assert (await client.head(route)).status_code == 404

        android_dir = tmp_path / "android"
        android_dir.mkdir(parents=True, exist_ok=True)
        apk_bytes = b"PK\x03\x04homemusic-apk-stub"
        (android_dir / "HomeMusic.apk").write_bytes(apk_bytes)

        # Fallback to hub_version when meta.json is absent or lacks integer version_code
        monkeypatch.setattr(hub_version, "version", lambda: "2026.12.127")
        latest_fallback = await client.get("/api/android/latest")
        assert latest_fallback.status_code == 200
        fb = latest_fallback.json()
        assert fb["available"] is True
        assert fb["version_name"] == "2026.12.127"
        assert fb["version_code"] == 202612127
        assert fb["size_bytes"] == len(apk_bytes)
        assert fb["download_url"] == "/api/android/apk"

        (android_dir / "meta.json").write_text(
            json.dumps(
                {
                    "version_name": "2026.12.128",
                    "version_code": 202612128,
                    "sha256": "deadbeef1234",
                }
            ),
            encoding="utf-8",
        )
        latest = await client.get("/api/android/latest")
        assert latest.status_code == 200
        body = latest.json()
        assert body["available"] is True
        assert body["package_id"] == s.android_app_package
        assert body["version_name"] == "2026.12.128"
        assert body["version_code"] == 202612128
        assert body["size_bytes"] == len(apk_bytes)
        assert body["sha256"] == "deadbeef1234"
        assert body["download_url"] == "/api/android/apk"

        for route in ("/api/android/apk", "/api/android/HomeMusic.apk"):
            head_resp = await client.head(route)
            assert head_resp.status_code == 200
            assert head_resp.headers["content-length"] == str(len(apk_bytes))

            get_resp = await client.get(route)
            assert get_resp.status_code == 200
            assert get_resp.content == apk_bytes
