"""Artists: one person under two names, two artists who are one, and a catalog's empty page tied to an artist."""

from __future__ import annotations

import asyncio
import difflib
import re
from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.profiles import apart_in_a_catalog
from app.identity import names as identity_names
from app.identity.recordings import ROUNDING_S
from app.library import acoustic
from app.library import artists as artists_
from app.matching.normalize import clean_isrc, has_cyrillic, normalize_title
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
from app.models.catalog import ArtistCatalogRelease, CatalogReleaseRef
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


_CONTRADICTORY_WHY_RE = re.compile(
    r"разные\s+(?:артист|исполнител|групп|люди|проект)|тёзки|тезки|однофамильц"
    r"|не\s+один\s+(?:и\s+тот\s+же|человек|исполнитель)|не\s+сход(?:н|ятся)"
    r"|мало\s+данных|недостаточно\s+данных|неясно|не\s+уверен|разн(?:ые|ых)\s+профил"
    r"|одного\s+артиста\s+нельзя|коллективный\s+трек|слабое\s+основание|нужна\s+проверка",
    re.I,
)
_CIS_ISRC_CC = frozenset({"RU", "UA", "BY", "KZ", "AM", "GE", "AZ", "UZ", "KG", "MD", "LV", "LT", "EE"})
_GENERIC_DIST_CC = frozenset({"QM", "QZ", "TC", "GX", "ZZ"})
_REMIX_TAG_WORDS = ("remix", "flip", "bootleg", "rework", "edit", "ремикс")
_GENERIC_TRACK_KEYS = frozenset({
    "stay", "home", "love", "time", "intro", "outro", "interlude", "alone", "night", "fire", "rain", "dream", "dreams",
})


