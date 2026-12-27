"""Tags of the library's tracks (`models.Tag`, `TrackTag`): what a list is filtered by — «Любимое without the Japanese
songs», «Japanese and chill».

Auto groups («Язык», «Жанр», «Контекст», «Настроение») are shared by everyone and managed exclusively by the Hub
(`sync`) from trusted music services, lyrics, and GPU audio analysis (never from file ID3 tags or manual edits).
«Теги» (`group == "own"`) are each user's personal tags, isolated by `user_id` and editable only by their owner.
"""

from __future__ import annotations

import asyncio
import json
import unicodedata
from typing import Any

from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, tag_taxonomy
from app.lyrics import translate
from app.models.base import utcnow
from app.models.library import Track
from app.models.lyrics import Lyrics
from app.models.tags import Tag, TagAlias, TagRemoved, TagSelection, TrackTag

GROUPS = {"lang": "Язык", "genre": "Жанр", "context": "Контекст", "mood": "Настроение", "own": "Теги"}
AUTO_GROUPS = ("lang", "genre", "context", "mood")
TAXONOMY_GROUPS = ("genre", "context", "mood")
TRUSTED_GENRE_SOURCES = frozenset({
    "spotify", "deezer", "applemusic", "yandex", "hitmoz", "lastfm", "musicbrainz", "embedder", "embedder_knn",
})
LANG_NAMES = {"ja": "Японский", "en": "Английский", "ru": "Русский", "uk": "Украинский", "ko": "Корейский",
              "zh": "Китайский"}
LANG_EMOJIS = {
    "ja": "🇯🇵", "en": "🇬🇧", "ru": "🇷🇺", "uk": "🇺🇦", "ko": "🇰🇷", "zh": "🇨🇳",
    "de": "🇩🇪", "fr": "🇫🇷", "es": "🇪🇸", "it": "🇮🇹", "pt": "🇵🇹", "pl": "🇵🇱",
    "tr": "🇹🇷", "be": "🇧🇾", "kk": "🇰🇿", "ar": "🇸🇦", "sv": "🇸🇪", "fi": "🇫🇮",
    "no": "🇳🇴", "nl": "🇳🇱", "cs": "🇨🇿", "el": "🇬🇷", "hi": "🇮🇳", "ro": "🇷🇴",
    "hu": "🇭🇺",
}
NO_WORDS = ("instrumental", "Без слов")
_UNSET = object()
_EMOJI_MODS = frozenset(("\ufe0e", "\ufe0f"))
CHUNK = 400
RELEASE_GENRE_SOURCES = {"am": "applemusic", "dz": "deezer", "ym": "yandex", "hm": "hitmoz"}
RELEASE_SOURCE_NAMES = frozenset(RELEASE_GENRE_SOURCES.values())
NARROW_ROCK_GENRES = frozenset({
    "Инди", "Шугейз", "Эмо", "Пост-панк", "Панк", "Хардкор", "Метал", "Гранж",
    "Мейдкор", "Пост-рок", "Мат-рок", "Мидвест-эмо", "Блэкгейз", "Металкор", "Дрим-поп", "Дарквейв", "Кьют-рок",
})


def resolve_track_targets(
    genres: dict[str, list[str]] | None,
    db_aliases: dict[str, tuple[tag_taxonomy.TagTarget, ...]] | None = None,
) -> tuple[set[tag_taxonomy.TagTarget], dict[str, str]]:
    """Project `genre_sources` onto canonical targets, suppressing release-only umbrella `Рок` when a narrow guitar
    subgenre is present."""
    target_sources: dict[tag_taxonomy.TagTarget, set[str]] = {}
    unknowns: dict[str, str] = {}
    for src, values in (genres or {}).items():
        if src not in TRUSTED_GENRE_SOURCES or not isinstance(values, list):
            continue
        for raw in values:
            if not isinstance(raw, str):
                continue
            res = tag_taxonomy.resolve(raw, db_aliases)
            for target in res.targets:
                target_sources.setdefault(target, set()).add(src)
            for ukey, sample in res.unknowns:
                unknowns.setdefault(ukey, sample)
    targets = set(target_sources)
    rock = ("genre", "Рок")
    if (
        rock in targets
        and target_sources[rock] <= RELEASE_SOURCE_NAMES
        and any(group == "genre" and name in NARROW_ROCK_GENRES for group, name in targets)
    ):
        targets.discard(rock)
    return targets, unknowns


