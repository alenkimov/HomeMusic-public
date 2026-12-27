"""«Двойники» of «Наведение порядка»: one person under two names, with their albums and tracks — one case, not
fifteen questions apart.

What tells it (the clues of a pair of artists):

- an alias in the name: «Алексей Хвостенко (Хвост)» — the part in brackets is the other's name;
- one recording under both: a track of one and a track of the other sound the
  same, where nobody else's credit tells them apart;
- one album under both: an album of each of the same name (the same cover said so, where both have one) — or
  named otherwise (a catalog's own language: «DecoMiku LIVE» / «デコミク LIVE») but the same by its tracks: those of
  the one with fewer (not all are downloaded) each paired in order with one as long of the other
  (`identity.tracklists`), two at least, under the same cover.

Each clue has its weight (`identity.clues`): their sum against `BANDS` says whether the two are surely one person
(done by itself, once «Доверие» lets it), perhaps one (asked), or not a case. A pair with enough of them is a case
(`find`). What joining it does is drawn from the library as it is when it is
looked at (`plan`): the artist, then each album of the one that goes into the album of that name of the one that
stays, then each recording of both into one track — the better file plays. It is done in that order, in one
transaction, each step what it would be on its own (`artists.merge`, `editor.join_albums`, `tracks.join`), each
written down, and taken back the other way round (`revert`). The listener may leave steps out (`skip`).
"""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.identity import recording
from app.catalog.release_matches import pixels, same_picture
from app.identity import names
from app.identity.clues import Bands, Clue, judge
from app.identity.recordings import SAME_AUDIO, compare
from app.identity.tracklists import Item, align
from app.library import artists as artists_
from app.library import editor, track_joins
from app.library import files as library_files
from app.library.importer import album_reldir
from app.library.layout import library_abs
from app.library.quality import rank
from app.lyrics import similarity as lyrics_similarity
from app.matching.normalize import clean_edition_marker, has_cyrillic
from app.models.artists import AlbumArtist, Artist, ArtistApart, ArtistLink, ArtistName, ArtistRef, TrackArtist
from app.models.catalog import ArtistCatalogRelease, CatalogReleaseRef
from app.models.library import Album, SongTrack, Track, TrackApart, TrackFile
from app.words import count

# «Алексей Хвостенко (Хвост)», «Yegor Letov [Егор Летов]»: a name and, in brackets, another one of the same person
ALIAS = re.compile(r"^(.+?)\s*[(\[]\s*([^()\[\]]+?)\s*[)\]]\s*$")
# Sure: an alias and a recording and an album; or three recordings. Asked: two clues of any kind (or two recordings).
BANDS = Bands(sure=9, ask=5)
ALIAS_WEIGHT = 4
SOUND_WEIGHT, SOUND_MOST = 3, 3  # each recording under both, the first three counted
ALBUM_WEIGHT = {"title": 2, "title+cover": 3, "tracks+cover": 3}
CATALOG_WEIGHT = 5  # shared solo discography across different catalogs: enough to ask (and let AI judge)
CATALOG_SURE_MIN = 10  # >=10 shared solo releases across disjoint catalogs without conflict: sure by rule
CATALOG_SURE_WEIGHT = 9


_UPLOADER_ARTIST_RE = re.compile(
    r"(?:\b(?:fan\s*club|official\s+channel|reupload|reuploaded)\b|\s+(?:russia|archive|topic)\s*$)",
    re.I,
)


def better(f: TrackFile | None, t: Track) -> tuple:
    """Which of the files of one recording plays when their tracks are one: official artist over fan re-uploader,
    uncensored over clean, higher audio quality (catalog over YouTube rip on ties), album over loose track, older id."""
    not_clean = t.explicit is not False and clean_edition_marker(t.title) is not False
    from_catalog = f is not None and (f.source or "") not in ("ytdlp", "youtube", "")
    return (
        not bool(_UPLOADER_ARTIST_RE.search(t.artist or "")),
        not_clean,
        rank(f.codec, f.bitrate_kbps) or 0 if f else -1,
        t.explicit is True,
        from_catalog,
        t.album_id is not None,
        bool(t.isrc),
        -t.id,
    )


