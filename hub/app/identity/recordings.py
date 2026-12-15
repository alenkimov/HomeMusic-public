"""Compare evidence about a recording before choosing an action in any workflow."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from app.matching.normalize import (
    Norm,
    clean_edition_marker,
    clean_isrc,
    normalize_artist,
    normalize_title,
    same_version,
    version_kind,
)
from app.matching.score import artist_sim

SAME_AUDIO = 0.93
SIMILAR_AUDIO = 0.87
# How far apart the lengths of tracks may be, by what is asked of them — one set of names, used everywhere:
ROUNDING_S = 1  # one recording in two catalogs: each rounds its length its own way
TRACKLIST_S = 2  # one track in its place in two copies of a release (`identity.tracklists`)
SAME_RECORDING_S = 3  # one recording from any two sources (a file, a catalog, a lyrics site): beyond, another cut
CANDIDATE_S = 5  # a track worth looking at closer when a catalog is searched for one


@lru_cache(maxsize=8192)
def _title(value: str) -> Norm:
    return normalize_title(value)


@lru_cache(maxsize=8192)
def _artist(value: str) -> Norm:
    return normalize_artist(value)


@dataclass(frozen=True, slots=True)
class Recording:
    title: str = ""
    artists: tuple[str, ...] = ()
    refs: frozenset[str] = frozenset()
    artist_refs: frozenset[str] = frozenset()
    codes: frozenset[str] = frozenset()
    version: str | None = None
    explicit: bool | None = None
    duration: float | None = None
    # who it is credited to, as the Hub knows them (`artists.Reader.credited`): one artist here under the names the
    # catalogs part them by («Auktyon», «АукцЫон») — said where it is known, then it decides over the names
    people: frozenset[str] = frozenset()
    source: str = ""


@dataclass(frozen=True, slots=True)
class Comparison:
    conflicts: tuple[str, ...]
    same_ref: bool
    same_code: bool
    title_matches: bool
    artist_similarity: float
    duration_delta: float | None
    sound: float | None

    @property
    def same_names(self) -> bool:
        return self.title_matches and self.artist_similarity == 1

    @property
    def same_sound(self) -> bool:
        return not self.conflicts and self.sound is not None and self.sound >= SAME_AUDIO

    @property
    def same_recording(self) -> bool:
        return not self.conflicts and (
            self.same_ref or (self.artist_similarity == 1 and self.same_code)
            or (self.same_names and self.same_sound)
        )


def version_of(recording: Recording) -> str | None:
    return recording.version or _title(recording.title).version


def compare(
    left: Recording, right: Recording, *, tolerance: float = SAME_RECORDING_S, sound: float | None = None,
    combined_credits: bool = False,
) -> Comparison:
    title_a, title_b = _title(left.title), _title(right.title)
    codes_a, codes_b = ({code for value in row.codes if (code := clean_isrc(value))} for row in (left, right))
    same_ref = bool(left.refs & right.refs)
    same_code = bool(codes_a & codes_b)
    same_artist = bool(left.artist_refs & right.artist_refs) or bool(left.people & right.people)
    artist_similarity = max((artist_sim(_artist(a), _artist(b)) for a in left.artists for b in right.artists), default=0.0)
    if same_artist or (same_code and combined_credits):
        artist_similarity = 1.0
    duration = abs(left.duration - right.duration) if left.duration and right.duration else None
    version_a, version_b = version_of(left), version_of(right)
    explicit_a = left.explicit if left.explicit is not None else clean_edition_marker(left.title)
    explicit_b = right.explicit if right.explicit is not None else clean_edition_marker(right.title)
    conflicts = []
    if codes_a and codes_b and not same_code:
        conflicts.append("isrc")
    if explicit_a is not None and explicit_b is not None and explicit_a != explicit_b:
        conflicts.append("explicit")
    if not same_version(version_a, version_b) or (
        version_a and version_b and not version_kind(version_a) and not version_kind(version_b)
        and left.version and right.version and version_a.casefold() != version_b.casefold()
    ):
        conflicts.append("version")
    artist_sources_a = {ref.partition(":")[0] for ref in left.artist_refs}
    artist_sources_b = {ref.partition(":")[0] for ref in right.artist_refs}
    if not same_artist and not same_ref and artist_sources_a & artist_sources_b:
        conflicts.append("artist_ref")
    if duration is not None and duration > tolerance:
        conflicts.append("duration")
    if sound is not None and sound < SAME_AUDIO:
        conflicts.append("sound")
    title_matches = bool(not title_a.truncated and not title_b.truncated and title_a.text and (
        title_a.text == title_b.text or (title_a.latin and title_a.latin == title_b.latin)
    ))
    return Comparison(tuple(conflicts), same_ref, same_code, title_matches, artist_similarity, duration, sound)
