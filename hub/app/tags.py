"""Tags of the library's tracks (`models.Tag`, `TrackTag`): what a list is filtered by — «Любимое without the Japanese
songs», «Japanese and chill».

Three groups. «Язык» and «Жанр» are everyone's and are set by the Hub itself (`sync`): the languages of a track are
told from its lyrics (a song may have several; one the listener marked as having no lyrics is «без слов»), its genre
comes from its known metadata sources. «Теги» are each user's own, set by hand.
A tag the Hub set may be taken off a track by hand, and then stays off (`TagRemoved`): the Hub does not argue.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.lyrics import archive, translate
from app.models.library import Track
from app.models.lyrics import Lyrics
from app.models.tags import Tag, TagRemoved, TagSelection, TrackTag

GROUPS = {"lang": "Язык", "genre": "Жанр", "own": "Теги"}
LANG_NAMES = {"ja": "японский", "en": "английский", "ru": "русский", "uk": "украинский", "ko": "корейский",
              "zh": "китайский"}
NO_WORDS = ("instrumental", "без слов")
CHUNK = 400
RELEASE_GENRE_SOURCES = {"am": "applemusic", "dz": "deezer", "ym": "yandex", "hm": "hitmoz"}


def genre_names(values: list[str]) -> list[str]:
    names: dict[str, str] = {}
    for value in values:
        if name := " ".join(value.split())[:64]:
            names.setdefault(name.casefold(), name)
    return list(names.values())


def genre_evidence(sources: dict[str, list[str]] | None) -> dict[str, list[str]]:
    evidence: dict[str, list[str]] = {}
    for source, names in (sources or {}).items():
        for name in genre_names(names):
            evidence.setdefault(name.casefold(), []).append(source)
    return evidence


async def get_or_create(s: AsyncSession, group: str, name: str, *, code: str | None = None,
                        user_id: int | None = None) -> Tag:
    name = " ".join(name.split())[:64]
    tag = await _named(s, group, name, user_id)
    if tag is None:
        tag = Tag(group=group, name=name, code=code, user_id=user_id)
        s.add(tag)
        await s.flush()
    return tag


async def _named(s: AsyncSession, group: str, name: str, user_id: int | None, but: int | None = None) -> Tag | None:
    """The tag of this name, whatever the case of its letters (`casefold`, so «Пляжный» and «пляжный» are one)."""
    q = select(Tag).where(Tag.group == group, Tag.user_id.is_(None) if user_id is None else Tag.user_id == user_id)
    want = name.casefold()
    for tag in (await s.execute(q.order_by(Tag.id))).scalars():
        if tag.id != but and tag.name.casefold() == want:
            return tag
    return None


def visible(user_id: int):
    """The tags a user sees: everyone's, and their own."""
    return Tag.user_id.is_(None) | (Tag.user_id == user_id)


