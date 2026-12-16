"""Evidence that two catalog records describe the same recording."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from app.catalog.credits import contains_multiple_credits
from app.catalog.models import CatalogTrack
from app.identity.recordings import CANDIDATE_S, SAME_RECORDING_S, TRACKLIST_S, Comparison, Recording, compare
from app.identity.tracklists import pair_positions_matrix
from app.matching.normalize import Norm, clean_isrc, effective_explicit, normalize_title, same_version, version_kind

_DISTINCT_CUT_RE = re.compile(r"\b(mono|stereo|take\s*\d+|takes?\s*\d+[-–]\d+)\b", re.I)
_DERIVATIVE_CUT_KINDS = frozenset({"sped up", "slowed", "instrumental", "a cappella", "karaoke", "8d", "bass boosted"})


def edition_version(track: CatalogTrack) -> str | None:
    return version_kind(normalize_title(track.title).version)


def _distinct_cut_markers(title: str) -> frozenset[str]:
    return frozenset(" ".join(m.group(1).casefold().split()) for m in _DISTINCT_CUT_RE.finditer(title))


def recording(track: Any, *, credited: Sequence[str] = (), refs: Sequence[str] = (),
              codes: Sequence[str] = (), people: Any = None) -> Recording:
    spotify = getattr(track, "spotify_id", None)
    refs = (*refs, getattr(track, "ref", None), getattr(track, "verified_audio_ref", None),
            f"sp:{spotify}" if spotify else None)
    artist_refs = (*getattr(track, "artist_refs", ()), getattr(track, "artist_ref", None))
    source = str(getattr(track, "source", "") or "")
    return Recording(
        title=track.title, artists=tuple(credited or getattr(track, "artists", None) or (track.artist,)),
        refs=frozenset(r for r in refs if r), artist_refs=frozenset(r for r in artist_refs if r),
        codes=frozenset(code for code in (*codes, getattr(track, "isrc", None)) if code),
        version=getattr(track, "version", None), explicit=getattr(track, "explicit", None), duration=track.duration_s,
        people=frozenset(people.credited(track)) if people is not None else frozenset(),
        source=source if source in ("dz", "sp", "am", "ym") else "",
    )


def compare_recordings(left: Recording, right: Recording, *, tolerance: float = SAME_RECORDING_S) -> Comparison:
    """Compare two prebuilt `Recording` descriptors (avoiding repeated `Recording` allocation on hot loops)."""
    combined = bool(left.codes and right.codes) and (
        any(contains_multiple_credits(name, list(right.artists)) for name in left.artists)
        or any(contains_multiple_credits(name, list(left.artists)) for name in right.artists)
    )
    return compare(left, right, tolerance=tolerance, combined_credits=combined)


def recording_evidence(a: Any, b: Any, *, credited: Sequence[str] = (), tolerance: float = SAME_RECORDING_S,
                       people: Any = None) -> Comparison:
    """`people`: the Hub's `artists.Reader` of the two — who they are credited to decides, not their names."""
    return compare_recordings(recording(a, credited=credited, people=people), recording(b, people=people),
                              tolerance=tolerance)


def same_recording(a: Any, b: Any) -> bool:
    evidence = recording_evidence(a, b)
    album_a = getattr(a, "album_title", None) or getattr(a, "album", None)
    album_b = getattr(b, "album_title", None) or getattr(b, "album", None)
    return evidence.same_recording or bool(
        not evidence.conflicts and evidence.same_names and evidence.duration_delta is not None
        and album_a and album_b and (
            normalize_title(album_a).text == normalize_title(album_b).text
            or (normalize_title(album_a).latin and normalize_title(album_a).latin == normalize_title(album_b).latin)
        )
    )


def matched_track(track: Any, candidates: list[CatalogTrack]) -> CatalogTrack | None:
    matches = {t.ref: t for t in candidates if same_recording(track, t)}
    return next(iter(matches.values())) if len(matches) == 1 else None


def _compiled(track: CatalogTrack, people: object) -> tuple[str | None, Recording, Norm, frozenset[str], frozenset[str]]:
    rec = recording(track, people=people)
    codes = frozenset(c for raw in rec.codes if (c := clean_isrc(raw)))
    return edition_version(track), rec, normalize_title(track.title), codes, _distinct_cut_markers(track.title)


