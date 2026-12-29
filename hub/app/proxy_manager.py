"""Client for the external `proxy-manager` service (Control Plane REST API + L7 telemetry batcher).

When `PROXY_MANAGER_ENABLED=true` and `PROXY_MANAGER_API_URL` is configured, HomeMusic registers itself as a project,
ensures sticky slots (`POST /api/v1/slots/ensure`) for proxied services/accounts, rewrites slot URLs to use
`PROXY_MANAGER_PROXY_ADDR`, and streams HTTP L7 telemetry (`POST /api/v1/telemetry/events`) in the background.

Security invariants:
- The Control Plane HTTP client is always created with `trust_env=False` and no proxy (no proxy loop).
- `slot_token` is never logged or exposed in `repr()` / error messages (`redact_proxy_url` strips credentials).
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit

import httpx

log = logging.getLogger(__name__)

TELEMETRY_FLUSH_S = 1.5
TELEMETRY_BATCH_TRIGGER = 20
TELEMETRY_BATCH_MAX = 100
TELEMETRY_QUEUE_MAX = 2000
TELEMETRY_WARN_INTERVAL_S = 60.0

_PROXY_CRED_RE = re.compile(r"((?:https?|socks5h?)://)([^:@\s/]+):([^@\s/]+)@")


def redact_proxy_url(text: str) -> str:
    """Mask proxy passwords / slot tokens in any log line or exception text while keeping the slot_id visible."""
    return _PROXY_CRED_RE.sub(r"\1\2:***@", text)


class ProxyManagerError(RuntimeError):
    """Base error talking to proxy-manager Control Plane."""


class NoAvailableProxyError(ProxyManagerError):
    """Raised when `slots/ensure` returns `primary_proxy_id == null` (no free upstream proxy under limits)."""


@dataclass(frozen=True)
class ProxySlot:
    """Resolved sticky slot credentials and rewritten Data Plane URLs."""

    slot_id: str
    external_identity_id: str
    project_slug: str
    primary_proxy_id: str | None
    primary_exit_ip: str | None
    slot_token: str = field(repr=False)
    http_url: str = field(repr=False)
    socks5_url: str = field(repr=False)
    domain_overrides: tuple[dict[str, object], ...] = ()


def _parse_slot_credentials(slot: dict[str, object], proxy_addr: str) -> tuple[str, str, str, str]:
    """Extract `(slot_id, slot_token, http_url, socks5_url)` from a `slots/ensure` payload, rewriting host:port."""
    slot_id = str(slot.get("id") or "").strip()
    if not slot_id:
        raise ProxyManagerError("proxy-manager: slot response missing 'id'")

    raw_url = str(slot.get("http_proxy_url") or slot.get("socks5_proxy_url") or "").strip()
    if not raw_url:
        raise ProxyManagerError(f"proxy-manager: slot {slot_id} response missing proxy URL")

    parsed = urlsplit(raw_url)
    username = unquote(parsed.username) if parsed.username is not None else slot_id
    password = unquote(parsed.password) if parsed.password is not None else ""
    if not password:
        raise ProxyManagerError(f"proxy-manager: slot {slot_id} response missing slot_token")

    addr = proxy_addr.strip()
    if not addr:
        if not parsed.hostname or not parsed.port:
            raise ProxyManagerError(f"proxy-manager: cannot determine Data Plane address for slot {slot_id}")
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        addr = f"{host}:{parsed.port}"

    auth = f"{quote(username, safe='')}:{quote(password, safe='')}@"
    return slot_id, password, f"http://{auth}{addr}", f"socks5://{auth}{addr}"


def _error_code_for_status(status_code: int) -> str | None:
    if status_code == 402:
        return "http_402"
    if status_code == 403:
        return "http_403"
    if status_code == 429:
        return "http_429"
    return None


def _should_report_status(status_code: int) -> bool:
    return (200 <= status_code <= 399) or status_code in (402, 403, 429)


class ProxyManagerClient:
    """Async Control Plane client + fire-and-forget L7 telemetry batcher for `proxy-manager`."""

    def __init__(
        self,
        *,
        api_url: str,
        proxy_addr: str,
        project_slug: str,
        api_key: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_url = api_url.strip().rstrip("/")
        self.proxy_addr = proxy_addr.strip()
        self.project_slug = project_slug.strip()
        self.api_key = api_key.strip()

        headers: dict[str, str] = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        self._client = httpx.AsyncClient(
            base_url=self.api_url,
            headers=headers,
            timeout=httpx.Timeout(10.0, connect=5.0),
            trust_env=False,
            transport=transport,
        )

        # Background L7 telemetry state (thread-safe so `requests` hooks in worker threads can enqueue safely).
        self._tel_lock = threading.Lock()
        self._tel_queue: deque[dict[str, str | int | float]] = deque()
        self._tel_dropped = 0
        self._tel_last_warn = 0.0
        self._tel_loop: asyncio.AbstractEventLoop | None = None
        self._tel_wake: asyncio.Event | None = None
        self._tel_task: asyncio.Task[None] | None = None

    async def healthz(self) -> dict[str, object]:
        r = await self._client.get("/healthz")
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict) or data.get("status") != "ok":
            raise ProxyManagerError(f"proxy-manager: unexpected /healthz payload: {data!r}")
        return data

    async def ensure_project(
        self,
        *,
        name: str,
        declared_domains: list[str],
        exclusive_domains: list[str] | None = None,
        default_max_accounts_per_proxy: int = 1,
        allow_direct_credentials: bool = False,
    ) -> None:
        r = await self._client.get("/api/v1/projects")
        r.raise_for_status()
        payload = r.json()
        projects = payload.get("projects", []) if isinstance(payload, dict) else []
        if any(isinstance(p, dict) and p.get("slug") == self.project_slug for p in projects):
            return

        body = {
            "slug": self.project_slug,
            "name": name,
            "declared_domains": declared_domains,
            "exclusive_domains": exclusive_domains or [],
            "default_max_accounts_per_proxy": default_max_accounts_per_proxy,
            "allow_direct_credentials": allow_direct_credentials,
        }
        create = await self._client.post("/api/v1/projects", json=body)
        if create.status_code == 409:
            # Concurrent worker startup race — project already created.
            return
        create.raise_for_status()
        log.info("proxy-manager: registered project %s (%d domains)", self.project_slug, len(declared_domains))

    async def ensure_slot(
        self,
        external_identity_id: str,
        *,
        label: str = "",
        required_tags: list[str] | None = None,
        target_domains: list[str] | None = None,
        isolation_mode: str = "shared_by_domain",
        failover_mode: str = "per_domain",
        max_accounts_per_proxy_override: int | None = None,
        pinned: bool = False,
    ) -> ProxySlot:
        body: dict[str, object] = {
            "project": self.project_slug,
            "external_identity_id": external_identity_id,
            "label": label or external_identity_id,
            "required_tags": required_tags or [],
            "target_domains": target_domains or [],
            "isolation_mode": isolation_mode,
            "failover_mode": failover_mode,
            "max_accounts_per_proxy_override": max_accounts_per_proxy_override,
            "pinned": pinned,
        }
        r = await self._client.post("/api/v1/slots/ensure", json=body)
        r.raise_for_status()
        data = r.json()
        slot_data = data.get("slot") if isinstance(data, dict) else None
        if not isinstance(slot_data, dict):
            raise ProxyManagerError(f"proxy-manager: invalid slots/ensure response for {external_identity_id}")

        primary_proxy_id = slot_data.get("primary_proxy_id")
        slot_id_raw = str(slot_data.get("id") or "")
        if primary_proxy_id is None:
            raise NoAvailableProxyError(
                f"proxy-manager: no free proxy available for {external_identity_id} (slot {slot_id_raw or '?'})"
            )

        slot_id, slot_token, http_url, socks5_url = _parse_slot_credentials(slot_data, self.proxy_addr)
        overrides = slot_data.get("domain_overrides")
        return ProxySlot(
            slot_id=slot_id,
            external_identity_id=str(slot_data.get("external_identity_id") or external_identity_id),
            project_slug=str(slot_data.get("project_slug") or self.project_slug),
            primary_proxy_id=str(primary_proxy_id),
            primary_exit_ip=str(slot_data["primary_exit_ip"]) if slot_data.get("primary_exit_ip") else None,
            slot_token=slot_token,
            http_url=http_url,
            socks5_url=socks5_url,
            domain_overrides=tuple(overrides) if isinstance(overrides, list) else (),
        )

    async def swap_slot(
        self,
        slot_id: str,
        *,
        target_proxy_id: str | None = None,
        reason: str = "bot_requested_swap",
        cancel_active_tunnels: bool = True,
    ) -> dict[str, object]:
        body = {
            "target_proxy_id": target_proxy_id,
            "reason": reason,
            "cancel_active_tunnels": cancel_active_tunnels,
        }
        r = await self._client.post(f"/api/v1/slots/{quote(slot_id, safe='')}/swap", json=body)
        r.raise_for_status()
        data = r.json()
        return data if isinstance(data, dict) else {}

    async def delete_slot(self, slot_id: str) -> None:
        r = await self._client.delete(f"/api/v1/slots/{quote(slot_id, safe='')}")
        if r.status_code == 404:
            return
        r.raise_for_status()

    # --- L7 telemetry batcher -----------------------------------------------------------------------------------

    def start_telemetry(self) -> None:
        if self._tel_task is not None and not self._tel_task.done():
            return
        self._tel_loop = asyncio.get_running_loop()
        self._tel_wake = asyncio.Event()
        self._tel_task = self._tel_loop.create_task(self._telemetry_loop(), name="proxy-manager-telemetry")

    def enqueue_telemetry(
        self,
        *,
        slot_id: str,
        domain: str,
        status_code: int,
        latency_ms: float,
        error_code: str | None = None,
    ) -> None:
        """Fire-and-forget enqueue of a single HTTP L7 telemetry event. Safe from any thread, never raises."""
        try:
            if not slot_id or not domain or not _should_report_status(status_code):
                return
            event: dict[str, str | int | float] = {
                "slot_id": slot_id,
                "domain": domain.lower().rstrip("."),
                "status_code": int(status_code),
                "latency_ms": round(max(0.0, float(latency_ms)), 2),
            }
            code = error_code if error_code is not None else _error_code_for_status(status_code)
            if code:
                event["error_code"] = code

            trigger = False
            with self._tel_lock:
                if len(self._tel_queue) >= TELEMETRY_QUEUE_MAX:
                    self._tel_queue.popleft()
                    self._tel_dropped += 1
                self._tel_queue.append(event)
                trigger = len(self._tel_queue) >= TELEMETRY_BATCH_TRIGGER

            if trigger and self._tel_loop is not None and self._tel_wake is not None:
                with suppress(RuntimeError):
                    self._tel_loop.call_soon_threadsafe(self._tel_wake.set)
        except (TypeError, ValueError, OverflowError, RuntimeError) as e:
            self._warn_telemetry(f"enqueue: {type(e).__name__}: {e}")
            return

    def _pop_batch(self, limit: int = TELEMETRY_BATCH_MAX) -> list[dict[str, str | int | float]]:
        batch: list[dict[str, str | int | float]] = []
        with self._tel_lock:
            while self._tel_queue and len(batch) < limit:
                batch.append(self._tel_queue.popleft())
        return batch

    def _warn_telemetry(self, detail: str, dropped_delta: int = 0) -> None:
        with self._tel_lock:
            self._tel_dropped += dropped_delta
            dropped = self._tel_dropped
            now = time.monotonic()
            if now - self._tel_last_warn < TELEMETRY_WARN_INTERVAL_S:
                return
            self._tel_last_warn = now
        log.warning("proxy-manager telemetry flush failed (dropped=%d): %s", dropped, redact_proxy_url(detail))

    async def flush_telemetry(self) -> int:
        sent = 0
        while True:
            batch = self._pop_batch()
            if not batch:
                return sent
            try:
                r = await self._client.post("/api/v1/telemetry/events", json={"events": batch}, timeout=5.0)
                if r.status_code >= 400:
                    self._warn_telemetry(f"HTTP {r.status_code}", dropped_delta=len(batch))
                    return sent
                sent += len(batch)
            except (httpx.HTTPError, OSError, TimeoutError) as e:
                self._warn_telemetry(f"{type(e).__name__}: {e}", dropped_delta=len(batch))
                return sent

    async def _telemetry_loop(self) -> None:
        while True:
            wake = self._tel_wake
            try:
                if wake is not None:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(wake.wait(), timeout=TELEMETRY_FLUSH_S)
                    wake.clear()
                else:
                    await asyncio.sleep(TELEMETRY_FLUSH_S)
                await self.flush_telemetry()
            except asyncio.CancelledError:
                raise
            except (httpx.HTTPError, OSError, TimeoutError, RuntimeError, ValueError, TypeError) as e:
                self._warn_telemetry(f"{type(e).__name__}: {e}")

    async def stop_telemetry(self) -> None:
        task = self._tel_task
        self._tel_task = None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self._tel_wake = None
        self._tel_loop = None
        with suppress(httpx.HTTPError, OSError, TimeoutError, RuntimeError):
            await self.flush_telemetry()

    async def aclose(self) -> None:
        await self.stop_telemetry()
        await self._client.aclose()