async def sync(s: AsyncSession, track_ids: list[int] | None = None) -> None:
    """Set the tags the Hub tells by itself — languages and genre — for these tracks (all of them by default), and
    take off the ones it set that no longer hold (another text was chosen). What a user set or took off stays."""
    await get_or_create(s, "lang", NO_WORDS[1], code=NO_WORDS[0])  # always there to be put on by hand
    q = (select(Track.id, Track.genre, Track.genre_sources, Lyrics.kind, Lyrics.pinned, Lyrics.search_text, Lyrics.source)
         .outerjoin(Lyrics, Lyrics.track_id == Track.id))
    if track_ids is not None:
        q = q.where(Track.id.in_(track_ids))
    rows = (await s.execute(q)).all()
    if not rows:
        return
    cache: dict[tuple[str, str], int] = {}

    async def tag_id(group: str, name: str, code: str | None = None) -> int:
        key = (group, name.casefold())
        if key not in cache:
            cache[key] = (await get_or_create(s, group, name, code=code)).id
        return cache[key]

    want: dict[int, set[int]] = {}
    for track_id, genre, genres, kind, pinned, text, source in rows:
        ids: set[int] = set()
        names = genre_names([*([genre] if genre else []), *(name for values in (genres or {}).values() for name in values)])
        for name in names:
            ids.add(await tag_id("genre", name))
        if kind == "none" and (pinned or source == NO_WORDS[0]):  # said by the listener, or by a lyrics source
            ids.add(await tag_id("lang", NO_WORDS[1], NO_WORDS[0]))
        elif kind and kind != "none" and text:
            for code in translate.languages(text):
                ids.add(await tag_id("lang", LANG_NAMES[code], code))
        want[track_id] = ids

    auto_groups = select(Tag.id).where(Tag.group.in_(("lang", "genre")), Tag.user_id.is_(None))
    ids = list(want)
    for i in range(0, len(ids), CHUNK):
        part = ids[i:i + CHUNK]
        have: dict[int, dict[int, bool]] = {}
        for track_id, tid, auto in (await s.execute(
                select(TrackTag.track_id, TrackTag.tag_id, TrackTag.auto)
                .where(TrackTag.track_id.in_(part), TrackTag.tag_id.in_(auto_groups)))).all():
            have.setdefault(track_id, {})[tid] = auto
        gone = {(t, g) for t, g in (await s.execute(
            select(TagRemoved.track_id, TagRemoved.tag_id).where(TagRemoved.track_id.in_(part)))).all()}
        # the tracks of the part still there — a track joined into another meanwhile («Наведение порядка» going on)
        # is gone — and held there until this is written, as a tag of one holds it anyway
        there = set(await s.scalars(select(Track.id).where(Track.id.in_(part)).with_for_update(key_share=True)))
        add, drop = [], []
        for track_id in (t for t in part if t in there):
            mine = have.get(track_id, {})
            add += [{"track_id": track_id, "tag_id": tid, "auto": True} for tid in want[track_id]
                    if tid not in mine and (track_id, tid) not in gone]
            drop += [(track_id, tid) for tid, auto in mine.items() if auto and tid not in want[track_id]]
        for j in range(0, len(add), 300):
            await s.execute(insert(TrackTag).values(add[j:j + 300]).on_conflict_do_nothing())
        if drop:
            await s.execute(delete(TrackTag).where(tuple_(TrackTag.track_id, TrackTag.tag_id).in_(drop)))


async def catalog(s: AsyncSession, user_id: int) -> dict[str, Any]:
    """The user's tags by group, with how many tracks each has."""
    counts = dict((await s.execute(
        select(TrackTag.tag_id, func.count(TrackTag.track_id)).group_by(TrackTag.tag_id))).all())
    tags = list((await s.execute(select(Tag).where(visible(user_id)))).scalars())
    groups = []
    for gid, title in GROUPS.items():
        mine = sorted((t for t in tags if t.group == gid), key=lambda t: (-counts.get(t.id, 0), t.name.lower()))
        groups.append({"id": gid, "title": title,
                       "tags": [{"id": t.id, "group": gid, "name": t.name, "code": t.code, "count": counts.get(t.id, 0)}
                                for t in mine if gid == "own" or counts.get(t.id, 0) or t.code == NO_WORDS[0]]})
    return {"groups": groups}


async def version(s: AsyncSession, user_id: int) -> str:
    """What the user's tags are now, said shortly: another when any tag or a track's tag changes (`catalog`,
    `map_json` read the same rows). Read by the database in one pass, tens of ms."""
    row = (await s.execute(sql(
        """SELECT count(*), coalesce(sum(hashtext(tt.track_id || ':' || tt.tag_id || ':' || tt.auto::text)), 0)
           FROM track_tags tt JOIN tags g ON g.id = tt.tag_id
           WHERE g.user_id IS NULL OR g.user_id = :u"""), {"u": user_id})).one()
    names = (await s.execute(sql(
        """SELECT count(*), coalesce(sum(hashtext(id || ':' || "group" || ':' || name || ':' || coalesce(code, ''))), 0)
           FROM tags WHERE user_id IS NULL OR user_id = :u"""), {"u": user_id})).one()
    return "-".join(str(x) for x in (*row, *names))


async def map_json(s: AsyncSession, user_id: int) -> str:
    """track -> the ids of its tags (the ones this user sees), as JSON written by the database: tens of thousands of
    rows, which made into Python objects and written out held the Hub up for seconds."""
    return (await s.execute(sql(
        """SELECT coalesce(jsonb_object_agg(track_id, ids), '{}')::text FROM (
             SELECT tt.track_id, jsonb_agg(tt.tag_id ORDER BY tt.tag_id) ids
             FROM track_tags tt JOIN tags g ON g.id = tt.tag_id
             WHERE g.user_id IS NULL OR g.user_id = :u GROUP BY tt.track_id) m"""), {"u": user_id})).scalar_one()