def _pair(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


async def _credits(s: AsyncSession, track_ids: set[int]) -> dict[int, set[int]]:
    out: dict[int, set[int]] = defaultdict(set)
    for track_id, artist_id in (await s.execute(select(TrackArtist.track_id, TrackArtist.artist_id)
                                                .where(TrackArtist.track_id.in_(track_ids)))).all():
        out[track_id].add(artist_id)
    return out


async def _catalog_overlaps(s: AsyncSession, who: set[int]) -> dict[tuple[int, int], list[str]]:
    """Pairs of artists with disjoint catalog profiles (never two distinct profiles on one catalog) whose saved
    solo discographies share the same releases (same title and exact release day) across different catalogs.

    Uses the indexed columns `(title_key, release_day)` with `is_solo IS TRUE` in SQL so only colliding keys are
    transferred to Python instead of scanning all 850k+ JSONB rows.
    """
    if not who:
        return {}
    who_list = list(who)
    refs_rows: list[tuple[int, str]] = []
    for start in range(0, len(who_list), 500):
        refs_rows.extend((await s.execute(
            select(ArtistRef.artist_id, ArtistRef.ref).where(ArtistRef.artist_id.in_(who_list[start : start + 500]))
        )).all())
    if len(refs_rows) < 2:
        return {}
    by_source: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    profile_owner: dict[str, int] = {}
    for artist_id, ref in refs_rows:
        src = ref.partition(":")[0]
        by_source[artist_id][src].add(ref)
        profile_owner[ref] = artist_id

    # Step 1: SQL GROUP BY over indexed `(title_key, release_day)` where `is_solo IS TRUE` to find only colliding keys.
    colliding = (
        select(CatalogReleaseRef.title_key, CatalogReleaseRef.release_day)
        .join(ArtistCatalogRelease, ArtistCatalogRelease.release_ref == CatalogReleaseRef.ref)
        .join(ArtistRef, ArtistRef.ref == ArtistCatalogRelease.profile_ref)
        .where(
            CatalogReleaseRef.is_solo.is_(True),
            CatalogReleaseRef.title_key.is_not(None),
            CatalogReleaseRef.release_day.is_not(None),
        )
        .group_by(CatalogReleaseRef.title_key, CatalogReleaseRef.release_day)
        .having(func.count(func.distinct(ArtistRef.artist_id)) >= 2)
        .subquery()
    )
    rows = (await s.execute(
        select(
            ArtistRef.artist_id,
            CatalogReleaseRef.ref,
            CatalogReleaseRef.title_key,
            CatalogReleaseRef.release_day,
            CatalogReleaseRef.album_json["title"].astext,
        )
        .join(ArtistCatalogRelease, ArtistCatalogRelease.profile_ref == ArtistRef.ref)
        .join(CatalogReleaseRef, CatalogReleaseRef.ref == ArtistCatalogRelease.release_ref)
        .join(
            colliding,
            (colliding.c.title_key == CatalogReleaseRef.title_key)
            & (colliding.c.release_day == CatalogReleaseRef.release_day),
        )
        .where(CatalogReleaseRef.is_solo.is_(True))
    )).all()
    if not rows:
        return {}

    by_key: dict[tuple[str, str], list[tuple[int, str, str]]] = defaultdict(list)
    involved_artists: set[int] = set()
    for idx, (artist_id, release_ref, tkey, day, raw_title) in enumerate(rows):
        if idx and idx % 1000 == 0:
            await asyncio.sleep(0)
        if artist_id not in who or not tkey or not day:
            continue
        title = (raw_title or tkey).strip()
        involved_artists.add(artist_id)
        by_key[(tkey, day)].append((artist_id, release_ref.partition(":")[0], title))

    shared: dict[tuple[int, int], dict[tuple[str, str], str]] = defaultdict(dict)
    for k_idx, (key, entries) in enumerate(by_key.items()):
        if k_idx and k_idx % 500 == 0:
            await asyncio.sleep(0)
        if len(entries) < 2:
            continue
        for i, (a, sa, ta) in enumerate(entries):
            for b, sb, tb in entries[i + 1 :]:
                if a == b or sa == sb:
                    continue
                pair = _pair(a, b)
                if key not in shared[pair]:
                    shared[pair][key] = ta if has_cyrillic(ta) or not has_cyrillic(tb) else tb
    if not shared:
        return {}

    # Step 2: Count total distinct solo releases only for the few artists in colliding pairs.
    pair_artists = list({i for pair in shared for i in pair})
    totals: dict[int, int] = {}
    for start in range(0, len(pair_artists), 500):
        chunk = pair_artists[start : start + 500]
        total_rows = (await s.execute(
            select(
                ArtistRef.artist_id,
                func.count(func.distinct(CatalogReleaseRef.title_key + "|" + CatalogReleaseRef.release_day)),
            )
            .join(ArtistCatalogRelease, ArtistCatalogRelease.profile_ref == ArtistRef.ref)
            .join(CatalogReleaseRef, CatalogReleaseRef.ref == ArtistCatalogRelease.release_ref)
            .where(ArtistRef.artist_id.in_(chunk), CatalogReleaseRef.is_solo.is_(True))
            .group_by(ArtistRef.artist_id)
        )).all()
        for aid, cnt in total_rows:
            totals[int(aid)] = int(cnt)

    out: dict[tuple[int, int], list[str]] = {}
    for pair, matched in shared.items():
        a, b = pair
        if any(by_source[a][src] and by_source[b][src] and by_source[a][src] != by_source[b][src]
               for src in by_source[a].keys() & by_source[b].keys()):
            continue
        n, smaller = len(matched), min(totals.get(a, 0), totals.get(b, 0))
        if n >= 2 and (n * 2 >= smaller or n >= 5):
            out[pair] = list(matched.values())
    return out


async def _recordings(s: AsyncSession, sound: dict[tuple[int, int], float]) -> dict[tuple[int, int], list[tuple[int, int]]]:
    """Pairs of artists -> the pairs of tracks, one of each, that are one recording: credited alike but for these
    two (the rest of the credits — a band they play with — the same)."""
    out: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    pairs = {pair: score for pair, score in sound.items() if score >= SAME_AUDIO}
    if not pairs:
        return out
    ids = {tid for pair in pairs for tid in pair}
    credits = await _credits(s, ids)
    facts = {t.id: recording(t) for t in await s.scalars(select(Track).where(Track.id.in_(ids)))}
    apart = set((await s.execute(select(TrackApart.low_id, TrackApart.high_id)
                                .where(TrackApart.low_id.in_(ids), TrackApart.high_id.in_(ids)))).all())
    songs = dict((await s.execute(select(SongTrack.track_id, SongTrack.song_id).where(SongTrack.track_id.in_(ids)))).all())
    for (x, y), score in pairs.items():
        if x not in facts or y not in facts or (x, y) in apart or (x in songs and songs[x] == songs.get(y)):
            continue
        evidence = compare(facts[x], facts[y], sound=score)
        if not evidence.same_sound or not evidence.title_matches:
            continue
        a, b = credits.get(x, set()), credits.get(y, set())
        only_a, only_b = a - b, b - a
        if len(only_a) == 1 and len(only_b) == 1:
            (ia,), (ib,) = only_a, only_b
            out[_pair(ia, ib)].append((x, y) if ia < ib else (y, x))
    return out


async def _cover(album: Album) -> bytes | None:
    """The album's cover as covers are compared (`release_matches.pixels`); None: it has none."""
    p = library_abs(album_reldir(album)) / "cover.jpg"
    if not await asyncio.to_thread(p.is_file):
        return None
    try:
        return await asyncio.to_thread(pixels, await asyncio.to_thread(p.read_bytes))
    except (OSError, ValueError):
        return None


async def _tracklists(s: AsyncSession, album_ids: list[int]) -> dict[int, list[Item]]:
    """Album -> its tracks as tracklists are compared, in their order (disc, number)."""
    out: dict[int, list[Item]] = defaultdict(list)
    for album_id, length, isrc, title in (await s.execute(
            select(Track.album_id, Track.duration_s, Track.isrc, Track.title).where(Track.album_id.in_(album_ids))
            .order_by(Track.album_id, Track.disc_no, Track.track_no, Track.id))).all():
        if album_id is not None:
            out[album_id].append(Item(length=length, code=isrc, version=names.version(title)))
    return out


def _same_tracks(x: list[Item], y: list[Item]) -> bool:
    """Two albums of one release as far as their tracks tell: those of the one with fewer (not all are downloaded)
    each paired in order with one of the other — two at least."""
    lined = align(x, y)
    return len(lined.pairs) >= 2 and len(lined.pairs) == min(lined.left, lined.right)


async def same_albums(s: AsyncSession, goes: list[Album], stays: list[Album]) -> list[tuple[Album, Album, str]]:
    """Each album of `goes` and the album of `stays` it is — `(goes, stays, how)`, `how` one of `ALBUM_WEIGHT`: by
    its name (of several, the one with more tracks; «title+cover» where the covers are one too), else by its tracks
    under the same cover («tracks+cover»)."""

    ids = [a.id for a in (*goes, *stays)]
    lists = await _tracklists(s, ids) if ids else {}
    covers: dict[int, bytes | None] = {}

    async def cover(a: Album) -> bytes | None:
        if a.id not in covers:
            covers[a.id] = await _cover(a)
        return covers[a.id]

    named: dict[str, Album] = {}
    for a in sorted(stays, key=lambda a: (len(lists.get(a.id, [])), -a.id)):
        named[names.title(a.title)] = a
    out = []
    for a in sorted(goes, key=lambda a: a.id):
        if (b := named.get(names.title(a.title))) is not None and b.id != a.id:
            out.append((a, b, "title+cover" if same_picture(await cover(a), await cover(b)) else "title"))
            continue
        for b in stays:
            if (b.id != a.id and _same_tracks(lists.get(a.id, []), lists.get(b.id, []))
                    and same_picture(await cover(a), await cover(b))):
                out.append((a, b, "tracks+cover"))
                break
    return out


async def find(
    s: AsyncSession,
    sound_pairs: dict[tuple[int, int], float],
    music: dict[int, int],
    *,
    lyric_pairs: list[tuple[int, int, float]] | None = None,
) -> list[dict[str, Any]]:
    """The cases of the library: `{"into", "other", "clues": [Clue.out()], "score", "sure"}` — `into` the artist who
    stays (more music; a name without brackets), `sure` the band (`BANDS`). `sound_pairs`: direct comparisons by
    sound; `music`: tracks per artist. Pairs said to be two people, or two projects of one, are not cases."""
    who = {a.id: a for a in (await s.execute(select(Artist).where(Artist.merged_into_id.is_(None),
                                                                  Artist.id.in_(list(music))))).scalars()}
    if len(who) < 2:
        return []
    off = {tuple(r) for r in (await s.execute(select(ArtistApart.low_id, ArtistApart.high_id))).all()}
    off |= {tuple(r) for r in (await s.execute(select(ArtistLink.low_id, ArtistLink.high_id))).all()}
    clues: dict[tuple[int, int], list[Clue]] = defaultdict(list)

    # an alias in the name, which is the other's name (or one of its spellings)
    holders: dict[str, set[int]] = defaultdict(set)
    for idx, (artist_id, name_key) in enumerate((await s.execute(select(ArtistName.artist_id, ArtistName.key))).all()):
        if idx and idx % 1000 == 0:
            await asyncio.sleep(0)
        if artist_id in who:
            holders[name_key].add(artist_id)
    for idx, a in enumerate(who.values()):
        if idx and idx % 1000 == 0:
            await asyncio.sleep(0)
        holders[names.key(a.name)].add(a.id)
    for idx, a in enumerate(who.values()):
        if idx and idx % 1000 == 0:
            await asyncio.sleep(0)
        if (m := ALIAS.match(a.name)) is None:
            continue
        for part in m.groups():
            for b in holders.get(names.key(part), set()) - {a.id}:
                if not any(c.kind == "alias" for c in clues[_pair(a.id, b)]):
                    clues[_pair(a.id, b)].append(Clue("alias", ALIAS_WEIGHT, f"В имени «{a.name}» — «{who[b].name}»"))

    # one recording under both
    sound = await _recordings(s, sound_pairs)
    for pair, tracks in sound.items():
        if all(i in who for i in pair):
            n = len(tracks)
            clues[pair].append(Clue("sound", SOUND_WEIGHT * min(n, SOUND_MOST), f"{count(n, 'запись', 'записи', 'записей')} звучат одинаково"))

    # shared solo discography across different catalogs («Операция Пластилин» on Deezer/YM, «Operation Plasticine» on Spotify)
    for pair, titles in (await _catalog_overlaps(s, set(who))).items():
        n = len(titles)
        shown = ", ".join(f"«{t}»" for t in titles[:3]) + ("…" if n > 3 else "")
        weight = CATALOG_SURE_WEIGHT if n >= CATALOG_SURE_MIN else CATALOG_WEIGHT
        clues[pair].append(Clue("catalog", weight,
                                f"В каталогах {count(n, 'общий релиз', 'общих релиза', 'общих релизов')}: {shown}"))

    # identical lyrics sung under two different artist entries (covers/translit/aliases)
    if lyric_pairs is None:
        lyric_pairs = await lyrics_similarity.find_lyric_twin_pairs(s)
    if lyric_pairs:
        l_ids = {tid for a_tid, b_tid, _ in lyric_pairs for tid in (a_tid, b_tid)}
        l_credits = await _credits(s, l_ids)
        by_artist_pair: dict[tuple[int, int], int] = defaultdict(int)
        for a_tid, b_tid, _cont in lyric_pairs:
            ca, cb = l_credits.get(a_tid, set()), l_credits.get(b_tid, set())
            only_a, only_b = ca - cb, cb - ca
            if len(only_a) == 1 and len(only_b) == 1:
                (ia,), (ib,) = only_a, only_b
                if ia in who and ib in who:
                    by_artist_pair[_pair(ia, ib)] += 1
        for pair, n in by_artist_pair.items():
            if n >= 2:
                clues[pair].append(Clue("lyrics", 2 * min(n, 2),
                                        f"{count(n, 'песня', 'песни', 'песен')} с одинаковым текстом"))

    # one album under both — asked ONLY of the pairs something else tells already (scoped SQL, never all 15k albums)
    clue_artists = list({aid for pair in clues for aid in pair})
    by_artist: dict[int, list[Album]] = defaultdict(list)
    for start in range(0, len(clue_artists), 500):
        chunk = clue_artists[start : start + 500]
        for album, artist_id in (await s.execute(
            select(Album, AlbumArtist.artist_id)
            .join(AlbumArtist, AlbumArtist.album_id == Album.id)
            .where(AlbumArtist.artist_id.in_(chunk))
        )).all():
            if artist_id in who:
                by_artist[artist_id].append(album)
    for p_idx, pair in enumerate(list(clues)):
        if p_idx and p_idx % 20 == 0:
            await asyncio.sleep(0)
        a, b = pair
        for x, y, how in (await same_albums(s, by_artist.get(a, []), by_artist.get(b, [])))[:1]:
            text = {"title": f"Альбом «{y.title}»: то же название",
                    "title+cover": f"Альбом «{y.title}»: та же обложка и название",
                    "tracks+cover": f"«{x.title}» и «{y.title}» — один альбом: те же треки по длительности и обложка"}[how]
            clues[pair].append(Clue("album", ALBUM_WEIGHT[how], text))

    out = []
    order = ("alias", "sound", "album", "catalog", "lyrics")
    for (a, b), found in clues.items():
        if (a, b) in off:
            continue
        # Same-name artist pairs belong to deterministic `ONE_NAME` in `find_artists`, not `twin`.
        if artists_.key(who[a].name) == artists_.key(who[b].name):
            continue
        judged = judge(found, BANDS)
        if judged.band == "no":
            continue
        into, other = sorted((a, b), key=lambda i: (-music.get(i, 0), bool(ALIAS.match(who[i].name)),
                                                     not has_cyrillic(who[i].name), i))
        out.append({"into": into, "other": other, "score": judged.score, "sure": judged.one,
                    "clues": [c.out() for c in sorted(found, key=lambda c: order.index(c.kind))]})
    return out


async def plan(s: AsyncSession, other: int, into: int, sound_pairs: dict[tuple[int, int], float]) -> dict[str, Any]:
    """What joining the two does to the library as it is now: `{"albums": [{"source", "target"}], "tracks":
    [{"gone", "keep"}]}` — each album of `other` into the album of `into` it is (`same_albums`), each recording of
    both into one track (the better file stays)."""

    owned: dict[int, list[Album]] = defaultdict(list)
    for album, artist_id in (await s.execute(select(Album, AlbumArtist.artist_id).join(AlbumArtist, AlbumArtist.album_id == Album.id)
                                             .where(AlbumArtist.artist_id.in_((other, into))))).all():
        owned[artist_id].append(album)
    mine = {a.id for a in owned.get(into, [])}
    albums = [{"source": a.id, "target": b.id}
              for a, b, _ in await same_albums(s, [a for a in owned.get(other, []) if a.id not in mine], owned.get(into, []))]

    pairs = (await _recordings(s, sound_pairs)).get(_pair(other, into), [])
    tracks = []
    if pairs:
        rows = {t.id: t for t in (await s.execute(select(Track).where(Track.id.in_({i for p in pairs for i in p})))).scalars()}
        files = await library_files.mains(s, list(rows))
        taken: set[int] = set()
        for x, y in pairs:
            if x not in rows or y not in rows or x in taken or y in taken:
                continue
            keep, gone = sorted((x, y), key=lambda i: better(files.get(i), rows[i]), reverse=True)
            if gone in files and keep in files:
                tracks.append({"gone": gone, "keep": keep})
                taken |= {x, y}
    return {"albums": albums, "tracks": tracks}


async def apply(s: AsyncSession, user_id: int, other: Artist, into: Artist, steps: dict[str, Any],
                skip: set[str]) -> dict[str, Any]:
    """Join the case, all of it but the `skip`ped steps («artist», «album:<id>», «track:<id>»), in order: the
    artist, the albums, the tracks. Returns what `revert` takes back."""

    undo: dict[str, Any] = {"artist": None, "albums": [], "tracks": []}
    if "artist" not in skip:
        undo["artist"] = await artists_.merge(s, user_id, into, other)
    for step in steps["albums"]:
        if f"album:{step['source']}" in skip:
            continue
        source, target = await s.get(Album, step["source"]), await s.get(Album, step["target"])
        if source is not None and target is not None:
            undo["albums"].append({"target": target.id, "joined": await editor.join_albums(s, source, target)})
    for step in steps["tracks"]:
        if f"track:{step['gone']}" in skip:
            continue
        gone, keep = await s.get(Track, step["gone"]), await s.get(Track, step["keep"])
        if gone is not None and keep is not None:
            undo["tracks"].append({"keep": keep.id, "joined": await track_joins.join(s, gone, keep, user_id=user_id)})
    return undo


async def revert(s: AsyncSession, user_id: int, other: Artist, into: Artist, undo: dict[str, Any]) -> set[int]:
    """`apply` taken back, the other way round: the tracks parted, the albums made again, the artists apart.
    `tracks.Parted` / ValueError: a step can no longer be taken back as it was. Returns the playlists changed."""

    playlists: set[int] = set()
    for step in reversed(undo.get("tracks") or []):
        keep = await s.get(Track, step["keep"])
        if keep is None:
            raise track_joins.Parted("Трека, с которым объединили копию, уже нет")
        _back, changed = await track_joins.part(s, keep, step["joined"], user_id=user_id)
        playlists |= changed
    for step in reversed(undo.get("albums") or []):
        target = await s.get(Album, step["target"])
        if target is None:
            raise ValueError("Альбома, с которым объединили, уже нет")
        await editor.part_albums(s, target, step["joined"])
    if undo.get("artist") is not None:
        await artists_.unmerge(s, user_id, into, other, undo["artist"])
    return playlists
