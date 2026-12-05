"""Files uploaded by the user, waiting in the staging area (`staging_dir/uploads/<user>`) until they are taken into
the library or thrown away."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from app.config import get_settings


def staging(user_id: int | None = None) -> Path:
    """Where uploads wait: all of them, or the user's."""
    root = get_settings().staging_dir / "uploads"
    return root if user_id is None else root / str(user_id)


def purge_stale(days: int = 7) -> int:
    """Remove staged upload files never committed (called by the daily housekeeping)."""
    root = staging()
    if not root.is_dir():
        return 0
    cutoff = time.time() - days * 86400
    n = 0
    for p in root.rglob("*"):
        if p.is_file() and p.stat().st_mtime < cutoff:
            p.unlink(missing_ok=True)
            n += 1
    shutil.rmtree(root / "_tmp", ignore_errors=True)
    return n
