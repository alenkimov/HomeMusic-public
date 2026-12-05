"""What answers of many parts of the API share: an action done, a count."""

from __future__ import annotations

from app.schema import Schema


class OkOut(Schema):
    """An action done: nothing more to say of it."""

    ok: bool = True


class CountOut(Schema):
    count: int  # how many it took


class RemovedOut(Schema):
    removed: int  # how many went


class QueuedOut(Schema):
    queued: int  # how many were put in line
