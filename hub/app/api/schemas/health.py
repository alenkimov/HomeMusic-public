"""How the outside services the Hub relies on are doing."""

from __future__ import annotations

from datetime import date, datetime

from app.schema import Schema


class HitmozHealthOut(Schema):
    """The domain of hitmoz the Hub uses, as last checked (`HitmozProvider.health`)."""

    ok: bool
    provider: str | None = None
    domain: str | None = None
    base_url: str | None = None
    configured: str | None = None
    latency_ms: float | None = None
    checked_at: datetime | None = None
    error: str | None = None


class HealthProvidersOut(Schema):
    hitmoz_domain: HitmozHealthOut | None = None
    search: dict[str, str] = {}  # provider -> "ok (n)" / "EMPTY …" / "error: …" (`smoke_test_providers`)


class HealthOut(Schema):
    ok: bool
    navidrome: bool
    providers: HealthProvidersOut | None = None  # the admin's full check only
    version: str = "0.1.0"
    today: date | None = None
    # id of the PWA build the Hub serves (index.html <meta name="hm-build">); pages compare it with their own
    web_build: str | None = None
    capabilities: list[str] = ["typed_favorites_v1", "favorite_compensation_chains_v1",
                               "listening_checkpoints_v1", "launch_events_v1", "wave_origin_v1", "smart_shuffle_v1"]
