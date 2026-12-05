"""What was picked to play an address, remembered: the key it is kept under in the catalog's cache, and when a
recording was last looked for (`app.listen` picks)."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import utcnow
from app.models.catalog import CatalogCache

MISSING_RECORDING = "unavailable"


def pick_key(ref: str) -> str:
    return f"listen:{ref}"


async def recording_checks(s: AsyncSession, refs: list[str]) -> dict[str, tuple[datetime, bool]]:
    """The time and availability from each address's last unexpired recording search."""
    keys = {pick_key(ref): ref for ref in refs}
    batch = list(keys)
    now = utcnow()
    kind = CatalogCache.payload_json["v"]["kind"].as_string()
    checks = {}
    for i in range(0, len(batch), 500):
        rows = await s.execute(select(CatalogCache.key, CatalogCache.fetched_at, CatalogCache.ttl_s, kind).where(
            CatalogCache.key.in_(batch[i:i + 500]),
            kind.in_(("full", MISSING_RECORDING)),
        ))
        checks.update({keys[key]: (at, result == "full") for key, at, ttl, result in rows
                       if at + timedelta(seconds=ttl) >= now})
    return checks
