"""NDJSON responses that report source activity while a request is running."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.catalog.asking import EmitProgress

log = logging.getLogger(__name__)


def progress_stream(work: Callable[[EmitProgress], Awaitable[BaseModel]], error: str) -> StreamingResponse:
    async def events():
        queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()

        def emit(kind: str, data: object) -> None:
            queue.put_nowait((kind, data))

        async def run() -> None:
            try:
                result = await work(emit)
            except HTTPException as exc:
                emit("error", exc.detail if isinstance(exc.detail, str) else error)
            except Exception:
                log.exception("progress stream failed")
                emit("error", error)
            else:
                emit("done", result)

        task = asyncio.create_task(run())
        try:
            while True:
                kind, data = await queue.get()
                if isinstance(data, BaseModel):
                    data = data.model_dump(mode="json")
                yield json.dumps({"type": kind, "data": data}, ensure_ascii=False) + "\n"
                if kind in ("done", "error"):
                    break
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(events(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"})