async def artist_pair_signals(
    s: AsyncSession,
    who: dict[int, Artist],
    split_pairs: Iterable[tuple[int, int]] = (),
    *,
    check_pairs: Iterable[tuple[int, int]] = (),
) -> tuple[
    set[tuple[int, int]],
    set[tuple[int, int]],
    set[tuple[int, int]],
    set[tuple[int, int]],
    set[tuple[int, int]],
]:
    """Compute `(rule_corroborated, ai_corroborated, cross_country_veto, proven_namesakes, co_credited)`
    over normalized `(min_id, max_id)` pairs."""
    if len(who) < 2:
        return set(), set(), set(), set(), set()
    who_ids = list(who)
    by_track: dict[str, list[tuple[int, int, int | None]]] = defaultdict(list)
    by_isrc: dict[str, list[tuple[int, int]]] = defaultdict(list)
    track_credits: dict[int, set[int]] = defaultdict(set)
    artist_tracks: dict[int, list[str]] = defaultdict(list)
    artist_ccs: dict[int, set[str]] = defaultdict(set)
    artist_has_cyr_track: set[int] = set()

    for start in range(0, len(who_ids), 1000):
        for tid, artist_id, title, duration_s, isrc in (await s.execute(
            select(Track.id, TrackArtist.artist_id, Track.title, Track.duration_s, Track.isrc)
            .join(Track, Track.id == TrackArtist.track_id)
            .where(TrackArtist.artist_id.in_(who_ids[start : start + 1000]))
        )).all():
            tid_i, aid_i = int(tid), int(artist_id)
            track_credits[tid_i].add(aid_i)
            artist_tracks[aid_i].append(title)
            if has_cyrillic(title):
                artist_has_cyr_track.add(aid_i)
            tkey = identity_names.title(title)
            if len(tkey) >= 5 and tkey not in _GENERIC_TRACK_KEYS:
                by_track[tkey].append((tid_i, aid_i, duration_s))
            if code := clean_isrc(isrc):
                by_isrc[code].append((tid_i, aid_i))
                artist_ccs[aid_i].add(code[:2])
        await asyncio.sleep(0)

    co_credited: set[tuple[int, int]] = set()
    for aids in track_credits.values():
        if len(aids) >= 2:
            alist = sorted(aids)
            for x, a in enumerate(alist):
                for b in alist[x + 1 :]:
                    co_credited.add((a, b))

    folded_map = {aid: artists_.fold(art.name) for aid, art in who.items()}
    corroborated: set[tuple[int, int]] = set()
    ai_corroborated: set[tuple[int, int]] = set()
    for entries_isrc in by_isrc.values():
        distinct_artists = {aid for _, aid in entries_isrc}
        if 2 <= len(distinct_artists) <= 4:
            for x, (ta, a) in enumerate(entries_isrc):
                for tb, b in entries_isrc[x + 1 :]:
                    if ta != tb and a != b:
                        pair = (min(a, b), max(a, b))
                        if pair not in co_credited:
                            ai_corroborated.add(pair)
                            if folded_map.get(a) and folded_map.get(a) == folded_map.get(b):
                                corroborated.add(pair)

    for entries in by_track.values():
        if 2 <= len(entries) <= 6:
            for x, (ta, a, da) in enumerate(entries):
                for tb, b, db in entries[x + 1 :]:
                    pair = (min(a, b), max(a, b))
                    if ta == tb or a == b or pair in co_credited:
                        continue
                    if da is not None and db is not None and abs(da - db) <= ROUNDING_S:
                        ai_corroborated.add(pair)

    by_fold: dict[str, list[int]] = defaultdict(list)
    for aid, f in folded_map.items():
        if len(f) >= 3:
            by_fold[f].append(aid)
    for f, aids in by_fold.items():
        if len(aids) < 2:
            continue
        for a in aids:
            tr_titles = artist_tracks.get(a, [])
            if 1 <= len(tr_titles) <= 3 and all(
                f in artists_.fold(t) and any(rw in t.casefold() for rw in _REMIX_TAG_WORDS)
                for t in tr_titles
            ):
                for b in aids:
                    if a != b and (min(a, b), max(a, b)) not in co_credited:
                        corroborated.add((min(a, b), max(a, b)))
    ai_corroborated |= corroborated

    def is_cross_country_false_friend(a: int, b: int) -> bool:
        if (min(a, b), max(a, b)) in corroborated:
            return False
        ca, cb = has_cyrillic(who[a].name), has_cyrillic(who[b].name)
        if ca == cb:
            return False
        cyr_id, lat_id = (a, b) if ca else (b, a)
        lat_ccs = artist_ccs.get(lat_id, set())
        lat_western = {cc for cc in lat_ccs if cc not in _CIS_ISRC_CC and cc not in _GENERIC_DIST_CC}
        if not lat_western or (lat_ccs & _CIS_ISRC_CC) or lat_id in artist_has_cyr_track:
            return False
        cyr_ccs = artist_ccs.get(cyr_id, set())
        return bool((cyr_ccs & _CIS_ISRC_CC) or cyr_id in artist_has_cyr_track or not (cyr_ccs & lat_western))

    cross_country_veto: set[tuple[int, int]] = set()
    for a, b in (*split_pairs, *check_pairs):
        if a in who and b in who and is_cross_country_false_friend(a, b):
            cross_country_veto.add((min(a, b), max(a, b)))
    for aid_a in who_ids:
        if not has_cyrillic(who[aid_a].name):
            continue
        fa = folded_map[aid_a]
        if len(fa) < 3:
            continue
        for aid_b in by_fold.get(fa, ()):
            if aid_b != aid_a and is_cross_country_false_friend(aid_a, aid_b):
                cross_country_veto.add((min(aid_a, aid_b), max(aid_a, aid_b)))

    proven_namesakes: set[tuple[int, int]] = set()
    split_norm = {
        (min(a, b), max(a, b))
        for a, b in split_pairs
        if a in who and b in who and (min(a, b), max(a, b)) not in corroborated
    }
    if split_norm:
        check_aids = list({i for pair in split_norm for i in pair})
        solo_by_artist_src: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        for start in range(0, len(check_aids), 500):
            for aid, pref, tkey, ajson in (await s.execute(
                select(
                    ArtistRef.artist_id,
                    ArtistRef.ref,
                    CatalogReleaseRef.title_key,
                    CatalogReleaseRef.album_json,
                )
                .join(ArtistCatalogRelease, ArtistCatalogRelease.profile_ref == ArtistRef.ref)
                .join(CatalogReleaseRef, CatalogReleaseRef.ref == ArtistCatalogRelease.release_ref)
                .where(ArtistRef.artist_id.in_(check_aids[start : start + 500]))
            )).all():
                if not isinstance(ajson, dict):
                    continue
                rel_artists = ajson.get("artists")
                if isinstance(rel_artists, list) and len(rel_artists) > 1:
                    continue
                key_val = str(tkey or "").strip()
                if not key_val:
                    raw_title = ajson.get("title")
                    if isinstance(raw_title, str) and raw_title.strip():
                        nt_rel = normalize_title(raw_title)
                        key_val = nt_rel.latin or nt_rel.text
                if key_val:
                    solo_by_artist_src[int(aid)][str(pref).partition(":")[0]].add(key_val)
        for lo, hi in split_norm:
            shared_srcs = set(solo_by_artist_src.get(lo, ())) & set(solo_by_artist_src.get(hi, ()))
            if shared_srcs and all(
                bool(solo_by_artist_src[lo][src])
                and bool(solo_by_artist_src[hi][src])
                and solo_by_artist_src[lo][src].isdisjoint(solo_by_artist_src[hi][src])
                for src in shared_srcs
            ):
                proven_namesakes.add((lo, hi))

    return corroborated, ai_corroborated, cross_country_veto, proven_namesakes, co_credited


