"""Tests for Telegram-style device sessions, inactivity auto-termination, and 1-tap QR code login."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from sqlalchemy import select
from starlette.requests import Request

from app import auth, config, guard
from app.db import session_scope
from app.models.accounts import AuthChallenge, Session, User
from app.models.base import utcnow
from app.security import hash_token
from tests.support import app_client


def _make_request(
    *,
    user_agent: str = "",
    headers: dict[str, str] | None = None,
    client_host: str = "127.0.0.1",
) -> Request:
    raw_headers: list[tuple[bytes, bytes]] = []
    if user_agent:
        raw_headers.append((b"user-agent", user_agent.encode("latin-1")))
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/auth/me",
        "headers": raw_headers,
        "query_string": b"",
        "scheme": "https",
        "server": ("music.test", 443),
        "client": (client_host, 54321),
    }
    return Request(scope)


def test_describe_client_request_parses_platforms_and_never_exposes_raw_ip():
    ios = auth.describe_client_request(
        _make_request(
            user_agent="HomeMusicIOS/2026.12 (iPhone; iOS 18.2)",
            headers={"cf-ipcountry": "RU"},
            client_host="104.16.10.42",
        )
    )
    assert ios.platform == "ios"
    assert ios.device_name == "iPhone"
    assert ios.client_label == "HomeMusic iOS 2026.12"
    assert ios.location_label == "Россия"

    spoofed = auth.describe_client_request(
        _make_request(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36",
            headers={"cf-ipcountry": "RU", "x-forwarded-for": "127.0.0.1"},
            client_host="203.0.113.42",
        )
    )
    assert spoofed.location_label is None

    android = auth.describe_client_request(
        _make_request(
            user_agent="Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/AP1A) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36",
            headers={"x-forwarded-for": "192.168.1.55"},
            client_host="10.0.0.2",
        )
    )
    assert android.platform == "android"
    assert android.device_name == "Pixel 8"
    assert android.client_label == "Chrome 131"
    assert android.location_label == "Локальная сеть"

    yandex = auth.describe_client_request(
        _make_request(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0 YaBrowser/24.10 Safari/537.36",
            headers={"cf-ipcountry": "NL", "cf-ray": "8f1234567890abcd-AMS"},
            client_host="172.18.0.5",
        )
    )
    assert yandex.platform == "windows"
    assert yandex.device_name == "Windows PC"
    assert yandex.client_label == "Яндекс Браузер 24"
    assert yandex.location_label == "Нидерланды"

    public_no_country = auth.describe_client_request(
        _make_request(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7) AppleWebKit/605.1.15 Version/18.1 Safari/605.1.15",
            client_host="93.184.216.34",
        )
    )
    assert public_no_country.platform == "macos"
    assert public_no_country.device_name == "Mac"
    assert public_no_country.client_label == "Safari 18"
    assert public_no_country.location_label is None

    desktop = auth.describe_client_request(
        _make_request(
            user_agent="HomeMusicDesktop/0.4.0 Tauri Windows",
            client_host="127.0.0.1",
        )
    )
    assert desktop.platform == "windows"
    assert desktop.device_name == "Windows PC"
    assert desktop.client_label == "HomeMusic Desktop 0.4.0"
    assert desktop.location_label == "Локальная сеть"


@pytest.fixture
async def devices_env(hub_env, monkeypatch):
    from app.library.navidrome import NavidromeAdmin, NavidromeHistory
    from app.main import create_app

    monkeypatch.delenv("PUBLIC_DOMAIN", raising=False)
    monkeypatch.delenv("PUBLIC_HUB_URL", raising=False)
    config.get_settings.cache_clear()
    auth.clear_auth_cache()
    NavidromeAdmin.reset_admin_override()
    NavidromeHistory.forget_tokens()
    guard._wrong.clear()

    users = {
        "alice": {"password": "alicepw", "isAdmin": False},
    }

    def subsonic(request: httpx.Request) -> httpx.Response:
        p = request.url.params
        u = users.get(p.get("u", ""))
        if u is None or hashlib.md5((u["password"] + p.get("s", "")).encode()).hexdigest() != p.get("t"):
            return httpx.Response(
                200,
                json={"subsonic-response": {"status": "failed", "error": {"code": 40, "message": "Wrong password"}}},
            )
        ep = request.url.path.rsplit("/", 1)[-1]
        if ep == "getUser":
            return httpx.Response(
                200,
                json={"subsonic-response": {"status": "ok", "version": "1.16.1", "user": {"username": "alice", "adminRole": False}}},
            )
        return httpx.Response(200, json={"subsonic-response": {"status": "ok", "version": "1.16.1"}})

    app = create_app()
    async with app.router.lifespan_context(app):
        with respx.mock(assert_all_called=False) as router:
            router.route(host="navidrome.test", path__startswith="/rest/").mock(side_effect=subsonic)
            try:
                yield SimpleNamespace(app=app)
            finally:
                auth.clear_auth_cache()
                NavidromeAdmin.reset_admin_override()
                NavidromeHistory.forget_tokens()
                guard._wrong.clear()


async def test_sessions_list_revoke_single_and_idle_ttl_enforcement(devices_env):
    app = devices_env.app
    async with app_client(app, login=None) as phone, app_client(app, login=None) as laptop:
        r_phone = await phone.post(
            "/api/auth/login",
            json={"username": "alice", "password": "alicepw"},
            headers={"user-agent": "HomeMusicIOS/2026.12 (iPhone)", "cf-ipcountry": "RU", "cf-ray": "8f00-DME"},
        )
        assert r_phone.status_code == 200, r_phone.text

        r_laptop = await laptop.post(
            "/api/auth/login",
            json={"username": "alice", "password": "alicepw"},
            headers={"user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/132.0 Safari/537.36", "cf-ipcountry": "DE", "cf-ray": "8f01-FRA"},
        )
        assert r_laptop.status_code == 200, r_laptop.text

        listed = await phone.get("/api/auth/sessions")
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert body["idle_days"] == 90
        assert body["current"]["platform"] == "ios"
        assert body["current"]["device_name"] == "iPhone"
        assert body["current"]["location_label"] == "Россия"
        assert body["current"]["is_current"] is True
        assert body["current"]["is_online"] is True
        assert len(body["others"]) == 1
        other = body["others"][0]
        assert other["platform"] == "windows"
        assert other["client_label"] == "Chrome 132"
        assert other["location_label"] == "Германия"
        assert other["is_current"] is False

        # Current session cannot be revoked via DELETE /sessions/{key}.
        deny_cur = await phone.delete(f"/api/auth/sessions/{body['current']['session_key']}")
        assert deny_cur.status_code == 400

        # Ensure raw token hash is never leaked as session_key.
        laptop_token = laptop.cookies.get(auth.COOKIE)
        assert laptop_token is not None
        assert other["session_key"] != hash_token(laptop_token)

        # Backdate laptop session to 40 days idle, then tighten TTL to 30 days -> laptop pruned immediately.
        async with session_scope() as s:
            sess = await s.get(Session, hash_token(laptop_token))
            assert sess is not None
            old_ts = utcnow() - timedelta(days=40)
            sess.created_at = old_ts
            sess.last_seen_at = old_ts
            await s.commit()
        auth.clear_auth_cache()

        ttl_upd = await phone.put("/api/auth/sessions/ttl", json={"idle_days": 30})
        assert ttl_upd.status_code == 200, ttl_upd.text
        assert ttl_upd.json()["idle_days"] == 30
        assert ttl_upd.json()["others"] == []

        me_laptop = await laptop.get("/api/auth/me")
        assert me_laptop.status_code == 401

        # A freshly issued session aged past idle_days fails with 401 inside _cookie_user.
        r_old = await laptop.post(
            "/api/auth/login",
            json={"username": "alice", "password": "alicepw"},
            headers={"user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) Version/18.0 Safari/605.1.15"},
        )
        assert r_old.status_code == 200
        old_token = laptop.cookies.get(auth.COOKIE)
        assert old_token is not None
        async with session_scope() as s:
            sess = await s.get(Session, hash_token(old_token))
            assert sess is not None
            old_ts = utcnow() - timedelta(days=35)
            sess.created_at = old_ts
            sess.last_seen_at = old_ts
            await s.commit()
        auth.clear_auth_cache()
        expired = await laptop.get("/api/auth/me")
        assert expired.status_code == 401
        assert "активности" in expired.json()["detail"]

        # Revoke a specific active session via DELETE /api/auth/sessions/{session_key}.
        r_new = await laptop.post(
            "/api/auth/login",
            json={"username": "alice", "password": "alicepw"},
            headers={"user-agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/133.0"},
        )
        assert r_new.status_code == 200
        listed2 = (await phone.get("/api/auth/sessions")).json()
        assert len(listed2["others"]) == 1
        key_to_revoke = listed2["others"][0]["session_key"]
        rev = await phone.delete(f"/api/auth/sessions/{key_to_revoke}")
        assert rev.status_code == 200
        assert rev.json()["others"] == []
        assert (await laptop.get("/api/auth/me")).status_code == 401


async def test_qr_login_start_inspect_approve_and_single_use_poll(devices_env):
    app = devices_env.app
    async with app_client(app, login=None) as phone, app_client(app, login=None) as desktop:
        login = await phone.post(
            "/api/auth/login",
            json={"username": "alice", "password": "alicepw"},
            headers={"user-agent": "HomeMusicIOS/2026.12 (iPhone)"},
        )
        assert login.status_code == 200

        started = await desktop.post(
            "/api/auth/qr/start",
            headers={"user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/132.0 Safari/537.36", "cf-ipcountry": "AE", "cf-ray": "8f02-DXB"},
        )
        assert started.status_code == 200, started.text
        qr = started.json()
        assert qr["expires_in"] == 180
        assert qr["qr_code"].startswith("qr_")
        assert "/#/settings/security?" in qr["qr_url"]
        frag_query = parse_qs(urlsplit(urlsplit(qr["qr_url"]).fragment).query)
        assert frag_query["qr"] == [qr["qr_code"]]

        # Before approval, poll returns pending without cookie.
        poll_pending = await desktop.post("/api/auth/qr/poll", json={"poll_token": qr["poll_token"]})
        assert poll_pending.status_code == 200
        assert poll_pending.json() == {"status": "pending", "username": None}
        assert desktop.cookies.get(auth.COOKIE) is None

        # Inspect accepts both full URL (native camera scan) and raw qr_code.
        insp = await phone.get("/api/auth/qr/inspect", params={"code": qr["qr_url"]})
        assert insp.status_code == 200, insp.text
        info = insp.json()
        assert info["valid"] is True
        assert info["device_name"] == "Windows PC"
        assert info["client_label"] == "Chrome 132"
        assert info["location_label"] == "ОАЭ"

        # Approve from authenticated phone.
        appr = await phone.post("/api/auth/qr/approve", json={"code": qr["qr_url"], "approve": True})
        assert appr.status_code == 200, appr.text
        assert appr.json() == {"status": "approved"}

        # Duplicate approve is rejected (409).
        dup_appr = await phone.post("/api/auth/qr/approve", json={"code": qr["qr_code"], "approve": True})
        assert dup_appr.status_code == 409

        # First poll exchanges approved challenge for hm_session cookie atomically.
        poll_ok = await desktop.post("/api/auth/qr/poll", json={"poll_token": qr["poll_token"]})
        assert poll_ok.status_code == 200, poll_ok.text
        assert poll_ok.json() == {"status": "approved", "username": "alice"}
        assert desktop.cookies.get(auth.COOKIE) is not None
        assert (await desktop.get("/api/auth/me")).status_code == 200

        # Replay poll returns expired because challenge was deleted.
        poll_replay = await desktop.post("/api/auth/qr/poll", json={"poll_token": qr["poll_token"]})
        assert poll_replay.status_code == 200
        assert poll_replay.json()["status"] == "expired"

        # Rejection flow cleans up challenge.
        started2 = (await desktop.post("/api/auth/qr/start")).json()
        rej = await phone.post("/api/auth/qr/approve", json={"code": started2["qr_code"], "approve": False})
        assert rej.status_code == 200 and rej.json() == {"status": "rejected"}
        poll_rej = await desktop.post("/api/auth/qr/poll", json={"poll_token": started2["poll_token"]})
        assert poll_rej.status_code == 200 and poll_rej.json()["status"] == "rejected"

        async with session_scope() as s:
            left = list((await s.scalars(select(AuthChallenge).where(AuthChallenge.kind == "qr_login"))).all())
            assert left == []


async def test_session_endpoints_reject_bearer_pat(devices_env):
    from app import api_tokens

    app = devices_env.app
    async with app_client(app, login=None) as client:
        r = await client.post("/api/auth/login", json={"username": "alice", "password": "alicepw"})
        assert r.status_code == 200
        async with session_scope() as s:
            user = await s.scalar(select(User).where(User.nd_username == "alice"))
            assert user is not None
            _, pat = await api_tokens.create_token(s, user, name="bot", scopes=["ext:audio", "ext:social"])

        pat_hdr = {"authorization": f"Bearer {pat}"}
        assert (await client.get("/api/auth/sessions", headers=pat_hdr)).status_code == 403
        assert (await client.put("/api/auth/sessions/ttl", json={"idle_days": 30}, headers=pat_hdr)).status_code == 403
        assert (await client.delete("/api/auth/sessions/deadbeef", headers=pat_hdr)).status_code == 403
        assert (await client.get("/api/auth/qr/inspect", params={"code": "qr_abcdefghijklmnop"}, headers=pat_hdr)).status_code == 403
        assert (await client.post("/api/auth/qr/approve", json={"code": "qr_abcdefghijklmnop", "approve": True}, headers=pat_hdr)).status_code == 403
