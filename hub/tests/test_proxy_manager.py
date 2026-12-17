"""Tests for the external `proxy-manager` integration, dual-mode fallback, hot-swap retry and L7 telemetry."""

from __future__ import annotations

import json

import httpx
import pytest

from app import config, outbound
from app.proxy_manager import (
    NoAvailableProxyError,
    ProxyManagerClient,
    ProxySlot,
    redact_proxy_url,
)


def test_redact_proxy_url_masks_token_but_keeps_slot_id():
    msg = "ProxyError connecting to http://s_abc123:super_secret_tok@host.docker.internal:11080 failed"
    cleaned = redact_proxy_url(msg)
    assert "super_secret_tok" not in cleaned
    assert "http://s_abc123:***@host.docker.internal:11080" in cleaned

    socks = redact_proxy_url("socks5h://s_9:tok-XYZ@127.0.0.1:1080")
    assert socks == "socks5h://s_9:***@127.0.0.1:1080"


async def test_client_project_slot_rewrite_swap_delete_and_auth():
    seen: list[tuple[str, str, dict | None, str | None]] = []
    project_exists = False

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode()) if req.content else None
        seen.append((req.method, req.url.path, body, req.headers.get("authorization")))
        if req.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok", "proxy_bind": "127.0.0.1:1080"})
        if req.method == "GET" and req.url.path == "/api/v1/projects":
            return httpx.Response(200, json={"projects": [{"slug": "homemusic"}] if project_exists else []})
        if req.method == "POST" and req.url.path == "/api/v1/projects":
            return httpx.Response(409, json={"error": "already exists"})
        if req.method == "POST" and req.url.path == "/api/v1/slots/ensure":
            ident = body["external_identity_id"]
            if ident == "svc:empty":
                return httpx.Response(200, json={
                    "slot": {
                        "id": "s_empty",
                        "project_slug": "homemusic",
                        "external_identity_id": ident,
                        "primary_proxy_id": None,
                        "primary_exit_ip": None,
                        "http_proxy_url": "http://s_empty:tok_empty@127.0.0.1:1080",
                        "socks5_proxy_url": "socks5://s_empty:tok_empty@127.0.0.1:1080",
                        "domain_overrides": [],
                    }
                })
            return httpx.Response(200, json={
                "slot": {
                    "id": "s_spot1",
                    "project_slug": "homemusic",
                    "external_identity_id": ident,
                    "primary_proxy_id": "prx_pl",
                    "primary_exit_ip": "154.193.177.154",
                    "http_proxy_url": "http://s_spot1:tok_secret_42@127.0.0.1:1080",
                    "socks5_proxy_url": "socks5://s_spot1:tok_secret_42@127.0.0.1:1080",
                    "domain_overrides": [],
                }
            })
        if req.method == "POST" and req.url.path == "/api/v1/slots/s_spot1/swap":
            return httpx.Response(200, json={"swapped": True})
        if req.method == "DELETE" and req.url.path == "/api/v1/slots/s_spot1":
            return httpx.Response(204)
        return httpx.Response(404)

    client = ProxyManagerClient(
        api_url="http://host.docker.internal:18090/",
        proxy_addr="host.docker.internal:11080",
        project_slug="homemusic",
        api_key="pm-key-1",
        transport=httpx.MockTransport(handler),
    )
    try:
        assert (await client.healthz())["status"] == "ok"
        # 409 Conflict on concurrent worker startup is treated as success.
        await client.ensure_project(name="HomeMusic", declared_domains=["api.spotify.com"])
        slot = await client.ensure_slot("svc:spotify", label="Spotify")
        assert slot.slot_id == "s_spot1"
        assert slot.primary_proxy_id == "prx_pl"
        assert slot.primary_exit_ip == "154.193.177.154"
        assert slot.http_url == "http://s_spot1:tok_secret_42@host.docker.internal:11080"
        assert slot.socks5_url == "socks5://s_spot1:tok_secret_42@host.docker.internal:11080"
        # Secret token must never appear in repr().
        assert "tok_secret_42" not in repr(slot)

        with pytest.raises(NoAvailableProxyError):
            await client.ensure_slot("svc:empty")

        assert await client.swap_slot("s_spot1") == {"swapped": True}
        await client.delete_slot("s_spot1")
        assert all(auth == "Bearer pm-key-1" for _, _, _, auth in seen)
    finally:
        await client.aclose()


async def test_telemetry_batcher_flushes_and_never_raises_on_failure():
    batches: list[list[dict]] = []
    fail = False

    def handler(req: httpx.Request) -> httpx.Response:
        if fail:
            return httpx.Response(503)
        payload = json.loads(req.content.decode())
        batches.append(payload["events"])
        return httpx.Response(200, json={"accepted": len(payload["events"])})

    client = ProxyManagerClient(
        api_url="http://127.0.0.1:8090",
        proxy_addr="127.0.0.1:1080",
        project_slug="homemusic",
        transport=httpx.MockTransport(handler),
    )
    try:
        client.enqueue_telemetry(slot_id="s_1", domain="API.Spotify.com.", status_code=200, latency_ms=42.123)
        client.enqueue_telemetry(slot_id="s_1", domain="api.spotify.com", status_code=403, latency_ms=110.5)
        client.enqueue_telemetry(slot_id="s_1", domain="api.spotify.com", status_code=429, latency_ms=80.0)
        client.enqueue_telemetry(slot_id="s_1", domain="api.spotify.com", status_code=404, latency_ms=12.0)  # ignored
        sent = await client.flush_telemetry()
        assert sent == 3
        assert len(batches) == 1
        assert batches[0] == [
            {"slot_id": "s_1", "domain": "api.spotify.com", "status_code": 200, "latency_ms": 42.12},
            {"slot_id": "s_1", "domain": "api.spotify.com", "status_code": 403, "latency_ms": 110.5, "error_code": "http_403"},
            {"slot_id": "s_1", "domain": "api.spotify.com", "status_code": 429, "latency_ms": 80.0, "error_code": "http_429"},
        ]

        fail = True
        client.enqueue_telemetry(slot_id="s_1", domain="api.spotify.com", status_code=200, latency_ms=5.0)
        assert await client.flush_telemetry() == 0
        assert client._tel_dropped == 1
    finally:
        await client.aclose()


