"""TTL cache for catalog/search responses in the `catalog_cache` table."""

from __future__ import annotations

import contextvars
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app import checks
from app.catalog.models import CatalogNotFound
from app.db import session_scope
from app.models.base import utcnow
from app.models.catalog import CatalogCache


async def cache_get(key: str, *, allow_expired: bool = False) -> Any | None:
    async with session_scope() as s:
        row = await s.get(CatalogCache, key)
        if row is None:
            return None
        if not allow_expired and row.fetched_at + timedelta(seconds=row.ttl_s) < utcnow():
            return None
        return row.payload_json.get("v")


async def cache_set(key: str, value: Any, ttl_s: int) -> None:
    # upsert: concurrent producers of the same key (e.g. gathered page fetches) must not collide
    row = {"key": key, "payload_json": {"v": value}, "ttl_s": ttl_s, "fetched_at": utcnow()}
    stmt = insert(CatalogCache).values(**row)
    stmt = stmt.on_conflict_do_update(index_elements=[CatalogCache.key], set_={k: stmt.excluded[k] for k in row if k != "key"})
    async with session_scope() as s:
        await s.execute(stmt)


async def cache_put(s, key: str, value: Any, ttl_s: int) -> None:
    """`cache_set` within the caller's transaction: one that has written already is the database's only writer, and
    a write beside it would wait for it in vain."""
    row = {"key": key, "payload_json": {"v": value}, "ttl_s": ttl_s, "fetched_at": utcnow()}
    stmt = insert(CatalogCache).values(**row)
    await s.execute(stmt.on_conflict_do_update(index_elements=[CatalogCache.key],
                                               set_={k: stmt.excluded[k] for k in row if k != "key"}))


async def cache_set_many(values: dict[str, Any], ttl_s: int) -> None:
    """Several keys in one transaction (`cache_set` each)."""
    if not values:
        return
    now = utcnow()
    rows = [{"key": k, "payload_json": {"v": v}, "ttl_s": ttl_s, "fetched_at": now} for k, v in values.items()]
    stmt = insert(CatalogCache)
    stmt = stmt.on_conflict_do_update(index_elements=[CatalogCache.key],
                                      set_={k: stmt.excluded[k] for k in ("payload_json", "ttl_s", "fetched_at")})
    async with session_scope() as s:
        await s.execute(stmt, rows)


async def cache_delete(key: str) -> None:
    async with session_scope() as s:
        await s.execute(delete(CatalogCache).where(CatalogCache.key == key))


async def drop_artist_pages(s, *artist_ids: int) -> None:
    """Invalidate cached `artistpage:<id>` entries inside the caller's transaction."""
    keys = [f"artistpage:{ident}" for ident in dict.fromkeys(artist_ids) if ident]
    if keys:
        await s.execute(delete(CatalogCache).where(CatalogCache.key.in_(keys)))


# the nightly check of the services (`app.checks.probes`) reads anew what it asks: the service, not the cache
fresh: contextvars.ContextVar[bool] = contextvars.ContextVar("catalog_fresh", default=False)


async def cached(key: str, ttl_s: int, producer: Callable[[], Awaitable[Any]]) -> Any:
    """Return the cached JSON-able value or produce, store and return it. None results are not cached. What is
    read anew is the check of its catalog (`app.checks`): it worked, with the fields it came with, or it failed."""
    if not fresh.get():
        hit = await cache_get(key)
        if hit is not None:
            return hit
    value = await produced(key, producer)
    if value is not None:
        await cache_set(key, value, ttl_s)
    return value


async def produced(key: str, producer: Callable[[], Awaitable[Any]]) -> Any:
    """`producer()`, its result noted as the check of the record's catalog (`app.checks`). A record the catalog has
    not got is no failure of it."""

    check = checks.check_of_cache_key(key)
    if check is None:
        return await producer()
    t0 = time.monotonic()
    try:
        value = await producer()
    except CatalogNotFound:
        raise
    except Exception as e:
        checks.note(check, False, checks.error_words(e), int((time.monotonic() - t0) * 1000))
        raise
    if value:  # nothing found tells nothing
        checks.note(check, True, None, int((time.monotonic() - t0) * 1000))
        if checks.should_observe_cache_key(key):
            checks.observe(check, value)
    return value


async def cache_purge_expired() -> int:
    async with session_scope() as s:
        rows = (await s.execute(select(CatalogCache.key, CatalogCache.fetched_at, CatalogCache.ttl_s))).all()
        now = utcnow()
        dead = [k for k, at, ttl in rows if at + timedelta(seconds=ttl) < now]
        if dead:
            await s.execute(delete(CatalogCache).where(CatalogCache.key.in_(dead)))
        return len(dead)