async def find_twins(
    s: AsyncSession,
    budget: ai.Budget | None,
    *,
    lyric_pairs: list[tuple[int, int, float]] | None = None,
) -> int:
    """One person under two names, with their albums and tracks (`app/tidy/twins.py`): one case each. A case the
    rule is sure of is the rule's; one it would ask about is the AI's to judge first, from the clues and a few tracks
    and albums of each — sure, it is the AI's sure answer (done by itself where «Доверие» lets it); else a person is
    asked, the AI's word beside. A case found before the AI could be asked is judged so too while it is open. The
    plain question of joining the two (section «Исполнители»), where it was open, is the case's now."""
    busy = await with_open_proposal(s, "twins")
    music = await music_counts(s)
    cases = []
    for case in await twins.find(s, await acoustic.main_file_pairs(), music, lyric_pairs=lyric_pairs):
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
        # Gate catalog-conflicting pairs BEFORE spending LLM tokens.
        pre_split = await apart_in_a_catalog(s, ((cases[k][0]["into"], cases[k][0]["other"]) for k in doubtful))
        ask_indices = [k for k in doubtful if (cases[k][0]["into"], cases[k][0]["other"]) not in pre_split]
        if ask_indices:
            sample = await _sample(s, {i for k in ask_indices for i in (cases[k][0]["into"], cases[k][0]["other"])})
            questions = [{"id": k, "a": who[c["other"]].name, "a_tracks": sample[c["other"]]["tracks"],
                          "a_albums": sample[c["other"]]["albums"], "b": who[c["into"]].name,
                          "b_tracks": sample[c["into"]]["tracks"], "b_albums": sample[c["into"]]["albums"],
                          "clues": [x["text"] for x in c["clues"]]}
                         for k in ask_indices for c in [cases[k][0]]]
            for item in await ai.ask(s, budget, "twin", questions):
                why_text = str(item.get("why") or "")
                if _CONTRADICTORY_WHY_RE.search(why_text):
                    continue
                judged[item["id"]] = item
            # asked and left out: the AI thinks they are two, or cannot tell (a call that failed is not asked: it stays)
            unanswered = {q["id"] for q in await ai.unasked(s, "twin", questions)}
            declined = {k for k in ask_indices if k not in judged and k not in unanswered}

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
    corroborated, ai_corroborated, cross_country_veto, proven_namesakes, co_credited = await artist_pair_signals(
        s, who, split,
    )
    told = {(p.subject_id, int(p.to_json.get("into", 0))): p for p in (await s.execute(select(TidyProposal).where(
        TidyProposal.kind == "artist", TidyProposal.by == "rule", TidyProposal.state == "open",
        TidyProposal.why == ONE_NAME_ASKED))).scalars()}
    for into, other in same:
        norm_pair = (min(into, other), max(into, other))
        if norm_pair in cross_country_veto or norm_pair in co_credited:
            continue
        if artists_.key(who[other].name) != artists_.key(who[into].name):
            if (into, other) in split and norm_pair not in corroborated:
                if norm_pair in proven_namesakes:
                    continue
                n += await offer(into, other, "rule", False, ONE_NAME_APART)
                continue
            n += await offer(into, other, "rule", True, f"«{who[other].name}» и «{who[into].name}» читаются одинаково")
            continue
        apart = (into, other) in split
        if apart and norm_pair in proven_namesakes:
            continue
        if apart and norm_pair in corroborated:
            sure, why = True, "Одно имя и общие записи или коды — дубль профиля в каталоге"
        else:
            sure, why = (False, ONE_NAME_APART) if apart else (True, ONE_NAME)
        if (p := told.get((other, into))) is not None:
            p.sure, p.why = sure, why
            busy.add(("artist", other))
            continue
        n += await offer(into, other, "rule", sure, why)
    if budget is None:
        return n
    # names that look alike: within the names that begin alike, those nearly the same (offloaded to thread)
    def _similar_name_pairs() -> tuple[dict[int, str], list[tuple[int, int]], set[tuple[int, int]]]:
        kmap = {i: artists_.fold(a.name) for i, a in who.items()}
        blks: dict[str, list[int]] = defaultdict(list)
        for i, k in kmap.items():
            if len(k) >= 3:
                blks[k[:2]].append(i)
        out_pairs: list[tuple[int, int]] = []
        seen_p: set[tuple[int, int]] = set()
        for ids in blks.values():
            for x, a in enumerate(ids):
                for b in ids[x + 1:]:
                    ka, kb = kmap[a], kmap[b]
                    pair = (min(a, b), max(a, b))
                    if ka == kb or pair in joined or pair in seen_p or pair in co_credited or off(a, b):
                        continue
                    ratio = difflib.SequenceMatcher(None, ka, kb).ratio()
                    cross = has_cyrillic(who[a].name) != has_cyrillic(who[b].name)
                    if (ka.replace(" ", "") == kb.replace(" ", "") or ratio >= 0.86
                            or (cross and min(len(ka), len(kb)) >= 7 and len(ka.split()) == len(kb.split()) and ratio >= 0.75)):
                        seen_p.add(pair)
                        out_pairs.append(into_of(a, b))
        return kmap, out_pairs, seen_p

    if len(who) > 200:
        keys, pairs, seen_pairs = await asyncio.to_thread(_similar_name_pairs)
    else:
        keys, pairs, seen_pairs = _similar_name_pairs()
    for lo, hi in ai_corroborated:
        pair = (lo, hi)
        if pair in joined or pair in seen_pairs or pair in co_credited or off(lo, hi):
            continue
        if has_cyrillic(who[lo].name) != has_cyrillic(who[hi].name):
            seen_pairs.add(pair)
            pairs.append(into_of(lo, hi))
    if pairs:
        _, _, more_veto, _, _ = await artist_pair_signals(
            s, {i: who[i] for p in pairs for i in p}, check_pairs=pairs,
        )
        cross_country_veto |= more_veto
        pairs = [p for p in pairs if (min(p[0], p[1]), max(p[0], p[1])) not in cross_country_veto]
    if not pairs:
        return n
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
    split = await apart_in_a_catalog(s, (pairs[item["id"]] for item in answers if item.get("sure")))
    for item in answers:
        if not item.get("sure"):  # «мало данных», «разные группы»: no question for a person
            continue
        why = str(item.get("why") or "Похоже, один исполнитель")
        if _CONTRADICTORY_WHY_RE.search(why):
            continue
        into, other = pairs[item["id"]]
        norm_pair = (min(into, other), max(into, other))
        if norm_pair in cross_country_veto or norm_pair in co_credited:
            continue
        if (into, other) in split:
            if norm_pair in proven_namesakes:
                continue
            n += await offer(into, other, "ai", False, f"{why}. Но в каталоге это два разных профиля")
            continue
        ka, kb = keys.get(into, ""), keys.get(other, "")
        has_proof = norm_pair in ai_corroborated or (bool(ka) and ka.replace(" ", "") == kb.replace(" ", ""))
        n += await offer(into, other, "ai", has_proof, why)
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


