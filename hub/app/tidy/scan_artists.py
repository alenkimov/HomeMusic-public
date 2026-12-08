"""Artists: one person under two names, two artists who are one, and a catalog's empty page tied to an artist."""

from __future__ import annotations

import difflib
from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.profiles import apart_in_a_catalog
from app.identity import names as identity_names
from app.identity.recordings import ROUNDING_S
from app.library import acoustic
from app.library import artists as artists_
from app.matching.normalize import has_cyrillic
from app.models.artists import (
    AlbumArtist,
    Artist,
    ArtistApart,
    ArtistLink,
    ArtistName,
    ArtistProfileCheck,
    ArtistRef,
    TrackArtist,
)
from app.models.library import Album, Track
from app.models.tidy import TidyProposal
from app.tidy import ai, kinds, twins
from app.tidy.scan_subjects import (
    music_counts,
    tracks_word,
    with_open_proposal,
)


async def _sample(s: AsyncSession, artist_ids: set[int], n: int = 5) -> dict[int, dict[str, list[str]]]:
    """A few of each artist's tracks and albums by name: what the AI is shown to tell who they are."""
    out: dict[int, dict[str, list[str]]] = {i: {"tracks": [], "albums": []} for i in artist_ids}
    if not artist_ids:
        return out
    for artist_id, title in (await s.execute(select(TrackArtist.artist_id, Track.title).join(Track, Track.id == TrackArtist.track_id)
                                             .where(TrackArtist.artist_id.in_(artist_ids)).order_by(Track.id))).all():
        if len(out[artist_id]["tracks"]) < n:
            out[artist_id]["tracks"].append(title)
    for artist_id, title in (await s.execute(select(AlbumArtist.artist_id, Album.title).join(Album, Album.id == AlbumArtist.album_id)
                                             .where(AlbumArtist.artist_id.in_(artist_ids)).order_by(Album.id))).all():
        if len(out[artist_id]["albums"]) < n:
            out[artist_id]["albums"].append(title)
    return out


async def find_twins(s: AsyncSession, budget: ai.Budget | None) -> int:
    """One person under two names, with their albums and tracks (`app/tidy/twins.py`): one case each. A case the
    rule is sure of is the rule's; one it would ask about is the AI's to judge first, from the clues and a few tracks
    and albums of each — sure, it is the AI's sure answer (done by itself where «Доверие» lets it); else a person is
    asked, the AI's word beside. A case found before the AI could be asked is judged so too while it is open. The
    plain question of joining the two (section «Исполнители»), where it was open, is the case's now."""
    busy = await with_open_proposal(s, "twins")
    music = await music_counts(s)
    cases = []
    for case in await twins.find(s, await acoustic.main_file_pairs(), music):
        into, other = case["into"], case["other"]
        if ("artist", into) in busy:
            continue
        open_case = (await s.execute(select(TidyProposal).where(
            TidyProposal.kind == "twin", TidyProposal.state == "open", TidyProposal.subject_id == other,
            TidyProposal.to_json["into"].as_integer() == into))).scalar_one_or_none()
        if ("artist", other) in busy and (open_case is None or open_case.sure or open_case.by == "ai"):
            continue  # asked already, and nothing left to judge of it
        busy |= {("artist", other), ("artist", into)}
        cases.append((case, open_case))
    if not cases:
        return 0
    who = {a.id: a for a in (await s.execute(select(Artist).where(
        Artist.id.in_({i for c, _ in cases for i in (c["into"], c["other"])})))).scalars()}

    judged: dict[int, dict] = {}
    declined: set[int] = set()
    doubtful = [k for k, (c, _) in enumerate(cases) if not c["sure"]]
    if budget is not None and doubtful:
        sample = await _sample(s, {i for k in doubtful for i in (cases[k][0]["into"], cases[k][0]["other"])})
        questions = [{"id": k, "a": who[c["other"]].name, "a_tracks": sample[c["other"]]["tracks"],
                      "a_albums": sample[c["other"]]["albums"], "b": who[c["into"]].name,
                      "b_tracks": sample[c["into"]]["tracks"], "b_albums": sample[c["into"]]["albums"],
                      "clues": [x["text"] for x in c["clues"]]}
                     for k in doubtful for c in [cases[k][0]]]
        judged = {item["id"]: item for item in await ai.ask(s, budget, "twin", questions)}
        split = await apart_in_a_catalog(s, ((cases[k][0]["into"], cases[k][0]["other"]) for k in judged))
        for k, item in judged.items():
            if item.get("sure") and (cases[k][0]["into"], cases[k][0]["other"]) in split:
                item["sure"] = False
                item["why"] = f"{item.get('why') or 'Похоже, один человек'}. Но в каталоге это два разных профиля"
        # asked and left out: the AI thinks they are two, or cannot tell (a call that failed is not asked: it stays)
        unanswered = {q["id"] for q in await ai.unasked(s, "twin", questions)}
        declined = {k for k in doubtful if k not in judged and k not in unanswered}

    n = 0
    for k, (case, open_case) in enumerate(cases):
        into, other = case["into"], case["other"]
        said = "; ".join(c["text"] for c in case["clues"])
        by, sure, why = "rule", case["sure"], said
        if k in judged:
            by, sure = "ai", bool(judged[k].get("sure"))
            why = str(judged[k].get("why") or "Похоже, один человек")
        elif k in declined:
            why = f"{said}. ИИ не подтвердил, что это один человек"
        if open_case is not None:  # found before: judged now, the question stays the one asked
            open_case.by, open_case.sure, open_case.why = by, sure, why[:300]
            continue
        a, b = who[other], who[into]
        made = await kinds.offer(
            s, kind="twin", subject_type="artist", subject_id=other, was={"apart": True}, to={"into": into},
            show={"what": "Исполнитель", "name": a.name, "line": tracks_word(music.get(other, 0)), "artist_id": other,
                  "into_name": b.name, "into_line": tracks_word(music.get(into, 0)), "clues": case["clues"]},
            by=by, sure=sure, why=why)
        if made:
            await s.execute(delete(TidyProposal).where(
                TidyProposal.kind == "artist", TidyProposal.state == "open",
                or_((TidyProposal.subject_id == other) & (TidyProposal.to_json["into"].as_integer() == into),
                    (TidyProposal.subject_id == into) & (TidyProposal.to_json["into"].as_integer() == other))))
            n += 1
    await s.flush()
    return n


