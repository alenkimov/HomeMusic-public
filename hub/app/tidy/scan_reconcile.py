"""Deterministic reconciliation of stale/superseded pre-Phase-2 open proposals.

Runs at the start of `tidy_scan` to drop open proposals that strictly violate Phase 2's hard deterministic rules
(never touching genuine conflicts or user decisions):
1. Open `listen` proposals that now satisfy `recording_checks.duplicate_confirmed` -> dropped so `find_doubles`
   immediately promotes them to `double` (`sure=True`, reversible).
2. Open `artist` (`by="ai"`) proposals whose `why` explicitly contradicts a match (namesakes / different bands).
3. Open `cyrillic` (`by="ai"`) proposals whose `why` says Cyrillic is unneeded, or official-Latin YM artists.
4. Open `version` (`by="ai"`) cross-artist proposals violating Phase 2 hard gates (shared collab credit, generic
   title stop-list, non-derivative target, inverted anchor, or contradictory `why`), plus cross-artist rule
   proposals whose tracks share a `TrackArtist` credit.
"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library import recording_checks
from app.lyrics import similarity
from app.models.artists import Artist, TrackArtist
from app.models.library import SongTrack, Track, TrackFile
from app.models.lyrics import Lyrics
from app.models.tidy import TidyProposal
from app.tidy import rules, scan_artists, scan_cross_versions, scan_names
from app.tidy.scan_subjects import track_artists

_CONTRADICTORY_VER_WHY_RE = re.compile(
    r"разн(?:ые|ых)\s+песн|возможно\s+не\s+тот|не\s+уверен|может\s+быть\s+отдельн"
    r"|не\s+является\s+верси|отдельн(?:ый|ая|ое)\s+(?:трек|песн)|метка\s+неясн"
    r"|не\s+совпадает\s+с\s+base-исполнител|а\s+не\s+та\s+же\s+песн",
    re.I,
)
_MUQ_PCT_RE = re.compile(r"аудио-модель\s+(\d{2,3})%")


async def reconcile_open(s: AsyncSession) -> int:
    """Drop open proposals that strictly violate Phase 2 deterministic gates, and promote verified curated-lyric
    cross-artist covers to `sure=True` for reversible autopilot. Returns count dropped."""
    dropped = 0

    # 1. Open `listen` proposals now promoted to `double` by `recording_checks.duplicate_confirmed`.
    listen_rows = list(await s.scalars(
        select(TidyProposal).where(TidyProposal.kind == "listen", TidyProposal.state == "open")
    ))
    for prop in listen_rows:
        keep_raw = (prop.to_json or {}).get("keep")
        if isinstance(keep_raw, int) and await recording_checks.duplicate_confirmed(s, prop.subject_id, keep_raw):
            await s.delete(prop)
            dropped += 1

    # 2. Open `artist` (`by="ai"`) proposals with contradictory `why` or co-credited collaborators on a shared track.
    art_rows = list(await s.scalars(
        select(TidyProposal).where(
            TidyProposal.kind == "artist", TidyProposal.by == "ai", TidyProposal.state == "open",
        )
    ))
    co_credited_pairs: set[tuple[int, int]] = set()
    if art_rows:
        art_ids = list({i for p in art_rows for i in (p.subject_id, int((p.to_json or {}).get("into") or 0)) if i})
        by_tid: dict[int, set[int]] = {}
        for start in range(0, len(art_ids), 500):
            for tid, aid in (await s.execute(
                select(TrackArtist.track_id, TrackArtist.artist_id)
                .where(TrackArtist.artist_id.in_(art_ids[start : start + 500]))
            )).all():
                by_tid.setdefault(int(tid), set()).add(int(aid))
        for aids in by_tid.values():
            if len(aids) >= 2:
                alist = sorted(aids)
                for x, a in enumerate(alist):
                    for b in alist[x + 1 :]:
                        co_credited_pairs.add((a, b))
    for prop in art_rows:
        base_why = (prop.why or "").split(". Но в каталоге это два разных профиля")[0]
        into_id = int((prop.to_json or {}).get("into") or 0)
        pair = (min(prop.subject_id, into_id), max(prop.subject_id, into_id))
        if (base_why and scan_artists._CONTRADICTORY_WHY_RE.search(base_why)) or pair in co_credited_pairs:
            await s.delete(prop)
            dropped += 1

    # 3. Open `cyrillic` (`by="ai"`) proposals with contradictory `why` or official-Latin Yandex artist spelling.
    cyr_rows = list(await s.scalars(
        select(TidyProposal).where(
            TidyProposal.kind == "cyrillic", TidyProposal.by == "ai", TidyProposal.state == "open",
        )
    ))
    cyr_artist_ids = {p.subject_id for p in cyr_rows if p.subject_type == "artist"}
    cyr_artists = {
        a.id: a for a in await s.scalars(select(Artist).where(Artist.id.in_(cyr_artist_ids)))
    } if cyr_artist_ids else {}
    cyr_cat_names = await scan_names._catalog_names(s, cyr_artist_ids) if cyr_artist_ids else {}
    for prop in cyr_rows:
        if prop.why and scan_names._CONTRADICTORY_CYR_WHY_RE.search(prop.why):
            await s.delete(prop)
            dropped += 1
            continue
        if prop.subject_type == "artist" and (art := cyr_artists.get(prop.subject_id)) is not None:
            if scan_names._official_latin(cyr_cat_names.get(art.id, []), art.name):
                await s.delete(prop)
                dropped += 1

    # 4. Open `version` proposals violating Phase 2 cross-artist / collab / anchor / MuQ / text-AI gates,
    #    plus promotion of curated-lyrics verified cross-artist covers to `sure=True`.
    ver_rows = list(await s.scalars(
        select(TidyProposal).where(TidyProposal.kind == "version", TidyProposal.state == "open")
    ))
    if ver_rows:
        tids: set[int] = set()
        for prop in ver_rows:
            tids.add(prop.subject_id)
            of_id = (prop.to_json or {}).get("of")
            if isinstance(of_id, int):
                tids.add(of_id)
        tracks: dict[int, Track] = {}
        primary: dict[int, int] = {}
        songs: dict[int, int] = {}
        with_file: set[int] = set()
        curated_lyrics: dict[int, str] = {}
        id_list = list(tids)
        for start in range(0, len(id_list), 500):
            chunk = id_list[start : start + 500]
            for tr in await s.scalars(select(Track).where(Track.id.in_(chunk))):
                tracks[tr.id] = tr
            primary.update((await s.execute(
                select(TrackArtist.track_id, TrackArtist.artist_id)
                .where(TrackArtist.position == 0, TrackArtist.track_id.in_(chunk))
            )).all())
            songs.update((await s.execute(
                select(SongTrack.track_id, SongTrack.song_id).where(SongTrack.track_id.in_(chunk))
            )).all())
            with_file.update(await s.scalars(
                select(TrackFile.track_id).where(TrackFile.main.is_(True), TrackFile.track_id.in_(chunk))
            ))
            for tid, stext in (await s.execute(
                select(Lyrics.track_id, Lyrics.search_text).where(
                    Lyrics.track_id.in_(chunk),
                    Lyrics.kind != "none",
                    Lyrics.source != "whisper",
                    Lyrics.search_text.is_not(None),
                )
            )).all():
                if stext and stext.strip():
                    curated_lyrics[int(tid)] = stext
        credits = await track_artists(s, tids)
        promoted = 0
        for prop in ver_rows:
            of_id = (prop.to_json or {}).get("of")
            t = tracks.get(prop.subject_id)
            base = tracks.get(of_id) if isinstance(of_id, int) else None
            if t is None or base is None:
                continue
            if prop.by == "ai" and prop.why and _CONTRADICTORY_VER_WHY_RE.search(prop.why):
                await s.delete(prop)
                dropped += 1
                continue
            same_primary = primary.get(t.id) is not None and primary.get(t.id) == primary.get(base.id)
            if same_primary:
                continue
            # Cross-primary-artist pair: check Phase 2 hard rules.
            ca, cb = credits.get(t.id, set()), credits.get(base.id, set())
            if ca and cb and not ca.isdisjoint(cb):
                await s.delete(prop)
                dropped += 1
                continue
            key_t = t.song_key or rules.song_key(t.title)
            key_b = base.song_key or rules.song_key(base.title)
            anchor = scan_cross_versions.choose_anchor([base, t], songs, with_file)
            if anchor.id == t.id:
                # Inverted anchor (e.g. `The Beatles (Remastered 2009)` -> `Urbandawn`, `A Touch Of Class` -> `Karaoke`).
                await s.delete(prop)
                dropped += 1
                continue
            if prop.by == "ai":
                if (
                    not key_t
                    or key_t != key_b
                    or not scan_cross_versions.eligible_for_text_ai(base, t, key_t)
                ):
                    await s.delete(prop)
                    dropped += 1
                continue
            # Rule-based cross-artist proposals: enforce updated MuQ plain threshold and promote verified curated-lyric covers.
            if prop.why and (m_muq := _MUQ_PCT_RE.search(prop.why)):
                pct_muq = int(m_muq.group(1))
                if not scan_cross_versions.is_derivative(t.title) and pct_muq < round(scan_cross_versions.MUQ_COS_PLAIN_MIN * 100):
                    await s.delete(prop)
                    dropped += 1
                continue
            if (
                not prop.sure
                and key_t
                and key_t == key_b
                and base.id in curated_lyrics
                and t.id in curated_lyrics
            ):
                toks_a = similarity.word_tokens(curated_lyrics[base.id])
                toks_b = similarity.word_tokens(curated_lyrics[t.id])
                sh_a = similarity.shingles(curated_lyrics[base.id])
                sh_b = similarity.shingles(curated_lyrics[t.id])
                jac, cont = similarity.text_similarity(sh_a, sh_b)
                if scan_cross_versions.is_sure_lyric_cross_version(
                    base,
                    t,
                    key_t,
                    cont=cont,
                    jac=jac,
                    tok_count=min(len(toks_a), len(toks_b)),
                    shingle_count=min(len(sh_a), len(sh_b)),
                    both_curated_lyrics=True,
                ):
                    if not scan_cross_versions.has_proven_anchor(base, t):
                        own_lbl = scan_cross_versions.own_version_label(t)
                        prop.to_json = {**(prop.to_json or {}), "label": own_lbl, "neutral": True}
                        prop.show_json = {**(prop.show_json or {}), "label": own_lbl or "Версия"}
                        if "равноправные версии" not in (prop.why or ""):
                            prop.why = f"{prop.why} (равноправные версии)"[:295]
                    prop.sure = True
                    promoted += 1
        if promoted:
            await s.flush()

    if dropped:
        await s.flush()
    return dropped