async def test_routing_transport_hot_swap_retry_idempotent_only_and_telemetry(monkeypatch):
    slot = ProxySlot(
        slot_id="s_spot9",
        external_identity_id="svc:spotify",
        project_slug="homemusic",
        primary_proxy_id="prx_1",
        primary_exit_ip="1.2.3.4",
        slot_token="tok_hidden_99",
        http_url="http://s_spot9:tok_hidden_99@host.docker.internal:11080",
        socks5_url="socks5://s_spot9:tok_hidden_99@host.docker.internal:11080",
    )
    recorded_tel: list[dict] = []

    class DummyPM:
        def enqueue_telemetry(self, **kw):
            recorded_tel.append(kw)

    monkeypatch.setattr(outbound, "_set", outbound._Set(pm_services={"spotify": slot}))
    monkeypatch.setattr(outbound, "_pm_client", DummyPM())

    get_attempts = 0
    post_attempts = 0

    def mock_send(request: httpx.Request) -> httpx.Response:
        nonlocal get_attempts, post_attempts
        if request.method == "GET":
            get_attempts += 1
            if get_attempts == 1:
                raise httpx.ProxyError(f"tunnel cut on {slot.http_url}")
            return httpx.Response(200, content=b"ok", headers={"content-length": "2"})
        post_attempts += 1
        raise httpx.ProxyError(f"tunnel cut on {slot.http_url}")

    transport = outbound.RoutingTransport()
    seen_proxy_urls: list[str | None] = []

    def fake_transport(url: str | None):
        seen_proxy_urls.append(url)
        return httpx.MockTransport(mock_send)

    monkeypatch.setattr(transport, "_transport", fake_transport)

    async with httpx.AsyncClient(transport=transport) as c:
        r = await c.get("https://api.spotify.com/v1/me")
        assert r.status_code == 200
        assert get_attempts == 2  # retried once after Hot-Swap ProxyError

        with pytest.raises(httpx.ProxyError):
            await c.post("https://api.spotify.com/v1/playlists", json={"name": "x"})
        assert post_attempts == 1  # mutating POST must NOT be retried

    assert seen_proxy_urls[0] == slot.http_url
    assert len(recorded_tel) == 1
    assert recorded_tel[0]["slot_id"] == "s_spot9"
    assert recorded_tel[0]["domain"] == "api.spotify.com"
    assert recorded_tel[0]["status_code"] == 200

    # Verify token was redacted in outbound journal buffer
    last_err_row = next(row for row in reversed(outbound._buffer) if row.get("error"))
    assert "tok_hidden_99" not in last_err_row["error"]
    assert "s_spot9:***" in last_err_row["error"]


def test_pm_host_excluded_from_service_of(monkeypatch):
    monkeypatch.setenv("PROXY_MANAGER_API_URL", "https://pm.internal.example:8090")
    monkeypatch.setenv("PROXY_MANAGER_PROXY_ADDR", "dp.internal.example:1080")
    config.get_settings.cache_clear()
    try:
        assert outbound.service_of("pm.internal.example") is None
        assert outbound.service_of("dp.internal.example") is None
        assert outbound.service_of("api.spotify.com") == "spotify"
    finally:
        config.get_settings.cache_clear()


def test_dual_mode_routing_precedence_and_legacy_fallback(monkeypatch):
    pm_svc = ProxySlot(
        slot_id="s_svc1",
        external_identity_id="svc:spotify",
        project_slug="homemusic",
        primary_proxy_id="prx_1",
        primary_exit_ip="154.193.177.154",
        slot_token="tok_svc",
        http_url="http://s_svc1:tok_svc@host.docker.internal:11080",
        socks5_url="socks5://s_svc1:tok_svc@host.docker.internal:11080",
    )
    pm_acc = ProxySlot(
        slot_id="s_acc46",
        external_identity_id="acc:46",
        project_slug="homemusic",
        primary_proxy_id="prx_2",
        primary_exit_ip="185.40.83.72",
        slot_token="tok_acc",
        http_url="http://s_acc46:tok_acc@host.docker.internal:11080",
        socks5_url="socks5://s_acc46:tok_acc@host.docker.internal:11080",
    )
    monkeypatch.setattr(
        outbound,
        "_set",
        outbound._Set(
            urls={1: "http://legacy:pw@1.2.3.4:8080"},
            services={"spotify": 1, "deezer": 1},
            accounts={},
            pm_services={"spotify": pm_svc},
            pm_accounts={46: pm_acc},
        ),
    )
    # PM slot overrides legacy DB service proxy
    assert outbound.proxy_route("spotify") == (None, pm_svc.http_url, "s_svc1")
    # Account PM slot overrides service PM slot
    assert outbound.proxy_route("spotify", 46) == (None, pm_acc.http_url, "s_acc46")
    # Service without PM slot still falls back to legacy DB proxy (dual-mode)
    assert outbound.proxy_route("deezer") == (1, "http://legacy:pw@1.2.3.4:8080", None)
    # Unbound service goes direct
    assert outbound.proxy_route("yandex") == (None, None, None)

