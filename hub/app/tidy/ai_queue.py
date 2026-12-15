"""Micro-batch buffer (`tidy_ai_queue`) for single-item real-time Tidy AI questions.

Single-track events (`tidy_recording`) enqueue their LLM questions here instead of paying ~1 000 system/schema
tokens per single-item HTTP request. Deduplicated by `ai.asked_key(task, question)`, and drained in batches of
40–60 items by `app.tidy.ai_flush` (both on a background timer and during `tidy_scan`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import utcnow
from app.models.tidy import TidyAiQueue
from app.tidy import ai

FLUSH_MIN_BATCH = 40
FLUSH_MAX_AGE_S = 300


async def enqueue(
    s: AsyncSession,
    task: str,
    items: Sequence[tuple[str, int, Mapping[str, object], Mapping[str, object]]],
) -> int:
    """Buffer `(subject_type, subject_id, question, meta)` items not yet answered in `tidy_asked`.

    Returns how many new rows were queued.
    """
    if not items or not ai.available():
        return 0
    raw_questions = [dict(q) for _, _, q, _ in items]
    todo_questions = await ai.unasked(s, task, raw_questions)
    todo_keys = {ai.asked_key(task, q) for q in todo_questions}
    if not todo_keys:
        return 0
    now = utcnow()
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    for subject_type, subject_id, question, meta in items:
        q_dict = dict(question)
        key = ai.asked_key(task, q_dict)
        if key not in todo_keys or key in seen:
            continue
        seen.add(key)
        rows.append({
            "asked_key": key,
            "task": task[:32],
            "subject_type": subject_type[:16],
            "subject_id": subject_id,
            "question_json": {k: v for k, v in q_dict.items() if k != "id"},
            "meta_json": dict(meta),
            "created_at": now,
        })
    if not rows:
        return 0
    added = 0
    for start in range(0, len(rows), 200):
        res = await s.execute(
            insert(TidyAiQueue)
            .values(rows[start : start + 200])
            .on_conflict_do_nothing(index_elements=[TidyAiQueue.asked_key])
            .returning(TidyAiQueue.asked_key)
        )
        added += len(res.all())
    await s.flush()
    return added