async def load_aliases(s: AsyncSession) -> dict[str, tuple[tag_taxonomy.TagTarget, ...]]:
    """Resolved `TagAlias` rows (`mapped` -> canonical targets, `ignored` -> empty tuple)."""
    rows = (await s.execute(
        select(TagAlias.raw_key, TagAlias.status, TagAlias.targets_json)
        .where(TagAlias.status.in_(("mapped", "ignored")))
    )).all()
    out: dict[str, tuple[tag_taxonomy.TagTarget, ...]] = {}
    for raw_key, status, targets_json in rows:
        if status == "ignored":
            out[raw_key] = ()
            continue
        parsed: list[tag_taxonomy.TagTarget] = []
        for item in targets_json or []:
            if isinstance(item, dict):
                target = tag_taxonomy.canonical_name(str(item.get("group") or ""), str(item.get("name") or ""))
                if target is not None and target not in parsed:
                    parsed.append(target)
        out[raw_key] = tuple(parsed)
    return out


async def _record_unknowns(s: AsyncSession, unknowns: dict[str, tuple[str, int]], *, full_sync: bool) -> None:
    """Queue unresolved raw tokens as `pending` in `tag_aliases` without overwriting decided entries."""
    if not unknowns:
        return
    now = utcnow()
    rows = [
        {"raw_key": key, "sample": sample[:128], "targets_json": [], "status": "pending", "by": "pending",
         "seen_count": count, "updated_at": now}
        for key, (sample, count) in unknowns.items()
    ]
    for i in range(0, len(rows), 200):
        stmt = insert(TagAlias).values(rows[i:i + 200])
        seen_expr = (
            func.greatest(TagAlias.seen_count, stmt.excluded.seen_count)
            if full_sync
            else TagAlias.seen_count + stmt.excluded.seen_count
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[TagAlias.raw_key],
            set_={"seen_count": seen_expr, "updated_at": now},
            where=TagAlias.status == "pending",
        )
        await s.execute(stmt)


async def _prune_unused_auto_tags(s: AsyncSession) -> None:
    """Delete legacy/non-canonical auto tags that no track references anymore."""
    used_tt = select(TrackTag.tag_id)
    candidates = list((await s.execute(
        select(Tag).where(
            Tag.group.in_(TAXONOMY_GROUPS),
            Tag.user_id.is_(None),
            ~Tag.id.in_(used_tt),
        )
    )).scalars())
    drop_ids = [t.id for t in candidates if not tag_taxonomy.is_canonical(t.group, t.name)]
    for i in range(0, len(drop_ids), CHUNK):
        await s.execute(delete(Tag).where(Tag.id.in_(drop_ids[i:i + CHUNK])))


def genre_names(values: list[str]) -> list[str]:
    names: dict[str, str] = {}
    for value in values:
        if name := " ".join(value.split())[:64]:
            names.setdefault(name.casefold(), name)
    return list(names.values())


def genre_evidence(sources: dict[str, list[str]] | None) -> dict[str, list[str]]:
    evidence: dict[str, list[str]] = {}
    for source, names in (sources or {}).items():
        if source not in TRUSTED_GENRE_SOURCES or not isinstance(names, list):
            continue
        for name in genre_names(names):
            evidence.setdefault(name.casefold(), []).append(source)
    return evidence


def emoji_key(emoji: str) -> str:
    """Canonical key for per-user emoji uniqueness: ignores text/emoji variation selectors (🏖 == 🏖️)."""
    return emoji.replace("\ufe0f", "").replace("\ufe0e", "")


