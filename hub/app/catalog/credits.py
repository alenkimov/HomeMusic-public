"""Reconcile credits supplied for a recording by different catalogs."""

import re
import unicodedata

from app.catalog.models import CatalogTrack


def _key(name: str) -> str:
    text = unicodedata.normalize("NFKC", name).casefold()
    text = re.sub(r"\b(?:feat|ft|featuring|with|x)\b|×", "", text)
    return re.sub(r"[^\w]+", "", text)


def names(track: CatalogTrack) -> list[str]:
    return track.artists or ([track.artist] if track.artist else [])


def contains_multiple_credits(name: str, credited: list[str]) -> bool:
    """A combined credit agrees with two or more separately supplied names, in order."""
    joined = _key(name)
    pieces = [_key(part) for part in credited if _key(part)]
    for start in range(len(pieces) - 1):
        for end in range(start + 2, len(pieces) + 1):
            if joined == "".join(pieces[start:end]):
                return True
    return False


def combined_credit(a: CatalogTrack, b: CatalogTrack) -> bool:
    return any(contains_multiple_credits(n, names(b)) for n in names(a)) or any(
        contains_multiple_credits(n, names(a)) for n in names(b)
    )


def preferred(group: list[CatalogTrack]) -> CatalogTrack:
    """Choose credits for records already confirmed to represent the same recording."""
    def rank(row: CatalogTrack) -> tuple[int, int, int]:
        credited = names(row)
        others = [names(t) for t in group if t is not row]
        combined = sum(any(contains_multiple_credits(name, parts) for parts in others) for name in credited)
        separate = len({_key(n) for n in credited if _key(n)}) - combined
        return -combined, separate, len({ref for ref in row.artist_refs if ref})

    return max(group, key=rank)
