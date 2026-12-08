"""Nightly AI classification of unknown raw tags accumulated in `tag_aliases` (`status='pending'`).

Each unknown raw token is sent to the LLM at most once (up to 60 per batch via `app.tidy.ai.ask`). Valid canonical
mappings are permanently cached as `status='mapped'`; noise, artist names, or uncertain items are cached as
`status='ignored'` so the same token never triggers another LLM call.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import tag_taxonomy, tags
from app.models.base import utcnow
from app.models.tags import TagAlias
from app.models.tidy import TidyAsked
from app.tidy import ai

log = logging.getLogger(__name__)
MAX_PER_RUN = 120


async def resolve_unknown_tags(s: AsyncSession, budget: ai.Budget | None, *, limit: int = MAX_PER_RUN) -> int:
    """Resolve pending `tag_aliases` via the tidy AI budget and re-sync tags if any new mapping was learned."""
    if budget is None or not budget.left or not ai.available():
        return 0
    pending = list((await s.execute(
        select(TagAlias)
        .where(TagAlias.status == "pending")
        .order_by(TagAlias.seen_count.desc(), TagAlias.raw_key.asc())
        .limit(limit)
    )).scalars())
    if not pending:
        return 0

    questions: list[dict[str, object]] = [
        {"id": idx, "tag": row.sample, "tracks": row.seen_count}
        for idx, row in enumerate(pending)
    ]
    answers = await ai.ask(s, budget, "tag_map", questions)
    by_id = {int(item["id"]): item for item in answers if isinstance(item.get("id"), int)}

    asked_keys = {idx: ai.asked_key("tag_map", q) for idx, q in enumerate(questions)}
    seen_asked = set((await s.execute(
        select(TidyAsked.key).where(TidyAsked.key.in_(list(asked_keys.values())))
    )).scalars())

    now = utcnow()
    mapped = 0
    ignored = 0
    for idx, row in enumerate(pending):
        item = by_id.get(idx)
        if item is not None:
            valid: list[dict[str, str]] = []
            seen_targets: set[tag_taxonomy.TagTarget] = set()
            if item.get("sure"):
                raw_targets = item.get("targets")
                if isinstance(raw_targets, list):
                    for entry in raw_targets[:3]:
                        if not isinstance(entry, dict):
                            continue
                        target = tag_taxonomy.canonical_name(
                            str(entry.get("group") or ""), str(entry.get("name") or "")
                        )
                        if target is not None and target not in seen_targets:
                            seen_targets.add(target)
                            valid.append({"group": target[0], "name": target[1]})
            if valid:
                row.targets_json = valid
                row.status = "mapped"
                row.by = "ai"
                row.updated_at = now
                mapped += 1
            elif asked_keys[idx] in seen_asked:
                row.targets_json = []
                row.status = "ignored"
                row.by = "ai"
                row.updated_at = now
                ignored += 1
        elif asked_keys[idx] in seen_asked:
            row.targets_json = []
            row.status = "ignored"
            row.by = "ai"
            row.updated_at = now
            ignored += 1

    if mapped or ignored:
        await s.flush()
    if mapped:
        await tags.sync(s)
    if mapped or ignored:
        log.info("tidy: resolved %s unknown raw tags (%s mapped, %s ignored)", mapped + ignored, mapped, ignored)
    return mapped + ignored