def _is_emoji_base(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x1F000 <= cp <= 0x1FAFF
        or 0x2600 <= cp <= 0x27BF
        or 0x2300 <= cp <= 0x23FF
        or cp in (0x00A9, 0x00AE, 0x203C, 0x2049, 0x2122, 0x2139, 0x2B50, 0x2B55, 0x3030, 0x303D, 0x3297, 0x3299)
        or unicodedata.category(ch) == "So"
    )


def _valid_emoji_part(part: str) -> bool:
    if not part:
        return False
    stripped = [
        ch for ch in part
        if ch not in _EMOJI_MODS and not (0x1F3FB <= ord(ch) <= 0x1F3FF) and not (0xE0020 <= ord(ch) <= 0xE007F)
    ]
    if len(stripped) == 2:
        a, b = stripped
        if 0x1F1E6 <= ord(a) <= 0x1F1FF and 0x1F1E6 <= ord(b) <= 0x1F1FF:
            return True
        if a in "0123456789#*" and b == "\u20e3":
            return True
        return False
    return len(stripped) == 1 and _is_emoji_base(stripped[0])


def normalize_emoji(raw: str | None) -> str | None:
    """Validate and clean an optional single emoji for a user's own tag; blank returns None."""
    if raw is None:
        return None
    cleaned = raw.replace("\u200b", "").replace("\ufeff", "").strip()
    if not cleaned:
        return None
    if len(cleaned) > 16 or any(ch.isspace() for ch in cleaned):
        raise ValueError("Выберите один смайлик")
    parts = cleaned.split("\u200d")
    if not parts or any(not _valid_emoji_part(p) for p in parts):
        raise ValueError("Выберите один смайлик")
    return cleaned


async def _with_emoji(s: AsyncSession, user_id: int, emoji: str, but: int | None = None) -> Tag | None:
    """Another own tag of this user already using the same emoji (ignoring variation selectors)."""
    want = emoji_key(emoji)
    q = select(Tag).where(Tag.group == "own", Tag.user_id == user_id, Tag.emoji.is_not(None))
    for tag in (await s.execute(q.order_by(Tag.id))).scalars():
        if tag.id != but and tag.emoji and emoji_key(tag.emoji) == want:
            return tag
    return None


