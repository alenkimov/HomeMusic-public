"""What makes two names one name, one way for everybody who compares.

- `key` — the name as it is spelt, its letters' case and its spaces aside («Хвост» and «хвост »);
- `folded` — as it reads in Latin letters without punctuation («ЛСП» and «LSP», «Деньги» and «Den'gi»);
- `title` — a release's or a song's name without what tells its version or guests («Hello (Live)» → «hello»),
  and `version` — that version («live»), which two names of one recording must agree on.
"""

from __future__ import annotations

from app.library.artists import fold, key
from app.matching.normalize import normalize_title

__all__ = ["folded", "key", "title", "version"]


def folded(name: str | None) -> str:
    return fold(name)


def title(name: str | None) -> str:
    return normalize_title(name).text


def version(name: str | None) -> str:
    return normalize_title(name).version