async def sources_version(s: AsyncSession, user_id: int) -> str:
    """What `genre_sources_json` is made of, said shortly: the genre tags of tracks and the genre evidence of theirs."""
    row = (await s.execute(sql(
        """SELECT count(*), coalesce(sum(hashtext(tt.track_id || ':' || tt.tag_id || ':' || tt.auto::text || ':'
                                                    || g.name || ':' || coalesce(t.genre_sources::text, ''))), 0)
           FROM track_tags tt JOIN tags g ON g.id = tt.tag_id JOIN tracks t ON t.id = tt.track_id
           WHERE g."group" = 'genre' AND (g.user_id IS NULL OR g.user_id = :u)"""), {"u": user_id})).one()
    return "-".join(str(x) for x in row)


async def genre_sources_json(s: AsyncSession, user_id: int) -> str:
    """track -> genre tag -> the sources that tell it (`genre_evidence`: a name the way `genre_names` writes it, its
    letters' case aside; none tells it: «unknown» when the Hub put it on, «manual» when the user did), as JSON written
    by the database."""
    return (await s.execute(sql(
        r"""WITH src_pairs AS (
              SELECT t.id AS track_id,
                     lower(left(btrim(regexp_replace(v.x, '\s+', ' ', 'g')), 64)) AS gname,
                     e.key AS src, min(e.n) AS ord
              FROM tracks t
              CROSS JOIN LATERAL json_each(t.genre_sources) WITH ORDINALITY e(key, value, n)
              CROSS JOIN LATERAL json_array_elements_text(
                  CASE WHEN json_typeof(e.value) = 'array' THEN e.value ELSE '[]'::json END
              ) v(x)
              WHERE t.genre_sources IS NOT NULL AND json_typeof(t.genre_sources) = 'object'
              GROUP BY t.id, gname, e.key
            ),
            by_pair AS MATERIALIZED (
              SELECT track_id, gname, jsonb_agg(src ORDER BY ord) AS srcs
              FROM src_pairs
              GROUP BY track_id, gname
            )
            SELECT coalesce(jsonb_object_agg(track_id, src), '{}')::text FROM (
              SELECT tt.track_id, jsonb_object_agg(tt.tag_id, coalesce(
                  bp.srcs,
                  CASE WHEN tt.auto THEN '["unknown"]'::jsonb ELSE '["manual"]'::jsonb END)) src
              FROM track_tags tt
              JOIN tags g ON g.id = tt.tag_id
              LEFT JOIN by_pair bp ON bp.track_id = tt.track_id AND bp.gname = lower(g.name)
              WHERE g."group" = 'genre' AND (g.user_id IS NULL OR g.user_id = :u)
              GROUP BY tt.track_id) m"""), {"u": user_id})).scalar_one()


async def known_tracks(s: AsyncSession, track_ids: list[int]) -> list[int]:
    """The ones of these that are tracks of the Hub, in the order given, each once."""
    ids = list(dict.fromkeys(track_ids))
    known: set[int] = set()
    for i in range(0, len(ids), CHUNK):
        known.update((await s.execute(select(Track.id).where(Track.id.in_(ids[i:i + CHUNK])))).scalars())
    return [t for t in ids if t in known]


