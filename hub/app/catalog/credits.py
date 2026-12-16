"""Reconcile credits supplied for a recording by different catalogs."""

import re
import unicodedata
from functools import lru_cache

from app.catalog.models import CatalogTrack

_CREDIT_NOISE_RE = re.compile(r"\b(?:feat|ft|featuring|with|x)\b|×")
_NON_WORD_RE = re.compile(r"[^\w]+")


@lru_cache(maxsize=16384)
def _key(name: str) -> str:
    text = unicodedata.normalize("NFKC", name).casefold()
    text = _CREDIT_NOISE_RE.sub("", text)
    return _NON_WORD_RE.sub("", text)


def names(track: CatalogTrack) -> list[str]:
    return track.artists or ([track.artist] if track.artist else [])


def contains_multiple_credits(name: str, credited: list[str]) -> bool:
    """A combined credit agrees with two or more separately supplied names, in order."""
    joined = _key(name)
    pieces = [k for part in credited if (k := _key(part))]
    for start in range(len(pieces) - 1):
        for end in range(start + 2, len(pieces) + 1):
            if joined == "".join(pieces[start:end]):
                return True
    return False


def preferred(group: list[CatalogTrack]) -> CatalogTrack:
    """Choose credits for records already confirmed to represent the same recording."""
    def rank(row: CatalogTrack) -> tuple[int, int, int]:
        credited = names(row)
        others = [names(t) for t in group if t is not row]
        combined = sum(any(contains_multiple_credits(name, parts) for parts in others) for name in credited)
        separate = len({k for n in credited if (k := _key(n))}) - combined
        return -combined, separate, len({ref for ref in row.artist_refs if ref})

    return max(group, key=rank)
