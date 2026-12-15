"""Evidence that two catalog records describe the same recording."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.catalog.credits import contains_multiple_credits
from app.catalog.models import CatalogTrack
from app.identity.recordings import SAME_RECORDING_S, TRACKLIST_S, Comparison, Recording, compare
from app.identity.tracklists import pair_positions_matrix
from app.matching.normalize import Norm, clean_isrc, normalize_title, version_kind


def edition_version(track: CatalogTrack) -> str | None:
    return (version_kind(normalize_title(track.title).version)
            or version_kind(normalize_title(track.album_title).version))


def recording(track: Any, *, credited: Sequence[str] = (), refs: Sequence[str] = (),
              codes: Sequence[str] = (), people: Any = None) -> Recording:
    spotify = getattr(track, "spotify_id", None)
    refs = (*refs, getattr(track, "ref", None), getattr(track, "verified_audio_ref", None),
            f"sp:{spotify}" if spotify else None)
    artist_refs = (*getattr(track, "artist_refs", ()), getattr(track, "artist_ref", None))
    return Recording(
        title=track.title, artists=tuple(credited or getattr(track, "artists", None) or (track.artist,)),
        refs=frozenset(r for r in refs if r), artist_refs=frozenset(r for r in artist_refs if r),
        codes=frozenset(code for code in (*codes, getattr(track, "isrc", None)) if code),
        version=getattr(track, "version", None), explicit=getattr(track, "explicit", None), duration=track.duration_s,
        people=frozenset(people.credited(track)) if people is not None else frozenset(),
    )


def recording_evidence(a: Any, b: Any, *, credited: Sequence[str] = (), tolerance: float = SAME_RECORDING_S,
                       people: Any = None) -> Comparison:
    """`people`: the Hub's `artists.Reader` of the two — who they are credited to decides, not their names."""
    left, right = recording(a, credited=credited, people=people), recording(b, people=people)
    combined = bool(left.codes and right.codes) and (
        any(contains_multiple_credits(name, right.artists) for name in left.artists)
        or any(contains_multiple_credits(name, left.artists) for name in right.artists)
    )
    return compare(left, right, tolerance=tolerance, combined_credits=combined)


def same_recording(a: Any, b: Any) -> bool:
    evidence = recording_evidence(a, b)
    album_a = getattr(a, "album_title", None) or getattr(a, "album", None)
    album_b = getattr(b, "album_title", None) or getattr(b, "album", None)
    return evidence.same_recording or bool(
        not evidence.conflicts and evidence.same_names and evidence.duration_delta is not None
        and album_a and album_b and normalize_title(album_a).text == normalize_title(album_b).text
    )


def matched_track(track: Any, candidates: list[CatalogTrack]) -> CatalogTrack | None:
    matches = {t.ref: t for t in candidates if same_recording(track, t)}
    return next(iter(matches.values())) if len(matches) == 1 else None


def _compiled(track: CatalogTrack, people: object) -> tuple[str | None, Recording, Norm, frozenset[str]]:
    rec = recording(track, people=people)
    codes = frozenset(c for raw in rec.codes if (c := clean_isrc(raw)))
    return edition_version(track), rec, normalize_title(track.title), codes


def _compiled_weight(
    left: tuple[str | None, Recording, Norm, frozenset[str]],
    right: tuple[str | None, Recording, Norm, frozenset[str]],
) -> int:
    ev_a, rec_a, title_a, codes_a = left
    ev_b, rec_b, title_b, codes_b = right
    if ev_a != ev_b:
        return 0
    # Fast exact reject: `edition_weight` requires `same_ref`, `same_code`, or `title_matches`.
    if not (rec_a.refs & rec_b.refs) and not (codes_a & codes_b):
        if title_a.truncated or title_b.truncated or not title_a.text:
            return 0
        if title_a.text != title_b.text and (not title_a.latin or title_a.latin != title_b.latin):
            return 0
    combined = bool(codes_a and codes_b) and (
        any(contains_multiple_credits(name, list(rec_b.artists)) for name in rec_a.artists)
        or any(contains_multiple_credits(name, list(rec_a.artists)) for name in rec_b.artists)
    )
    evidence = compare(rec_a, rec_b, tolerance=SAME_RECORDING_S, combined_credits=combined)
    if evidence.conflicts:
        return 0
    if evidence.same_recording:
        return 12 if evidence.same_ref else 8
    if evidence.same_names and evidence.duration_delta is not None and evidence.duration_delta <= TRACKLIST_S:
        return 2 if evidence.duration_delta == 0 else 1
    return 0


def edition_weight(a: CatalogTrack, b: CatalogTrack, people: Any = None) -> int:
    return _compiled_weight(_compiled(a, people), _compiled(b, people))


def edition_weights_matrix(
    left: Sequence[CatalogTrack], right: Sequence[CatalogTrack], people: object = None,
) -> list[list[int]]:
    """Precompile both tracklists once and compute their exact `edition_weight` matrix."""
    c_left = [_compiled(t, people) for t in left]
    c_right = [_compiled(t, people) for t in right]
    return [[_compiled_weight(a, b) for b in c_right] for a in c_left]


def edition_pairs(left: Sequence[CatalogTrack], right: Sequence[CatalogTrack], people: Any = None) -> tuple[tuple[int, int], ...]:
    return pair_positions_matrix(edition_weights_matrix(left, right, people))