# what a tag leaves at the edges of a name that is no part of it: an escape's backslash, a stray question mark
_FRAY = " \\/?*_|~^`\"'"


def _frayed(name: str) -> bool:
    """A name with something at its edges that is no part of it («lovesickle\\», «фрэнк?»)."""
    return name != name.strip(_FRAY)


ONE_NAME = "Одно имя, и ни в одном каталоге это не два разных исполнителя"


ONE_NAME_APART = "Одно имя, но в каталоге это два разных профиля — возможно, тёзки"


ONE_NAME_ASKED = "Два исполнителя с одним именем — возможно, это один"  # how it was asked before ONE_NAME was told


async def find_artists(s: AsyncSession, budget: ai.Budget | None) -> int:
    """Two artists who read the same in Latin letters are one (by rule); names that look alike are asked about."""
    busy = await with_open_proposal(s, "artists") | await with_open_proposal(s, "twins")  # a case of the two is their question
    music = await music_counts(s)
    who = {a.id: a for a in (await s.execute(select(Artist).where(Artist.merged_into_id.is_(None), Artist.id.in_(list(music))))).scalars()}
    if len(who) < 2:
        return 0
    spellings: dict[int, set[str]] = defaultdict(set)
    for artist_id, name in (await s.execute(select(ArtistName.artist_id, ArtistName.name))).all():
        if artist_id in who:
            spellings[artist_id].add(name)
    for a in who.values():
        spellings[a.id].add(a.name)
    pairs_off = {tuple(r) for r in (await s.execute(select(ArtistApart.low_id, ArtistApart.high_id))).all()}
    pairs_off |= {tuple(r) for r in (await s.execute(select(ArtistLink.low_id, ArtistLink.high_id))).all()}

    def off(a: int, b: int) -> bool:
        return (min(a, b), max(a, b)) in pairs_off

    # how many of each artist's track titles are written in Cyrillic: which spelling of one artist stays
    titles: dict[int, tuple[int, int]] = {a: (n, cyr) for a, n, cyr in (await s.execute(
        select(TrackArtist.artist_id, func.count(), func.count().filter(Track.title.op("~")("[А-Яа-яЁё]")))
        .join(Track, Track.id == TrackArtist.track_id).group_by(TrackArtist.artist_id))).all()}

    def stays(ids: Iterable[int]) -> list[int]:
        """The spellings of one artist, the one that stays first. Never one frayed at its edges (`_frayed`: a tag's
        «lovesickle\\», «фрэнк?») over a clean one. Of a name in Cyrillic and one in Latin letters,
        the one written as their songs are (most of the titles of all of them): «Земфира», not «Zemfira», though
        «Zemfira» has more tracks; «Eminem», not the «Эминем» a catalog wrote. Else the one with more music."""
        ids = list(ids)
        scripts = {has_cyrillic(who[i].name) for i in ids}
        n = sum(titles.get(i, (0, 0))[0] for i in ids)
        cyr = sum(titles.get(i, (0, 0))[1] for i in ids)
        want = (cyr * 2 >= n) if len(scripts) == 2 and n else None
        return sorted(ids, key=lambda i: (_frayed(who[i].name), want is not None and has_cyrillic(who[i].name) != want,
                                          -music.get(i, 0), not has_cyrillic(who[i].name), i))

    def into_of(a: int, b: int) -> tuple[int, int]:
        x, y = stays((a, b))
        return x, y

    async def offer(into: int, other: int, by: str, sure: bool, why: str) -> int:
        if ("artist", other) in busy or ("artist", into) in busy:
            return 0
        busy.add(("artist", other))
        o, i = who[other], who[into]
        return await kinds.offer(
            s, kind="artist", subject_type="artist", subject_id=other, was={"apart": True}, to={"into": into},
            show={"what": "Исполнитель", "line": tracks_word(music.get(other, 0)), "artist_id": other,
                  "into_name": i.name, "into_line": tracks_word(music.get(into, 0)), "name": o.name},
            by=by, sure=sure, why=why)

    folded: dict[str, set[int]] = defaultdict(set)
    for artist_id, names in spellings.items():
        for name in names:
            if f := artists_.fold(name):
                folded[f].add(artist_id)
    n = 0
    joined: set[tuple[int, int]] = set()
    same: list[tuple[int, int]] = []
    for ids in folded.values():
        if len(ids) < 2:
            continue
        ordered = stays(ids)
        into = ordered[0]
        for other in ordered[1:]:
            if not off(into, other):
                joined.add((min(into, other), max(into, other)))
                same.append((into, other))
    # One name, two records: the catalogs found the artist apart (pyrokinesis of Deezer and Yandex, and of Spotify)
    # — one artist, by rule. Namesakes are what a catalog itself has as two profiles (two «Mirèle» on Spotify): a
    # person decides. The questions asked so before this was told are answered so too.
    split = await apart_in_a_catalog(s, same)
    told = {(p.subject_id, int(p.to_json.get("into", 0))): p for p in (await s.execute(select(TidyProposal).where(
        TidyProposal.kind == "artist", TidyProposal.by == "rule", TidyProposal.state == "open",
        TidyProposal.why == ONE_NAME_ASKED))).scalars()}
    for into, other in same:
        if artists_.key(who[other].name) != artists_.key(who[into].name):
            n += await offer(into, other, "rule", True, f"«{who[other].name}» и «{who[into].name}» читаются одинаково")
            continue
        apart = (into, other) in split
        sure, why = (False, ONE_NAME_APART) if apart else (True, ONE_NAME)
        if (p := told.get((other, into))) is not None:
            p.sure, p.why = sure, why
            busy.add(("artist", other))
            continue
        n += await offer(into, other, "rule", sure, why)
    if budget is None:
        return n
    # names that look alike: within the names that begin alike, those nearly the same
    keys = {i: artists_.fold(a.name) for i, a in who.items()}
    blocks: dict[str, list[int]] = defaultdict(list)
    for i, k in keys.items():
        if len(k) >= 3:
            blocks[k[:2]].append(i)
    pairs: list[tuple[int, int]] = []
    seen_pairs: set[tuple[int, int]] = set()
    for ids in blocks.values():
        for x, a in enumerate(ids):
            for b in ids[x + 1:]:
                ka, kb = keys[a], keys[b]
                pair = (min(a, b), max(a, b))
                if ka == kb or pair in joined or pair in seen_pairs or off(a, b):
                    continue
                ratio = difflib.SequenceMatcher(None, ka, kb).ratio()
                cross = has_cyrillic(who[a].name) != has_cyrillic(who[b].name)
                if (ka.replace(" ", "") == kb.replace(" ", "") or ratio >= 0.86
                        or (cross and min(len(ka), len(kb)) >= 7 and len(ka.split()) == len(kb.split()) and ratio >= 0.75)):
                    seen_pairs.add(pair)
                    pairs.append(into_of(a, b))
    # cross-script artists sharing a local track with the exact same title and duration (e.g. translated band name)
    by_track: dict[str, list[tuple[int, int | None]]] = defaultdict(list)
    for artist_id, title, duration_s in (await s.execute(
        select(TrackArtist.artist_id, Track.title, Track.duration_s)
        .join(Track, Track.id == TrackArtist.track_id)
        .where(TrackArtist.artist_id.in_(list(who)))
    )).all():
        tkey = identity_names.title(title)
        if len(tkey) >= 4:
            by_track[tkey].append((artist_id, duration_s))
    for entries in by_track.values():
        if len(entries) < 2 or len(entries) > 8:
            continue
        for x, (a, da) in enumerate(entries):
            for b, db in entries[x + 1:]:
                pair = (min(a, b), max(a, b))
                if a == b or pair in joined or pair in seen_pairs or off(a, b):
                    continue
                if has_cyrillic(who[a].name) == has_cyrillic(who[b].name):
                    continue
                if da is not None and db is not None and abs(da - db) <= ROUNDING_S:
                    seen_pairs.add(pair)
                    pairs.append(into_of(a, b))
    sample: dict[int, list[str]] = defaultdict(list)
    wanted = {i for p in pairs for i in p}
    if wanted:
        for artist_id, title in (await s.execute(select(TrackArtist.artist_id, Track.title).join(Track, Track.id == TrackArtist.track_id)
                                                 .where(TrackArtist.artist_id.in_(wanted)).order_by(Track.id))).all():
            if len(sample[artist_id]) < 3:
                sample[artist_id].append(title)
    questions = [{"id": k, "a": who[a].name, "a_tracks": sample.get(a, []), "b": who[b].name, "b_tracks": sample.get(b, [])}
                 for k, (a, b) in enumerate(pairs)]
    answers = await ai.ask(s, budget, "artist", questions)
    split = await apart_in_a_catalog(s, (pairs[item["id"]] for item in answers))
    for item in answers:
        if not item.get("sure"):  # «мало данных», «разные группы»: no question for a person
            continue
        into, other = pairs[item["id"]]
        sure, why = True, str(item.get("why") or "Похоже, один исполнитель")
        if (into, other) in split:  # the AI's word against the catalog's: a person decides
            sure, why = False, f"{why}. Но в каталоге это два разных профиля"
        n += await offer(into, other, "ai", sure, why)
    return n