def _compiled_weight(
    left: tuple[str | None, Recording, Norm, frozenset[str], frozenset[str]],
    right: tuple[str | None, Recording, Norm, frozenset[str], frozenset[str]],
    *,
    allow_reissue_isrc: bool = False,
) -> int:
    ev_a, rec_a, title_a, codes_a, cuts_a = left
    ev_b, rec_b, title_b, codes_b, cuts_b = right
    same_ref = bool(rec_a.refs & rec_b.refs)
    same_code = bool(codes_a & codes_b)
    if same_ref:
        return 100
    if same_code:
        # Identical ISRC is the same master recording unless one side is a distinct derivative cut
        # (e.g. sped up / instrumental) or their durations disagree beyond rounding tolerance.
        if ev_a != ev_b:
            if ev_a in _DERIVATIVE_CUT_KINDS or ev_b in _DERIVATIVE_CUT_KINDS:
                return 0
            if rec_a.duration and rec_b.duration and abs(rec_a.duration - rec_b.duration) > CANDIDATE_S:
                return 0
        if allow_reissue_isrc:
            return 80
        if (rec_a.people and rec_b.people and (rec_a.people & rec_b.people)) or not (rec_a.artists and rec_b.artists):
            return 80
        combined = (
            any(contains_multiple_credits(name, list(rec_b.artists)) for name in rec_a.artists)
            or any(contains_multiple_credits(name, list(rec_a.artists)) for name in rec_b.artists)
        )
        ev = compare(rec_a, rec_b, tolerance=SAME_RECORDING_S, combined_credits=combined)
        return 80 if ev.artist_similarity >= 0.85 else 0
    if ev_a != ev_b:
        return 0
    if cuts_a and cuts_b and cuts_a != cuts_b:
        return 0
    if title_a.truncated or title_b.truncated or not title_a.text:
        return 0
    if title_a.text != title_b.text and (not title_a.latin or title_a.latin != title_b.latin):
        return 0
    combined = bool(codes_a and codes_b) and (
        any(contains_multiple_credits(name, list(rec_b.artists)) for name in rec_a.artists)
        or any(contains_multiple_credits(name, list(rec_a.artists)) for name in rec_b.artists)
    )
    tol = CANDIDATE_S if allow_reissue_isrc else SAME_RECORDING_S
    evidence = compare(rec_a, rec_b, tolerance=tol, combined_credits=combined)
    conflicts = set(evidence.conflicts)
    if allow_reissue_isrc:
        # Different editions of the same album (original vs remaster/reissue) often receive new ISRCs
        # and slightly different artist_ref lists while sharing title, version, artist, and duration.
        conflicts.discard("isrc")
        if "explicit" in conflicts:
            ea = effective_explicit(rec_a.source, rec_a.explicit, rec_a.title)
            eb = effective_explicit(rec_b.source, rec_b.explicit, rec_b.title)
            if ea is None or eb is None or ea == eb:
                conflicts.discard("explicit")
        if evidence.artist_similarity >= 0.85 or (rec_a.people and rec_b.people and (rec_a.people & rec_b.people)):
            conflicts.discard("artist_ref")
    if conflicts:
        return 0
    if not same_version(rec_a.version or title_a.version, rec_b.version or title_b.version):
        return 0
    artist_ok = (
        evidence.artist_similarity >= 0.85
        or bool(rec_a.people and rec_b.people and (rec_a.people & rec_b.people))
        or (not rec_a.artists or not rec_b.artists)
    )
    if not artist_ok:
        return 0
    if allow_reissue_isrc:
        if evidence.duration_delta is None or evidence.duration_delta <= tol:
            delta = 2 if evidence.duration_delta is None else evidence.duration_delta
            base = 40 - 4 * min(int(delta), 5)
            if not (codes_a and codes_b):
                base += 2
            if rec_a.title.casefold() == rec_b.title.casefold():
                base += 1
            return base
        return 0
    if evidence.same_recording:
        return 12 if evidence.same_ref else 8
    if evidence.same_names and evidence.duration_delta is not None and evidence.duration_delta <= TRACKLIST_S:
        return 2 if evidence.duration_delta == 0 else 1
    return 0


def edition_weight(a: CatalogTrack, b: CatalogTrack, people: Any = None, *, allow_reissue_isrc: bool = False) -> int:
    return _compiled_weight(_compiled(a, people), _compiled(b, people), allow_reissue_isrc=allow_reissue_isrc)


def edition_weights_matrix(
    left: Sequence[CatalogTrack], right: Sequence[CatalogTrack], people: object = None,
    *, allow_reissue_isrc: bool = False,
) -> list[list[int]]:
    """Precompile both tracklists once and compute their exact `edition_weight` matrix."""
    c_left = [_compiled(t, people) for t in left]
    c_right = [_compiled(t, people) for t in right]
    return [[_compiled_weight(a, b, allow_reissue_isrc=allow_reissue_isrc) for b in c_right] for a in c_left]


def edition_pairs(left: Sequence[CatalogTrack], right: Sequence[CatalogTrack], people: Any = None) -> tuple[tuple[int, int], ...]:
    return pair_positions_matrix(edition_weights_matrix(left, right, people))


def match_edition_tracks(
    left: Sequence[CatalogTrack], right: Sequence[CatalogTrack], people: object = None,
    *, allow_reissue_isrc: bool = True,
) -> tuple[tuple[int, int], ...]:
    """Global order-independent 1-to-1 matching of tracks across editions of one release:
    `same_ref -> same_ISRC -> (title.latin, version, artist, duration <= 5s)`."""
    if not left or not right:
        return ()
    weights = edition_weights_matrix(left, right, people, allow_reissue_isrc=allow_reissue_isrc)
    scored = [
        (w, -abs(i - j), -i, -j, i, j)
        for i, row in enumerate(weights)
        for j, w in enumerate(row)
        if w > 0
    ]
    scored.sort(reverse=True)
    used_left: set[int] = set()
    used_right: set[int] = set()
    pairs: list[tuple[int, int]] = []
    for _, _, _, _, i, j in scored:
        if i in used_left or j in used_right:
            continue
        used_left.add(i)
        used_right.add(j)
        pairs.append((i, j))
    return tuple(pairs)