async def get_or_create(s: AsyncSession, group: str, name: str, *, code: str | None = None,
                        user_id: int | None = None, emoji: str | None = None) -> Tag:
    name = " ".join(name.split())[:64]
    want_emoji = (
        LANG_EMOJIS.get(code or "") if user_id is None and group == "lang" and emoji is None
        else normalize_emoji(emoji) if user_id is not None
        else emoji
    )
    tag = await _named(s, group, name, user_id)
    if user_id is not None and want_emoji is not None:
        other = await _with_emoji(s, user_id, want_emoji, but=tag.id if tag else None)
        if other is not None:
            raise ValueError(f"Смайлик {want_emoji} уже используется у тега «{other.name}»")
    if tag is None:
        tag = Tag(group=group, name=name, code=code, emoji=want_emoji, user_id=user_id)
        s.add(tag)
        await s.flush()
    elif user_id is None:
        if tag.name != name:
            tag.name = name
        if want_emoji is not None and tag.emoji != want_emoji:
            tag.emoji = want_emoji
    elif want_emoji is not None and tag.emoji != want_emoji:
        tag.emoji = want_emoji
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
    """Set the tags the Hub tells by itself — languages, canonical genres, contexts, and moods — exclusively from
    trusted music services, lyrics, and GPU audio analysis (ignoring file ID3 tags and legacy manual edits)."""
    q = (select(Track.id, Track.genre_sources, Lyrics.kind, Lyrics.pinned, Lyrics.search_text, Lyrics.source)
         .outerjoin(Lyrics, Lyrics.track_id == Track.id))
    if track_ids is not None:
        q = q.where(Track.id.in_(track_ids))
    rows = (await s.execute(q)).all()
    if not rows:
        return
    db_aliases = await load_aliases(s)
    cache: dict[tuple[str, str], int] = {}

    async def tag_id(group: str, name: str, code: str | None = None) -> int:
        key = (group, name.casefold())
        if key not in cache:
            cache[key] = (await get_or_create(s, group, name, code=code)).id
        return cache[key]

    want: dict[int, set[int]] = {}
    unknowns: dict[str, tuple[str, int]] = {}
    for idx, (track_id, genres, kind, pinned, text, source) in enumerate(rows):
        if idx and idx % 50 == 0:
            await asyncio.sleep(0)
        want_ids: set[int] = set()
        targets, track_unknowns = resolve_track_targets(genres, db_aliases)
        for group, cname in targets:
            want_ids.add(await tag_id(group, cname))
        for ukey, sample in track_unknowns.items():
            prev = unknowns.get(ukey)
            unknowns[ukey] = (prev[0], prev[1] + 1) if prev else (sample, 1)
        if kind == "none" and (pinned or source == NO_WORDS[0]):  # said by the listener, or by a lyrics/vocal source
            want_ids.add(await tag_id("lang", NO_WORDS[1], NO_WORDS[0]))
        elif kind is not None and kind != "none" and text:
            for code in translate.languages(text):
                want_ids.add(await tag_id("lang", LANG_NAMES[code], code))
        want[track_id] = want_ids

    await _record_unknowns(s, unknowns, full_sync=track_ids is None)

    auto_groups = select(Tag.id).where(Tag.group.in_(AUTO_GROUPS), Tag.user_id.is_(None))
    ids = list(want)
    for i in range(0, len(ids), CHUNK):
        part = ids[i:i + CHUNK]
        have: dict[int, dict[int, bool]] = {}
        for track_id, tid, auto in (await s.execute(
                select(TrackTag.track_id, TrackTag.tag_id, TrackTag.auto)
                .where(TrackTag.track_id.in_(part), TrackTag.tag_id.in_(auto_groups)))).all():
            have.setdefault(track_id, {})[tid] = auto
        # the tracks of the part still there — a track joined into another meanwhile («Наведение порядка» going on)
        # is gone — and held there until this is written, as a tag of one holds it anyway
        there = set(await s.scalars(select(Track.id).where(Track.id.in_(part)).with_for_update(key_share=True)))
        add, drop, promote = [], [], []
        for track_id in (t for t in part if t in there):
            mine = have.get(track_id, {})
            add += [{"track_id": track_id, "tag_id": tid, "auto": True} for tid in want[track_id] if tid not in mine]
            drop += [(track_id, tid) for tid in mine if tid not in want[track_id]]
            promote += [(track_id, tid) for tid, auto in mine.items() if not auto and tid in want[track_id]]
        for j in range(0, len(add), 300):
            await s.execute(insert(TrackTag).values(add[j:j + 300]).on_conflict_do_nothing())
        if drop:
            await s.execute(delete(TrackTag).where(tuple_(TrackTag.track_id, TrackTag.tag_id).in_(drop)))
        if promote:
            await s.execute(
                update(TrackTag).where(tuple_(TrackTag.track_id, TrackTag.tag_id).in_(promote)).values(auto=True)
            )

    if track_ids is None:
        await s.execute(delete(TagRemoved))
        await _prune_unused_auto_tags(s)


async def catalog(s: AsyncSession, user_id: int) -> dict[str, Any]:
    """The user's tags by group, with how many tracks each has."""
    counts = dict((await s.execute(
        select(TrackTag.tag_id, func.count(TrackTag.track_id)).group_by(TrackTag.tag_id))).all())
    tags = list((await s.execute(select(Tag).where(visible(user_id)))).scalars())
    groups = []
    for gid, title in GROUPS.items():
        mine = sorted((t for t in tags if t.group == gid), key=lambda t: (-counts.get(t.id, 0), t.name.lower()))
        groups.append({"id": gid, "title": title,
                       "tags": [{"id": t.id, "group": gid, "name": t.name, "code": t.code, "emoji": t.emoji,
                                 "count": counts.get(t.id, 0)}
                                for t in mine if gid == "own" or counts.get(t.id, 0)]})
    return {"groups": groups}