_CATALOG = {"sp": "Spotify", "am": "Apple Music", "dz": "Deezer", "ym": "Яндекс Музыке"}


async def find_profiles(s: AsyncSession) -> int:
    """A catalog's record tied to an artist that has no music of its own (as its page last said: `catalog.profiles`)
    — an empty page («Почти счастье» on Spotify beside the real «почтисчастье»): untied, by rule. Nobody is asked
    for it: its page is put together with the artist's anyway, every few days."""

    busy = await with_open_proposal(s, "artists")
    rows = (await s.execute(
        select(ArtistRef.ref, Artist.id, Artist.name).join(Artist, Artist.id == ArtistRef.artist_id)
        .join(ArtistProfileCheck, ArtistProfileCheck.ref == ArtistRef.ref)
        .where(ArtistProfileCheck.releases == 0, Artist.merged_into_id.is_(None)))).all()
    music = await music_counts(s)
    n = 0
    for ref, artist_id, name in rows:
        if ("artist", artist_id) in busy:
            continue
        where = _CATALOG.get(ref.partition(":")[0], "каталоге")
        n += await kinds.offer(
            s, kind="profile", subject_type="artist", subject_id=artist_id, was={"tied": ref}, to={"untie": ref},
            show={"what": "Исполнитель", "name": name, "artist_id": artist_id, "line": tracks_word(music.get(artist_id, 0)),
                  "ref": ref},
            by="rule", sure=True, why=f"Пустая страница в {where}: ни одного своего релиза — отвязать")
    return n