async def find_for_track(s: AsyncSession, track_id: int) -> int:
    """O(1) real-time deterministic artist & empty-profile check scoped to `track_id`'s credited artists."""
    aids = list(await s.scalars(select(TrackArtist.artist_id).where(TrackArtist.track_id == track_id)))
    if not aids:
        return 0
    artists_rows = list(await s.scalars(
        select(Artist).where(Artist.id.in_(aids), Artist.merged_into_id.is_(None))
    ))
    if not artists_rows:
        return 0
    aid_set = {a.id for a in artists_rows}
    busy = await with_open_proposal(s, "artists") | await with_open_proposal(s, "twins")
    n = 0

    # 1. Empty catalog profiles on these artists.
    empty_rows = (await s.execute(
        select(ArtistRef.ref, Artist.id, Artist.name)
        .join(Artist, Artist.id == ArtistRef.artist_id)
        .join(ArtistProfileCheck, ArtistProfileCheck.ref == ArtistRef.ref)
        .where(ArtistRef.artist_id.in_(aid_set), ArtistProfileCheck.releases == 0, Artist.merged_into_id.is_(None))
    )).all()
    if empty_rows:
        counts = dict((await s.execute(
            select(TrackArtist.artist_id, func.count(TrackArtist.track_id))
            .where(TrackArtist.artist_id.in_(aid_set)).group_by(TrackArtist.artist_id)
        )).all())
        for ref, artist_id, name in empty_rows:
            if ("artist", artist_id) in busy:
                continue
            where = _CATALOG.get(ref.partition(":")[0], "каталоге")
            n += await kinds.offer(
                s, kind="profile", subject_type="artist", subject_id=artist_id, was={"tied": ref}, to={"untie": ref},
                show={"what": "Исполнитель", "name": name, "artist_id": artist_id,
                      "line": tracks_word(counts.get(artist_id, 0)), "ref": ref},
                by="rule", sure=True, why=f"Пустая страница в {where}: ни одного своего релиза — отвязать",
            )
            busy.add(("artist", artist_id))

    # 2. Exact folded-name peers via `ix_artists_folded` / `ix_artist_names_folded` (O(1) index lookup).
    folded_vals = {a.folded for a in artists_rows if a.folded}
    if not folded_vals:
        return n
    peer_ids = set(await s.scalars(
        select(Artist.id).where(Artist.merged_into_id.is_(None), Artist.folded.in_(folded_vals))
    ))
    peer_ids.update(await s.scalars(
        select(ArtistName.artist_id)
        .join(Artist, Artist.id == ArtistName.artist_id)
        .where(Artist.merged_into_id.is_(None), ArtistName.folded.in_(folded_vals))
    ))
    if len(peer_ids) < 2:
        return n
    peer_music = dict((await s.execute(
        select(TrackArtist.artist_id, func.count(TrackArtist.track_id))
        .where(TrackArtist.artist_id.in_(peer_ids)).group_by(TrackArtist.artist_id)
    )).all())
    for aid in await s.scalars(select(AlbumArtist.artist_id).where(AlbumArtist.artist_id.in_(peer_ids)).distinct()):
        peer_music.setdefault(aid, 0)
    who = {
        a.id: a for a in await s.scalars(
            select(Artist).where(Artist.id.in_(list(peer_music)), Artist.merged_into_id.is_(None))
        )
    }
    if len(who) < 2:
        return n
    apart_set = {
        (int(lo), int(hi)) for lo, hi in (await s.execute(
            select(ArtistApart.low_id, ArtistApart.high_id)
            .where(ArtistApart.low_id.in_(who) & ArtistApart.high_id.in_(who))
        )).all()
    }
    apart_set |= {
        (int(lo), int(hi)) for lo, hi in (await s.execute(
            select(ArtistLink.low_id, ArtistLink.high_id)
            .where(ArtistLink.low_id.in_(who) & ArtistLink.high_id.in_(who))
        )).all()
    }
    by_fold: dict[str, set[int]] = defaultdict(set)
    for a in who.values():
        if f := artists_.fold(a.name):
            by_fold[f].add(a.id)
    for aid, name in (await s.execute(select(ArtistName.artist_id, ArtistName.name).where(ArtistName.artist_id.in_(who)))).all():
        if f := artists_.fold(name):
            by_fold[f].add(aid)

    cand_pairs: list[tuple[int, int]] = []
    for ids in by_fold.values():
        if len(ids) < 2 or not (ids & aid_set):
            continue
        ordered = sorted(ids, key=lambda i: (_frayed(who[i].name), -peer_music.get(i, 0), not has_cyrillic(who[i].name), i))
        into = ordered[0]
        for other in ordered[1:]:
            pair = (min(into, other), max(into, other))
            if pair not in apart_set and ("artist", other) not in busy and ("artist", into) not in busy:
                cand_pairs.append((into, other))
    if not cand_pairs:
        return n
    split = await apart_in_a_catalog(s, cand_pairs)
    for into, other in cand_pairs:
        if ("artist", other) in busy or ("artist", into) in busy:
            continue
        busy.add(("artist", other))
        o, i = who[other], who[into]
        if artists_.key(o.name) != artists_.key(i.name):
            sure, why = True, f"«{o.name}» и «{i.name}» читаются одинаково"
        elif (into, other) in split:
            sure, why = False, ONE_NAME_APART
        else:
            sure, why = True, ONE_NAME
        n += await kinds.offer(
            s, kind="artist", subject_type="artist", subject_id=other, was={"apart": True}, to={"into": into},
            show={"what": "Исполнитель", "line": tracks_word(peer_music.get(other, 0)), "artist_id": other,
                  "into_name": i.name, "into_line": tracks_word(peer_music.get(into, 0)), "name": o.name},
            by="rule", sure=sure, why=why,
        )
    return n