async def version(s: AsyncSession, user_id: int) -> str:
    """What the user's tags are now, said shortly: another when any tag or a track's tag changes (`catalog`,
    `map_json` read the same rows). Read by the database in one pass, tens of ms."""
    row = (await s.execute(sql(
        """SELECT count(*), coalesce(sum(hashtext(tt.track_id || ':' || tt.tag_id || ':' || tt.auto::text)), 0)
           FROM track_tags tt JOIN tags g ON g.id = tt.tag_id
           WHERE g.user_id IS NULL OR g.user_id = :u"""), {"u": user_id})).one()
    names = (await s.execute(sql(
        """SELECT count(*), coalesce(sum(hashtext(id || ':' || "group" || ':' || name || ':' || coalesce(code, '') || ':' || coalesce(emoji, ''))), 0)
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
    """What `genre_sources_json` is made of, said shortly: canonical taxonomy tags of tracks, raw evidence, and aliases."""
    row = (await s.execute(sql(
        """SELECT count(*), coalesce(sum(hashtext(tt.track_id || ':' || tt.tag_id || ':' || tt.auto::text || ':'
                                                    || g."group" || ':' || g.name || ':' || coalesce(t.genre_sources::text, ''))), 0)
           FROM track_tags tt JOIN tags g ON g.id = tt.tag_id JOIN tracks t ON t.id = tt.track_id
           WHERE g."group" IN ('genre', 'context', 'mood') AND (g.user_id IS NULL OR g.user_id = :u)"""), {"u": user_id})).one()
    aliases = (await s.execute(sql(
        """SELECT count(*), coalesce(sum(hashtext(raw_key || ':' || status || ':' || targets_json::text)), 0)
           FROM tag_aliases WHERE status IN ('mapped', 'ignored')"""))).one()
    return "-".join(str(x) for x in (*row, *aliases))


async def genre_sources_json(s: AsyncSession, user_id: int) -> str:
    """track -> canonical tag -> the trusted sources whose raw labels mapped into it (`spotify`, `deezer`, `yandex`,
    `applemusic`, `hitmoz`, `lastfm`, `musicbrainz`, `embedder`, `embedder_knn`, or `unknown` when no source matches)."""
    db_aliases = await load_aliases(s)
    rows = (await s.execute(
        select(TrackTag.track_id, TrackTag.tag_id, Tag.group, Tag.name)
        .join(Tag, Tag.id == TrackTag.tag_id)
        .where(Tag.group.in_(TAXONOMY_GROUPS), visible(user_id))
    )).all()
    if not rows:
        return "{}"
    track_ids = list({r[0] for r in rows})
    sources_by_track: dict[int, dict[tuple[str, str], list[str]]] = {}
    for i in range(0, len(track_ids), CHUNK):
        part = track_ids[i:i + CHUNK]
        for tid, raw_sources in (await s.execute(
            select(Track.id, Track.genre_sources).where(Track.id.in_(part), Track.genre_sources.is_not(None))
        )).all():
            if not isinstance(raw_sources, dict):
                continue
            per_target: dict[tuple[str, str], list[str]] = {}
            for src, values in raw_sources.items():
                if src not in TRUSTED_GENRE_SOURCES or not isinstance(values, list):
                    continue
                for val in values:
                    if not isinstance(val, str):
                        continue
                    for group, cname in tag_taxonomy.resolve(val, db_aliases).targets:
                        key = (group, cname.casefold())
                        bucket = per_target.setdefault(key, [])
                        if src not in bucket:
                            bucket.append(src)
            if per_target:
                sources_by_track[tid] = per_target

    out: dict[str, dict[str, list[str]]] = {}
    for tid, tag_id, group, name in rows:
        origins = sources_by_track.get(tid, {}).get((group, name.casefold()))
        out.setdefault(str(tid), {})[str(tag_id)] = origins if origins else ["unknown"]
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


async def known_tracks(s: AsyncSession, track_ids: list[int]) -> list[int]:
    """The ones of these that are tracks of the Hub, in the order given, each once."""
    ids = list(dict.fromkeys(track_ids))
    known: set[int] = set()
    for i in range(0, len(ids), CHUNK):
        known.update((await s.execute(select(Track.id).where(Track.id.in_(ids[i:i + CHUNK])))).scalars())
    return [t for t in ids if t in known]


async def has_auto_tag(s: AsyncSession, tag_ids: set[int]) -> bool:
    """True when any id in `tag_ids` refers to a Hub-managed auto tag (not editable by users)."""
    if not tag_ids:
        return False
    row = (await s.execute(
        select(Tag.id).where(Tag.id.in_(tag_ids), Tag.group != "own").limit(1)
    )).scalar_one_or_none()
    return row is not None


async def assign_tracks(s: AsyncSession, user_id: int, track_ids: list[int], add: list[int],
                        remove: list[int] | None = None) -> int:
    """Put the user's own personal tags (`group == "own"`) on tracks and take them off. Auto tags are never modified."""
    remove = remove or []
    allowed = {
        t.id: t
        for t in (await s.execute(
            select(Tag).where(Tag.id.in_({*add, *remove}), Tag.group == "own", Tag.user_id == user_id)
        )).scalars()
    }
    add_ids = [tid for tid in dict.fromkeys(add) if tid in allowed]
    rem_ids = [tid for tid in dict.fromkeys(remove) if tid in allowed and tid not in add]
    for tid in add_ids:
        for i in range(0, len(track_ids), 300):
            part = track_ids[i:i + 300]
            await s.execute(insert(TrackTag).values([{"track_id": t, "tag_id": tid, "auto": False} for t in part])
                            .on_conflict_do_nothing())
    for tid in rem_ids:
        for i in range(0, len(track_ids), 300):
            part = track_ids[i:i + 300]
            await s.execute(delete(TrackTag).where(TrackTag.tag_id == tid, TrackTag.track_id.in_(part)))
    if (add_ids or rem_ids) and track_ids:
        diff: dict[str, object] = {}
        if add_ids:
            diff["tags_added"] = [allowed[tid].name for tid in add_ids]
        if rem_ids:
            diff["tags_removed"] = [allowed[tid].name for tid in rem_ids]
        batch = audit.new_batch_id() if len(track_ids) > 1 else None
        for t in track_ids:
            audit.record(s, "track", t, category="tags", kind="tags.updated", diff=diff,
                         actor_user_id=user_id, batch_id=batch)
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


async def rename(s: AsyncSession, user_id: int, tag_id: int, name: str, *,
                 emoji: str | object | None = _UNSET) -> Tag:
    tag = await own_tag(s, user_id, tag_id)
    name = " ".join(name.split())[:64]
    if not name:
        raise ValueError("Введите название тега")
    if await _named(s, "own", name, user_id, but=tag.id) is not None:
        raise ValueError("Тег с таким названием уже есть — их можно слить")
    if emoji is not _UNSET:
        clean = normalize_emoji(emoji if isinstance(emoji, str) else None)
        if clean is not None:
            other = await _with_emoji(s, user_id, clean, but=tag.id)
            if other is not None:
                raise ValueError(f"Смайлик {clean} уже используется у тега «{other.name}»")
        tag.emoji = clean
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
    carry_emoji = tag.emoji if into.emoji is None else None
    await s.delete(tag)
    if carry_emoji is not None:
        await s.flush()
        into.emoji = carry_emoji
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
