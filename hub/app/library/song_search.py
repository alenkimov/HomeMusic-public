"""The library's songs a query finds, by every name a track, its artists and its album go by."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from sqlalchemy import ColumnElement, exists, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import album_names
from app.library.artists import fold
from app.matching.search_keys import fuzzy_word_edits, swap_keyboard_layout
from app.models.artists import ArtistName, TrackArtist
from app.models.library import AlbumName, Track, TrackFile, TrackName

_CHUNK = 2000
_FUZZY_CANDIDATE_CAP = 400
_MatchedRow = tuple[int, str, str, str | None, int | None, str | None]


def _word_matches(word: str) -> ColumnElement[bool]:
    return or_(
        Track.search_folded.contains(word, autoescape=True),
        exists(select(1).where(TrackName.track_id == Track.id, TrackName.folded.contains(word, autoescape=True))),
        exists(select(1).where(AlbumName.album_id == Track.album_id, AlbumName.folded.contains(word, autoescape=True))),
        exists(
            select(1)
            .select_from(TrackArtist)
            .join(ArtistName, ArtistName.artist_id == TrackArtist.artist_id)
            .where(TrackArtist.track_id == Track.id, ArtistName.folded.contains(word, autoescape=True))
        ),
    )


def _fuzzy_word_matches(word: str) -> ColumnElement[bool]:
    if len(word) <= 3:
        return _word_matches(word)
    lit = literal(word)
    return or_(
        Track.search_folded.contains(word, autoescape=True),
        lit.op("<%")(Track.search_folded),
        exists(
            select(1)
            .select_from(TrackArtist)
            .join(ArtistName, ArtistName.artist_id == TrackArtist.artist_id)
            .where(TrackArtist.track_id == Track.id, or_(ArtistName.folded.contains(word, autoescape=True), lit.op("<%")(ArtistName.folded)))
        ),
    )


async def _query_rows(
    s: AsyncSession,
    conds: Sequence[ColumnElement[bool]],
    *,
    among: list[int] | None,
    cap: int | None = None,
    viewer_id: int | None = None,
) -> list[_MatchedRow]:
    base = select(Track.id, Track.artist, Track.title, Track.album, Track.album_id, Track.catalog["title"].as_string())
    matched: list[_MatchedRow] = []
    if among is None:
        has_file = exists(select(1).where(TrackFile.track_id == Track.id))
        visible = (
            or_(Track.personal_only.is_(False), Track.created_by == viewer_id)
            if viewer_id is not None
            else Track.personal_only.is_(False)
        )
        stmt = base.where(has_file, visible, *conds)
        if cap is not None:
            stmt = stmt.limit(cap)
        matched = list((await s.execute(stmt)).tuples().all())
    else:
        for k in range(0, len(among), _CHUNK):
            chunk = among[k:k + _CHUNK]
            stmt = base.where(Track.id.in_(chunk), *conds)
            if cap is not None:
                stmt = stmt.limit(max(1, cap - len(matched)))
            matched.extend((await s.execute(stmt)).tuples().all())
            if cap is not None and len(matched) >= cap:
                break
    return matched


async def _load_aliases(
    s: AsyncSession,
    matched: Sequence[_MatchedRow],
) -> tuple[dict[int, list[str]], dict[int, list[str]], dict[int, list[AlbumName]]]:
    matched_ids = [r[0] for r in matched]
    album_ids = sorted({r[4] for r in matched if r[4] is not None})
    other: dict[int, list[str]] = {}
    spelt: dict[int, list[str]] = {}
    for k in range(0, len(matched_ids), _CHUNK):
        chunk = matched_ids[k:k + _CHUNK]
        for tid, name in (await s.execute(select(TrackName.track_id, TrackName.name).where(TrackName.track_id.in_(chunk)))).all():
            other.setdefault(tid, []).append(name)
        for tid, name in (await s.execute(
            select(TrackArtist.track_id, ArtistName.name)
            .join(ArtistName, ArtistName.artist_id == TrackArtist.artist_id)
            .where(TrackArtist.track_id.in_(chunk))
            .order_by(TrackArtist.track_id, TrackArtist.position, ArtistName.id)
        )).all():
            spelt.setdefault(tid, []).append(name)
    album_titles = await album_names.listed(s, album_ids) if album_ids else {}
    return other, spelt, album_titles


def _score_row(
    row: _MatchedRow,
    words: Sequence[str],
    folded_query: str,
    other: MappingLike,
    spelt: MappingLike,
    album_titles: dict[int, list[AlbumName]],
    *,
    allow_fuzzy: bool,
    penalty: int = 0,
) -> tuple[int, list[str]] | None:
    tid, artist, title, album, album_id, cat_title = row
    title_f = fold(title)
    artist_f = fold(artist)
    album_f = fold(album or "")
    primary_f = f"{title_f} {artist_f}".strip()
    shown_f = f"{primary_f} {album_f}".strip()

    also: list[str] = [*other.get(tid, []), *([cat_title] if cat_title else [])]
    if album_id is not None:
        also.extend(a.name for a in album_titles.get(album_id, []))
    also.extend(spelt.get(tid, []))
    folded_also = [(n, fold(n)) for n in also]

    primary_tokens = primary_f.split()
    album_tokens = album_f.split()
    alias_tokens = [tok for _, f in folded_also for tok in f.split()]

    total_edits = 0
    used_album = False
    used_alias = False

    for w in words:
        if w in primary_f:
            continue
        if w in album_f:
            used_album = True
            continue
        if any(w in f for _, f in folded_also):
            used_alias = True
            continue
        if not allow_fuzzy:
            return None
        ed = fuzzy_word_edits(w, primary_tokens)
        if ed is not None:
            total_edits += ed
            continue
        ed = fuzzy_word_edits(w, album_tokens)
        if ed is not None:
            used_album = True
            total_edits += ed
            continue
        ed = fuzzy_word_edits(w, alias_tokens)
        if ed is not None:
            used_alias = True
            total_edits += ed
            continue
        return None

    told: list[str] = []
    if used_alias:
        for n, f in folded_also:
            if any(w in f and w not in shown_f for w in words) and n not in told:
                told.append(n)

    if total_edits > 0:
        tier = 400 + total_edits * 25 + (30 if used_album else 0) + (20 if used_alias else 0)
    elif used_alias:
        tier = 260
    elif used_album:
        tier = 200 if album_f.startswith(folded_query) else 220
    elif title_f == folded_query or artist_f == folded_query:
        tier = 0
    elif title_f.startswith(folded_query) or artist_f.startswith(folded_query):
        tier = 10
    elif title_f.startswith(words[0]) or artist_f.startswith(words[0]):
        tier = 25
    else:
        tier = 100
    return tier + penalty, told


MappingLike = dict[int, list[str]]


async def found(
    s: AsyncSession,
    q: str,
    limit: int = 20,
    *,
    among: Iterable[int] | None = None,
    viewer_id: int | None = None,
) -> list[tuple[Track, list[str]]]:
    """The library's songs a query finds — tracks that have a file — by a track's name and its other names, its
    artists in every spelling, its album; Cyrillic and Latin read as one, with typo and layout-swap fallbacks."""
    folded_query = fold(q)
    words = folded_query.split()
    if not words:
        return []
    among_ids = list(dict.fromkeys(among)) if among is not None else None

    hits_by_id: dict[int, tuple[int, list[str]]] = {}

    async def collect(rows: list[_MatchedRow], q_words: Sequence[str], q_folded: str, *, allow_fuzzy: bool, penalty: int) -> None:
        if not rows:
            return
        other, spelt, album_titles = await _load_aliases(s, rows)
        for row in rows:
            scored = _score_row(row, q_words, q_folded, other, spelt, album_titles, allow_fuzzy=allow_fuzzy, penalty=penalty)
            if scored is None:
                continue
            prev = hits_by_id.get(row[0])
            if prev is None or scored[0] < prev[0]:
                hits_by_id[row[0]] = scored

    # 1. Exact / substring pass (uses GIN pg_trgm indexes)
    exact_rows = await _query_rows(s, [_word_matches(w) for w in words], among=among_ids, viewer_id=viewer_id)
    await collect(exact_rows, words, folded_query, allow_fuzzy=False, penalty=0)

    # 2. Fuzzy typo pass via pg_trgm `<%` (only when exact pass did not fill `limit` and query has a 4+ char word)
    if len(hits_by_id) < limit and any(len(w) >= 4 for w in words):
        await s.execute(select(func.set_config("pg_trgm.word_similarity_threshold", "0.32", True)))
        fuzzy_rows = await _query_rows(
            s, [_fuzzy_word_matches(w) for w in words], among=among_ids, cap=_FUZZY_CANDIDATE_CAP, viewer_id=viewer_id
        )
        fuzzy_new = [r for r in fuzzy_rows if r[0] not in hits_by_id]
        await collect(fuzzy_new, words, folded_query, allow_fuzzy=True, penalty=0)

    # 3. Keyboard layout swap fallback (e.g. `fktyf` → `алена`) when still empty
    if not hits_by_id and (swapped := swap_keyboard_layout(q)):
        swapped_folded = fold(swapped)
        swapped_words = swapped_folded.split()
        if swapped_words and swapped_words != words:
            swap_rows = await _query_rows(s, [_word_matches(w) for w in swapped_words], among=among_ids, viewer_id=viewer_id)
            await collect(swap_rows, swapped_words, swapped_folded, allow_fuzzy=False, penalty=600)

    if not hits_by_id:
        return []

    top = sorted(hits_by_id.items(), key=lambda kv: (kv[1][0], kv[0]))[:limit]
    tracks = {t.id: t for t in (await s.execute(select(Track).where(Track.id.in_([tid for tid, _ in top])))).scalars()}
    return [(tracks[tid], told) for tid, (_, told) in top if tid in tracks]