async def assign_tracks(s: AsyncSession, user_id: int, track_ids: list[int], add: list[int],
                        remove: list[int] | None = None) -> int:
    """Put tags on tracks and take others off, by hand. Returns how many tracks it was."""
    remove = remove or []
    allowed = {t.id: t for t in (await s.execute(select(Tag).where(Tag.id.in_({*add, *remove}), visible(user_id)))).scalars()}
    # «без слов» is not a mere mark: with it a track has no text and none is looked for (app/lyrics)
    no_words = next((t.id for t in allowed.values() if t.group == "lang" and t.code == NO_WORDS[0]), None)
    if no_words is not None and track_ids:
        if no_words in add:
            add = [t for t in add if t != no_words]
            await archive.set_no_words(s, track_ids, True)
            await forgive_no_words(s, track_ids)
            await sync(s, track_ids)  # the tag itself, and the languages of the text that is gone
        elif no_words in remove:
            await archive.set_no_words(s, track_ids, False)
    for tid in dict.fromkeys(add):
        if tid not in allowed:
            continue
        for i in range(0, len(track_ids), 300):
            part = track_ids[i:i + 300]
            await s.execute(insert(TrackTag).values([{"track_id": t, "tag_id": tid, "auto": False} for t in part])
                            .on_conflict_do_nothing())
            await s.execute(delete(TagRemoved).where(TagRemoved.tag_id == tid, TagRemoved.track_id.in_(part)))
    for tid in dict.fromkeys(remove):
        if tid not in allowed or tid in add:
            continue
        for i in range(0, len(track_ids), 300):
            part = track_ids[i:i + 300]
            await s.execute(delete(TrackTag).where(TrackTag.tag_id == tid, TrackTag.track_id.in_(part)))
            if allowed[tid].group != "own":  # the Hub would set it again: remember that it is not wanted here
                await s.execute(insert(TagRemoved).values([{"track_id": t, "tag_id": tid} for t in part])
                                .on_conflict_do_nothing())
    return len(track_ids)


async def forgive_no_words(s: AsyncSession, track_ids: list[int]) -> None:
    """«Без слов» taken off these tracks before may be set again."""
    tag = (await s.execute(select(Tag.id).where(Tag.group == "lang", Tag.code == NO_WORDS[0], Tag.user_id.is_(None))
                           .limit(1))).scalar_one_or_none()
    if tag is None:
        return
    for i in range(0, len(track_ids), CHUNK):
        await s.execute(delete(TagRemoved).where(TagRemoved.tag_id == tag, TagRemoved.track_id.in_(track_ids[i:i + CHUNK])))


# --- one's own tags: renaming, merging, deleting ------------------------------------------------------------


async def own_tag(s: AsyncSession, user_id: int, tag_id: int) -> Tag:
    tag = await s.get(Tag, tag_id)
    if tag is None or tag.group != "own" or tag.user_id != user_id:
        raise LookupError("Такого своего тега нет")
    return tag


async def rename(s: AsyncSession, user_id: int, tag_id: int, name: str) -> Tag:
    tag = await own_tag(s, user_id, tag_id)
    name = " ".join(name.split())[:64]
    if await _named(s, "own", name, user_id, but=tag.id) is not None:
        raise ValueError("Тег с таким названием уже есть — их можно слить")
    tag.name = name
    return tag


async def _refilter(s: AsyncSession, user_id: int, tag_id: int, into: int | None) -> None:
    """A tag is gone (or became another): the saved selections that named it follow."""
    for sel in (await s.execute(select(TagSelection).where(TagSelection.user_id == user_id))).scalars():
        f = dict(sel.filter_json or {})
        mode = f.pop(str(tag_id), None)
        if mode is None:
            continue
        if into is not None:
            f.setdefault(str(into), mode)
        sel.filter_json = f


async def merge(s: AsyncSession, user_id: int, tag_id: int, into_id: int) -> Tag:
    """Every track of the tag gets `into`, and the tag is gone."""
    tag, into = await own_tag(s, user_id, tag_id), await own_tag(s, user_id, into_id)
    if tag.id == into.id:
        raise ValueError("Нельзя слить тег с самим собой")
    track_ids = list((await s.execute(select(TrackTag.track_id).where(TrackTag.tag_id == tag.id))).scalars())
    await assign_tracks(s, user_id, track_ids, [into.id])
    await _refilter(s, user_id, tag.id, into.id)
    await s.execute(delete(TrackTag).where(TrackTag.tag_id == tag.id))
    await s.delete(tag)
    return into


async def remove(s: AsyncSession, user_id: int, tag_id: int) -> None:
    tag = await own_tag(s, user_id, tag_id)
    await _refilter(s, user_id, tag.id, None)
    await s.execute(delete(TrackTag).where(TrackTag.tag_id == tag.id))
    await s.delete(tag)


async def selections(s: AsyncSession, user_id: int) -> list[TagSelection]:
    """The user's saved selections by tags, by name."""
    return list((await s.execute(select(TagSelection).where(TagSelection.user_id == user_id)
                                 .order_by(TagSelection.name))).scalars())
