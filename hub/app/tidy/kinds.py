"""How each kind of proposal is done and taken back — with the functions a listener's own changes go through, so
the journal of edits, the files' tags and the search follow as for a change by hand.

Each kind says what its subject is now (`now`): a proposal holds while that is what it was made of (`was_json`),
and an accepted one can be taken back while the subject is what it made of it (`after`).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, case, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.catalog.registry import lock_editions
from app.imports import review as import_review
from app.library import artists
from app.library import files as library_files
from app.library.layout import lock_library
from app.library.versions import manually_separated
from app.models.accounts import User
from app.models.artists import Artist, ArtistApart, ArtistLink, ArtistRef
from app.models.base import utcnow
from app.models.catalog import CatalogRelease
from app.models.imports import Import, ImportItem
from app.models.library import Album, SongTrack, Track, TrackApart, TrackAudioAnalysis, TrackFile
from app.models.lyrics import Lyrics
from app.models.tidy import TidyProposal
from app.tidy import edition_ties, rules
from app.tidy.kind_artists import (
    artist_apply,
    artist_now,
    artist_revert,
    profile_apply,
    profile_now,
    profile_revert,
    twin_apply,
    twin_revert,
)
from app.tidy.kind_common import text_hash
from app.tidy.kind_files import (
    acquired_after_proposal,
    censored_audio_apply,
    censored_audio_now,
    censored_audio_revert,
    truncated_audio_apply,
    truncated_audio_now,
    truncated_audio_revert,
    wrong_file_apply,
    wrong_file_now,
    wrong_file_revert,
    wrong_lyrics_apply,
    wrong_lyrics_now,
    wrong_lyrics_revert,
)
from app.tidy.kind_imports import import_apply, import_now, import_revert
from app.tidy.kind_lyrics import (
    RECORDING_KINDS,
    lyrics_apply,
    lyrics_now,
    lyrics_revert,
    lyrics_states,
    lyrics_waiting,
    recording_peer,
    waiting_for_fingerprint,
)
from app.tidy.kind_names import name_apply, name_now, name_revert
from app.tidy.kind_versions import (
    compared_files,
    double_apply,
    double_now,
    double_revert,
    lock_current_comparison,
    songs_together,
    version_apply,
    version_duplicate,
    version_duplicate_revert,
    version_names,
    version_now,
    version_revert,
    vtail_apply,
    vtail_now,
    vtail_revert,
)
from app.tidy.outcome import After, Changed, NeedsReview


async def offer_imports(s: AsyncSession, user_id: int) -> int:
    """The matches of the listener's transfers to look over, as proposals of theirs (`import_match`): asked as their
    lists of «Наведение порядка» open, so a transfer's doubt is there at once. One question a track (a song in
    several playlists of a transfer is one); one asked and answered is not asked again."""
    rows = (await s.execute(import_review.pending().where(Import.user_id == user_id).order_by(ImportItem.id))).all()
    if not rows:
        return 0
    have = set((await s.execute(select(TidyProposal.subject_id).where(
        TidyProposal.kind == "import_match", TidyProposal.user_id == user_id, TidyProposal.state == "open",
        _current_import_match()))).scalars())
    n = 0
    for item, source, _ in rows:
        if item.track_id in have:
            continue
        have.add(item.track_id)
        raw = item.raw_json or {}
        n += await offer(s, kind="import_match", subject_type="track", subject_id=item.track_id,
                         was={"item": item.id, "probable": True}, to={"item": item.id},
                         show={"source": source, "title": raw.get("title") or "", "artist": raw.get("artist") or "",
                               "duration_s": raw.get("duration_s"), "cover": raw.get("cover_url"), "item_id": item.id},
                         by="rule", sure=False, why="Импорт нашёл похожий трек, но не уверен, что это та же песня",
                         user_id=user_id)
    return n


@dataclass(frozen=True)
class Kind:
    section: str
    now: Callable[[AsyncSession, TidyProposal], Awaitable[dict[str, Any] | None]]
    apply: Callable[[AsyncSession, User, TidyProposal, After, frozenset[str]], Awaitable[dict[str, Any]]]
    revert: Callable[[AsyncSession, User, TidyProposal, After], Awaitable[None]]


KINDS: dict[str, Kind] = {
    "album_edition": Kind("albums", edition_ties.now, edition_ties.apply, edition_ties.revert),
    "title": Kind("names", name_now, name_apply, name_revert),  # a note in the name, by rule
    "cyrillic": Kind("names", name_now, name_apply, name_revert),  # a Russian name in Latin letters, by the AI
    "version": Kind("versions", version_now, version_apply, version_revert),
    "vtail": Kind("versions", vtail_now, vtail_apply, vtail_revert),  # a name's tail with no word of a version
    "double": Kind("versions", double_now, double_apply, double_revert),
    # perhaps one recording (a remaster, another master): a person listens; «one» is joined as a double is
    "listen": Kind("versions", double_now, double_apply, double_revert),
    "artist": Kind("artists", artist_now, artist_apply, artist_revert),
    "twin": Kind("twins", artist_now, twin_apply, twin_revert),  # one person under two names, with their music
    "profile": Kind("artists", profile_now, profile_apply, profile_revert),  # a catalog's empty page untied
    "lyrics": Kind("lyrics", lyrics_now, lyrics_apply, lyrics_revert),  # lines that are not the song
    "uncensor": Kind("lyrics", lyrics_now, lyrics_apply, lyrics_revert),  # words hidden by censorship
    "import_match": Kind("imports", import_now, import_apply, import_revert),  # a transfer's probable match
    "wrong_file": Kind("files", wrong_file_now, wrong_file_apply, wrong_file_revert),  # audio mismatches catalog preview
    "censored_audio": Kind("files", censored_audio_now, censored_audio_apply, censored_audio_revert),  # vocal censor cuts
    "truncated_audio": Kind("files", truncated_audio_now, truncated_audio_apply, truncated_audio_revert),  # cut/partial audio
    "wrong_lyrics": Kind("lyrics", wrong_lyrics_now, wrong_lyrics_apply, wrong_lyrics_revert),  # lyrics disagree with vocals
}


async def holds(s: AsyncSession, p: TidyProposal) -> bool:
    """The subject is still what the proposal was made of."""
    return await KINDS[p.kind].now(s, p) == p.was_json


async def holds_batch(s: AsyncSession, proposals: list[TidyProposal]) -> dict[int, bool]:
    """Batch evaluation of `holds()` for a list of open proposals, replacing N+1 queries with bulk loads."""
    if not proposals:
        return {}
    if len(proposals) <= 3:
        return {p.id: await holds(s, p) for p in proposals}

    out: dict[int, bool] = {}

    # 1. File-based proposals (`wrong_file`, `censored_audio`, `truncated_audio`) -> 1 query on main TrackFile.
    file_props = [p for p in proposals if p.kind in ("wrong_file", "censored_audio", "truncated_audio")]
    if file_props:
        tids = list({p.subject_id for p in file_props})
        main_uids: dict[int, str] = {}
        for start in range(0, len(tids), 500):
            main_uids.update((await s.execute(
                select(TrackFile.track_id, TrackFile.uid)
                .where(TrackFile.main.is_(True), TrackFile.track_id.in_(tids[start : start + 500]))
            )).all())
        for p in file_props:
            want_uid = str((p.was_json or {}).get("file_uid") or "")
            out[p.id] = bool(want_uid) and main_uids.get(p.subject_id) == want_uid and p.was_json == {"file_uid": want_uid}

    # 2. `wrong_lyrics` -> bulk query on `Lyrics` + main `TrackFile` (+ `TrackAudioAnalysis` for legacy rows).
    wl_props = [p for p in proposals if p.kind == "wrong_lyrics"]
    if wl_props:
        tids = list({p.subject_id for p in wl_props})
        lyr_map: dict[int, Lyrics] = {}
        wl_mains: dict[int, TrackFile] = {}
        for start in range(0, len(tids), 500):
            chunk = tids[start : start + 500]
            for row in await s.scalars(select(Lyrics).where(Lyrics.track_id.in_(chunk))):
                lyr_map[row.track_id] = row
            for mf in await s.scalars(select(TrackFile).where(TrackFile.main.is_(True), TrackFile.track_id.in_(chunk))):
                wl_mains[mf.track_id] = mf
        all_wl_uids = [wl_mains[p.subject_id].uid for p in wl_props if p.subject_id in wl_mains]
        ana_ratios: dict[str, float | None] = {}
        for start in range(0, len(all_wl_uids), 500):
            ana_ratios.update((await s.execute(
                select(TrackAudioAnalysis.file_uid, TrackAudioAnalysis.lyrics_match_ratio)
                .where(TrackAudioAnalysis.file_uid.in_(all_wl_uids[start : start + 500]))
            )).all())
        for p in wl_props:
            row = lyr_map.get(p.subject_id)
            mf = wl_mains.get(p.subject_id)
            if row is None or row.kind == "none" or mf is None:
                now_val = None
            elif (ratio := ana_ratios.get(mf.uid)) is not None and ratio >= 0.40:
                now_val = None
            elif "file_uid" in (p.was_json or {}):
                now_val = {"hash": text_hash(row), "variant_id": row.variant_id, "file_uid": mf.uid}
            elif acquired_after_proposal(mf.acquired_at, p.created_at):
                now_val = None
            else:
                now_val = {"hash": text_hash(row), "variant_id": row.variant_id}
            out[p.id] = now_val == p.was_json

    # 3. Name proposals (`title`, `cyrillic`) -> bulk load by subject_type.
    name_props = [p for p in proposals if p.kind in ("title", "cyrillic")]
    if name_props:
        tr_ids = list({p.subject_id for p in name_props if p.subject_type == "track"})
        al_ids = list({p.subject_id for p in name_props if p.subject_type == "album"})
        ar_ids = list({p.subject_id for p in name_props if p.subject_type == "artist"})
        tr_names: dict[int, str] = {}
        al_names: dict[int, str] = {}
        ar_names: dict[int, str] = {}
        for start in range(0, len(tr_ids), 500):
            tr_names.update((await s.execute(select(Track.id, Track.title).where(Track.id.in_(tr_ids[start : start + 500])))).all())
        for start in range(0, len(al_ids), 500):
            al_names.update((await s.execute(select(Album.id, Album.title).where(Album.id.in_(al_ids[start : start + 500])))).all())
        for start in range(0, len(ar_ids), 500):
            ar_names.update((await s.execute(
                select(Artist.id, Artist.name).where(Artist.merged_into_id.is_(None), Artist.id.in_(ar_ids[start : start + 500]))
            )).all())
        for p in name_props:
            lookup = tr_names if p.subject_type == "track" else al_names if p.subject_type == "album" else ar_names
            val = lookup.get(p.subject_id)
            out[p.id] = ({"name": val} if val is not None else None) == p.was_json

    # 4. Artist & twin proposals (`artist`, `twin`) -> bulk load Artist + ArtistApart + ArtistLink.
    art_props = [p for p in proposals if p.kind in ("artist", "twin")]
    if art_props:
        aids = list({i for p in art_props for i in (p.subject_id, int(p.to_json["into"]))})
        active_artists: set[int] = set()
        for start in range(0, len(aids), 500):
            active_artists.update(await s.scalars(
                select(Artist.id).where(Artist.merged_into_id.is_(None), Artist.id.in_(aids[start : start + 500]))
            ))
        apart_pairs: set[tuple[int, int]] = set()
        link_pairs: set[tuple[int, int]] = set()
        for start in range(0, len(aids), 500):
            chunk = aids[start : start + 500]
            apart_pairs.update((int(lo), int(hi)) for lo, hi in (await s.execute(
                select(ArtistApart.low_id, ArtistApart.high_id).where(ArtistApart.low_id.in_(chunk) | ArtistApart.high_id.in_(chunk))
            )).all())
            link_pairs.update((int(lo), int(hi)) for lo, hi in (await s.execute(
                select(ArtistLink.low_id, ArtistLink.high_id).where(ArtistLink.low_id.in_(chunk) | ArtistLink.high_id.in_(chunk))
            )).all())
        for p in art_props:
            a_id, b_id = p.subject_id, int(p.to_json["into"])
            pair = (a_id, b_id) if a_id < b_id else (b_id, a_id)
            if a_id not in active_artists or b_id not in active_artists or pair in apart_pairs or pair in link_pairs:
                now_val = None
            else:
                now_val = {"apart": True}
            out[p.id] = now_val == p.was_json

    # 5. Version proposals (`version`) -> bulk load Track + SongTrack + manually_separated.
    ver_props = [p for p in proposals if p.kind == "version"]
    if ver_props:
        tids_set = {i for p in ver_props for i in (p.subject_id, int(p.to_json["of"]))}
        tids = list(tids_set)
        tr_map: dict[int, Track] = {}
        st_map: dict[int, int] = {}
        for start in range(0, len(tids), 500):
            chunk = tids[start : start + 500]
            for t in await s.scalars(select(Track).where(Track.id.in_(chunk))):
                tr_map[t.id] = t
            st_map.update((await s.execute(select(SongTrack.track_id, SongTrack.song_id).where(SongTrack.track_id.in_(chunk)))).all())
        separated = await manually_separated(s, tids_set)
        for p in ver_props:
            tr = tr_map.get(p.subject_id)
            base = tr_map.get(int(p.to_json["of"]))
            if tr is None or base is None:
                out[p.id] = p.was_json is None
                continue
            show = p.show_json or {}
            names_ok = all(show[k] == actual for k, actual in version_names(tr, base).items() if k in show)
            if not names_ok or frozenset((tr.id, base.id)) in separated:
                out[p.id] = p.was_json is None
                continue
            together = base.id in st_map and st_map.get(base.id) == st_map.get(tr.id)
            out[p.id] = {"together": together} == p.was_json

    # 6. `import_match` -> 1 bulk query over `import_review.pending()`.
    imp_props = [p for p in proposals if p.kind == "import_match"]
    if imp_props:
        item_ids = list({int((p.was_json or {}).get("item") or 0) for p in imp_props})
        pend_map: dict[int, int | None] = {}
        for start in range(0, len(item_ids), 500):
            for it, _src, _uid in (await s.execute(
                import_review.pending().where(ImportItem.id.in_(item_ids[start : start + 500]))
            )).all():
                pend_map[it.id] = it.track_id
        for p in imp_props:
            item_id = int((p.was_json or {}).get("item") or 0)
            ok = item_id in pend_map and pend_map[item_id] == p.subject_id
            out[p.id] = ({"item": item_id, "probable": True} if ok else None) == p.was_json

    # 7. `listen` and non-sure `double` -> bulk main files, TrackApart, SongTrack.
    dbl_props = [p for p in proposals if p.kind == "listen" or (p.kind == "double" and not (p.state == "open" and p.sure))]
    if dbl_props:
        d_tids = list({i for p in dbl_props for i in (p.subject_id, int(p.to_json["keep"]))})
        d_files = await library_files.mains(s, d_tids)
        d_apart: set[tuple[int, int]] = set()
        d_songs: dict[int, int] = {}
        for start in range(0, len(d_tids), 500):
            chunk = d_tids[start : start + 500]
            d_apart.update((int(lo), int(hi)) for lo, hi in (await s.execute(
                select(TrackApart.low_id, TrackApart.high_id).where(TrackApart.low_id.in_(chunk) | TrackApart.high_id.in_(chunk))
            )).all())
            d_songs.update((await s.execute(select(SongTrack.track_id, SongTrack.song_id).where(SongTrack.track_id.in_(chunk)))).all())
        for p in dbl_props:
            a_id, b_id = p.subject_id, int(p.to_json["keep"])
            pair = (a_id, b_id) if a_id < b_id else (b_id, a_id)
            files_now = compared_files(d_files, a_id, b_id)
            together = a_id in d_songs and d_songs.get(a_id) == d_songs.get(b_id)
            now_val = None if (files_now is None or pair in d_apart or together) else files_now
            out[p.id] = now_val == p.was_json

    # 8. `lyrics` and `uncensor` -> bulk Track, Lyrics, waiting, fingerprint, and `lyrics_states`.
    lyr_props = [p for p in proposals if p.kind in ("lyrics", "uncensor")]
    if lyr_props:
        l_tids = {p.subject_id for p in lyr_props}
        l_waiting = await lyrics_waiting(s, l_tids)
        l_fp_wait = set(await s.scalars(select(TrackFile.track_id).where(TrackFile.track_id.in_(l_tids), waiting_for_fingerprint())))
        active_tids = l_tids - l_waiting - l_fp_wait
        l_tracks = {t.id: t for t in await s.scalars(select(Track).where(Track.id.in_(active_tids)))} if active_tids else {}
        l_rows = {
            r.track_id: r for r in await s.scalars(select(Lyrics).where(Lyrics.track_id.in_(active_tids), Lyrics.kind != "none"))
        } if active_tids else {}
        valid_tids = set(l_tracks) & set(l_rows)
        l_files = await library_files.mains(s, valid_tids) if valid_tids else {}
        l_states = await lyrics_states(
            s, {i: l_tracks[i] for i in valid_tids}, {i: l_rows[i] for i in valid_tids}, l_files,
        ) if valid_tids else {}
        for p in lyr_props:
            out[p.id] = l_states.get(p.subject_id) == p.was_json

    # 9. `profile` and `vtail`.
    prof_props = [p for p in proposals if p.kind == "profile"]
    if prof_props:
        refs = [str(p.was_json["tied"]) for p in prof_props if "tied" in (p.was_json or {})]
        ref_owners = dict((await s.execute(select(ArtistRef.ref, ArtistRef.artist_id).where(ArtistRef.ref.in_(refs)))).all()) if refs else {}
        for p in prof_props:
            ref = (p.was_json or {}).get("tied")
            now_val = {"tied": ref} if (ref is not None and ref_owners.get(ref) == p.subject_id) else None
            out[p.id] = now_val == p.was_json

    vtail_props = [p for p in proposals if p.kind == "vtail"]
    if vtail_props:
        vt_ids = list({p.subject_id for p in vtail_props})
        vt_map = dict((await s.execute(select(Track.id, Track.version).where(Track.id.in_(vt_ids)))).all())
        for p in vtail_props:
            now_val = {"version": vt_map[p.subject_id]} if p.subject_id in vt_map else None
            out[p.id] = now_val == p.was_json

    # 10. `album_edition` -> batched per artist (`edition_ties.now_batch`).
    ed_props = [p for p in proposals if p.kind == "album_edition"]
    if ed_props:
        out.update(await edition_ties.now_batch(s, ed_props))

    # 11. Any remaining proposals (e.g. sure open `double`).
    for p in proposals:
        if p.id not in out:
            out[p.id] = await holds(s, p)
    return out


async def accept(s: AsyncSession, user: User, p: TidyProposal, skip: frozenset[str] = frozenset(), *,
                 duplicate: bool = False, automatic: bool = False, pre_confirmed: bool = False) -> After:
    """Do what the proposal says — of a case of several steps, all but the `skip`ped ones (`twins.apply`).
    `Changed`: the subject is not what it was made of (the proposal is gone then)."""
    if duplicate and p.kind != "version":
        raise ValueError("Так можно ответить только на предложение о версиях")
    if p.state != "open":
        raise Changed("Это предложение уже решено")
    if p.subject_type == "track" and p.kind in (*RECORDING_KINDS, "title", "cyrillic", "lyrics", "uncensor"):
        await lock_current_comparison(s, p)
    if p.kind == "album_edition":
        await lock_library(s)
        await lock_editions(s)
        if not await s.get(TidyProposal, p.id, with_for_update=True, populate_existing=True) or p.state != "open":
            raise Changed("Это предложение уже решено")
    after = After(rewrite=set())
    actor_kind = ("ai" if p.by == "ai" else "rule") if automatic else "user"
    actor_label = (
        ("ИИ · Наведение порядка" if p.by == "ai" else "Правило · Наведение порядка")
        if automatic
        else None
    )
    with audit.as_actor(
        actor_kind,
        user_id=None if automatic else user.id,
        label=actor_label,
        reason=p.why,
        via=None if automatic else f"tidy:{p.by}",
        ref_type="tidy_proposal",
        ref_id=p.id,
        batch_id=audit.new_batch_id(),
    ):
        if p.kind == "album_edition" and automatic:
            if not pre_confirmed and not await edition_ties.still_confirmed(s, p):
                raise NeedsReview("Нужна повторная проверка связи релиза с альбомом")
            undo = await edition_ties.apply(s, user, p, after, skip, automatic=True)
        elif not await holds(s, p):
            await s.delete(p)
            await s.flush()
            raise Changed("С тех пор это уже изменили — предложение снято")
        else:
            undo = await version_duplicate(s, user, p, after) if duplicate else await KINDS[p.kind].apply(s, user, p, after, skip)
    if p.kind in ("lyrics", "uncensor"):
        undo["after"] = text_hash(await s.get(Lyrics, p.subject_id))
    p.undo_json, p.state, p.decided_at, p.decided_by = undo, "accepted", utcnow(), user.id
    await s.flush()
    return after


async def reject(s: AsyncSession, user: User, p: TidyProposal) -> None:
    """«Отклонить». Of two artists it is «Это другой»: they are not offered to be joined again — here, nor in the
    window of either of them (`artists.apart`). Of two tracks (a double, a pair to listen to) it is «Разные»: two
    recordings, not offered again whichever of them would stay (`TrackApart`). A version rejected as another song
    also stays separate in future version searches."""
    if p.kind == "album_edition" and not await s.get(TidyProposal, p.id, with_for_update=True, populate_existing=True):
        raise Changed("Предложение уже снято")
    if p.state != "open":
        raise Changed("Это предложение уже решено")
    if p.kind in ("artist", "twin"):
        other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
        if other is not None and into is not None:
            await artists.apart(s, into, other)
    elif p.kind == "import_match":
        target = await import_review.separate(s, user.id, int(p.was_json["item"]), p.subject_id)
        if target is None:
            raise Changed("Это совпадение уже проверили")
        p.show_json = {**p.show_json, "separated_track_id": target}
    elif p.kind in ("double", "listen", "version"):
        await lock_current_comparison(s, p)
        if not await holds(s, p):
            await s.delete(p)
            raise Changed("Данные уже изменились — сравнение закрыто")
        other = p.to_json["of" if p.kind == "version" else "keep"]
        low, high = sorted((p.subject_id, int(other)))
        added = await s.scalar(insert(TrackApart).values(low_id=low, high_id=high).on_conflict_do_nothing().returning(TrackApart.low_id))
        if p.kind == "version":
            p.undo_json = {"different_song": True, "apart_added": added is not None}
    p.state, p.decided_at, p.decided_by = "rejected", utcnow(), user.id
    await s.flush()


async def project(s: AsyncSession, user: User, p: TidyProposal) -> None:
    """«Это его проект» of two artists: not one artist — two projects of one person, each named on the other's page
    (`artists.link`). Taken back (`revert`), they are apart again."""

    if p.kind not in ("artist", "twin"):
        raise ValueError("Так можно ответить только про исполнителей")
    if p.state != "open":
        raise Changed("Это предложение уже решено")
    if not await holds(s, p):
        await s.delete(p)
        await s.flush()
        raise Changed("С тех пор это уже изменили — предложение снято")
    other, into = await s.get(Artist, p.subject_id), await s.get(Artist, p.to_json["into"])
    await artists.link(s, user.id, into, other)
    p.undo_json, p.state, p.decided_at, p.decided_by = {"project": True}, "accepted", utcnow(), user.id
    await s.flush()


async def _unreject(s: AsyncSession, p: TidyProposal) -> None:
    """A rejection of two artists or two tracks taken back: they may be offered to be joined again (`reject`)."""
    if p.kind == "import_match" and p.show_json.get("separated_track_id"):
        raise Changed("Записи уже разделены")
    if p.kind in ("artist", "twin"):
        low, high = sorted((p.subject_id, int(p.to_json["into"])))
        await s.execute(delete(ArtistApart).where(ArtistApart.low_id == low, ArtistApart.high_id == high))
    elif p.kind in ("double", "listen") or (p.kind == "version" and (p.undo_json or {}).get("apart_added")):
        low, high = sorted((p.subject_id, int(p.to_json["of" if p.kind == "version" else "keep"])))
        await s.execute(delete(TrackApart).where(TrackApart.low_id == low, TrackApart.high_id == high))


async def reopen(s: AsyncSession, p: TidyProposal) -> None:
    """A rejection taken back: the proposal is open again."""
    if p.state != "rejected":
        raise Changed("Это предложение не отклонено")
    if p.kind == "version" and not await holds(s, p):
        track = await s.get(Track, p.subject_id)
        base = await s.get(Track, p.to_json["of"])
        if track is None or base is None or await songs_together(s, base.id, track.id):
            raise Changed("Эти записи с тех пор изменились")
        pair = frozenset((track.id, base.id))
        if pair in await manually_separated(s, pair):
            raise Changed("Эти записи разъединили вручную")
        version = rules.version_of(track.title)
        label = version.label if version else None
        p.to_json = {**p.to_json, "label": label}
        p.show_json = {**p.show_json, **version_names(track, base), "label": label}
        p.sure = False
    if p.kind == "album_edition":
        p.show_json = {**p.show_json, "manual_review": True}
        p.sure = False
    await _unreject(s, p)
    p.state, p.decided_at, p.decided_by = "open", None, None
    await s.flush()


async def answered(s: AsyncSession, a: int, b: int) -> TidyProposal | None:
    """The open question of joining these two artists, whichever way it was asked (the window of an artist answers
    it: `app.api.artists`)."""
    return (await s.execute(select(TidyProposal).where(
        TidyProposal.kind == "artist", TidyProposal.state == "open",
        or_((TidyProposal.subject_id == a) & (TidyProposal.to_json["into"].as_integer() == b),
            (TidyProposal.subject_id == b) & (TidyProposal.to_json["into"].as_integer() == a)))
        .limit(1))).scalar_one_or_none()


async def revert(s: AsyncSession, user: User, p: TidyProposal) -> After:
    """Take back what an accepted proposal did. It is not offered again: it was answered."""
    if p.state != "accepted":
        raise Changed("Это предложение не принято")
    after = After(rewrite=set())
    with audit.as_actor(
        "user",
        user_id=user.id,
        reason=f"Откат: {p.why}" if p.why else "Откат правки",
        via="tidy:revert",
        ref_type="tidy_proposal",
        ref_id=p.id,
        batch_id=audit.new_batch_id(),
    ):
        if p.kind == "version" and (p.undo_json or {}).get("duplicate_keep"):
            await version_duplicate_revert(s, user, p, after)
        else:
            await KINDS[p.kind].revert(s, user, p, after)
    p.state, p.decided_at, p.decided_by = "reverted", utcnow(), user.id
    await s.flush()
    return after


async def review(s: AsyncSession, user: User, p: TidyProposal) -> After | None:
    """A decision taken back whatever it was — the proposal is a question again, in its section's list, a person's to
    answer (not sure any more: the look-through does not do it by itself): an accepted one is undone first, a
    rejected or a reverted one is just open. `Changed`: open already, or the subject is not what
    the proposal was made of any more (an accepted one is then undone all the same and stays «Откачено»)."""
    if p.state == "open":
        raise Changed("Это предложение уже на рассмотрении")
    if p.state == "rejected":
        await _unreject(s, p)
    after = await revert(s, user, p) if p.state == "accepted" else None
    if not await holds(s, p):
        if after is not None:
            return after  # undone, but what it was made of is gone: it stays «Откачено»
        raise Changed("С тех пор это уже изменили — вернуть на рассмотрение нельзя")
    # put back to be looked at by a person: theirs to answer — not done by itself again, however sure it was
    if p.kind == "album_edition":
        p.show_json = {**p.show_json, "manual_review": True}
    p.state, p.decided_at, p.decided_by, p.sure, p.auto, p.run_id = "open", None, None, False, False, None
    await s.flush()
    return after


async def offer(s: AsyncSession, *, kind: str, subject_type: str, subject_id: int, was: dict[str, Any],
                to: dict[str, Any], show: dict[str, Any], by: str, sure: bool, why: str, user_id: int | None = None) -> bool:
    """Write a proposal down, unless the same question was asked before (whatever the answer). Returns whether it
    is new. `user_id`: a listener's own question (shown to them alone); none — the library's, everybody's."""
    key = hashlib.sha1(json.dumps([kind, subject_type, subject_id, was, to], sort_keys=True, ensure_ascii=False)
                       .encode()).hexdigest()
    res = await s.execute(insert(TidyProposal).values(
        key=key, kind=kind, section=KINDS[kind].section, subject_type=subject_type, subject_id=subject_id,
        was_json=was, to_json=to, show_json=show, by=by, sure=sure, why=why[:300], state="open", created_at=utcnow(),
        user_id=user_id,
    ).on_conflict_do_nothing(index_elements=[TidyProposal.key]).returning(TidyProposal.id))
    return res.scalar_one_or_none() is not None


def _current_import_match():
    p = TidyProposal
    return import_review.pending().with_only_columns(ImportItem.id).where(
        ImportItem.id == p.was_json["item"].as_integer(), ImportItem.track_id == p.subject_id,
        Import.user_id == p.user_id,
    ).exists()


EXHAUSTED_CENSORED_CHECK_MIN = 6


def exhausted_censored_audio():
    """An open `censored_audio` proposal whose sources were already checked (>= 6 candidates or `no_clean_found=True`)
    without finding any clean copy: hidden from the active manual queue into «Чистой версии не нашлось» and
    re-checked automatically once every 30 days."""
    p = TidyProposal
    has_clean = p.show_json["clean_candidate"]["ref"].as_string().is_not(None)
    exhausted = or_(
        p.show_json["no_clean_found"].as_boolean().is_(True),
        func.coalesce(p.show_json["checked_count"].as_integer(), 0) >= EXHAUSTED_CENSORED_CHECK_MIN,
    )
    return and_(
        p.kind == "censored_audio",
        p.user_id.is_(None),
        ~has_clean,
        exhausted,
    )


def visible_open(*, include_exhausted: bool = False):
    """Check current references for display. Background passes and decisions revalidate the evidence."""
    p = TidyProposal
    into = p.to_json["into"].as_integer()

    def artist_exists(ident):
        return select(Artist.id).where(Artist.id == ident, Artist.merged_into_id.is_(None)).exists()

    def release_exists(ident):
        return select(CatalogRelease.id).where(CatalogRelease.id == ident, CatalogRelease.merged_into_id.is_(None),
                                              CatalogRelease.edition_of_id.is_(None)).exists()

    def main_matches(ident, field):
        return select(TrackFile.id).where(TrackFile.track_id == ident, TrackFile.main,
                                          TrackFile.uid == p.was_json[field].as_string()).exists()

    subject = case(
        (p.subject_type == "track", select(Track.id).where(Track.id == p.subject_id).exists()),
        (p.subject_type == "album", select(Album.id).where(Album.id == p.subject_id).exists()),
        (p.subject_type == "artist", artist_exists(p.subject_id)),
        (p.subject_type == "release", release_exists(p.subject_id)),
        else_=False,
    )
    low, high = func.least(p.subject_id, into), func.greatest(p.subject_id, into)
    artists_apart = ~select(ArtistApart.low_id).where(ArtistApart.low_id == low, ArtistApart.high_id == high).exists()
    artists_unlinked = ~select(ArtistLink.low_id).where(ArtistLink.low_id == low, ArtistLink.high_id == high).exists()
    counterpart = case(
        (p.kind.in_(("double", "listen")), and_(main_matches(p.subject_id, "file_uid"),
            main_matches(p.to_json["keep"].as_integer(), "keep_file_uid"))),
        (p.kind.in_(("wrong_file", "censored_audio", "truncated_audio")), main_matches(p.subject_id, "file_uid")),
        (p.kind == "wrong_lyrics", case(
            (p.was_json.has_key("file_uid"), main_matches(p.subject_id, "file_uid")),
            else_=select(TrackFile.id).where(
                TrackFile.track_id == p.subject_id,
                TrackFile.main,
                TrackFile.acquired_at <= p.created_at,
            ).exists(),
        )),
        (p.kind == "version", select(Track.id).where(Track.id == p.to_json["of"].as_integer()).exists()),
        (p.kind.in_(("lyrics", "uncensor")), and_(p.was_json.has_key("recording"), p.was_json.has_key("variant_id"),
            select(Lyrics.track_id).where(Lyrics.track_id == p.subject_id, Lyrics.kind != "none",
                                         Lyrics.variant_id.is_not_distinct_from(p.was_json["variant_id"].as_integer())).exists())),
        (p.kind == "artist", and_(artist_exists(into), artists_apart, artists_unlinked)),
        (p.kind == "twin", artist_exists(into)),
        (p.kind == "album_edition", release_exists(into)),
        (p.kind == "import_match", _current_import_match()),
        else_=True,
    )
    clauses = [p.state == "open", subject, counterpart, ~waiting_for_codes()]
    if not include_exhausted:
        clauses.append(~exhausted_censored_audio())
    return and_(*clauses)


def waiting_for_codes():
    """A single or an EP that would be put to its album by itself once Spotify says the codes of its recordings
    (`app.tidy.spotify_isrc`): it waits for the data, not for a person — in «Ждём данных», not among the questions.
    One a person asked to look at by hand is theirs."""
    p = TidyProposal
    return and_(p.kind == "album_edition", p.user_id.is_(None),
                p.show_json["spotify_isrc_refs"][0].as_string().is_not(None),
                p.show_json["manual_review"].as_boolean().is_not(True))


async def drop_stale(s: AsyncSession, *, section: str | None = None, track_ids: set[int] | None = None) -> int:
    """The open proposals whose subjects changed or are gone: not questions any more."""
    n = 0
    query = select(TidyProposal).where(TidyProposal.state == "open")
    if section is not None:
        query = query.where(TidyProposal.section == section)
    if track_ids is not None:
        query = query.where(
            TidyProposal.subject_type == "track",
            TidyProposal.kind.in_((
                "title", "cyrillic", *RECORDING_KINDS, "lyrics", "uncensor",
                "wrong_file", "censored_audio", "truncated_audio", "wrong_lyrics",
            )),
            or_(TidyProposal.subject_id.in_(track_ids), recording_peer().in_(track_ids)),
        )
    rows = list(await s.scalars(query.order_by(TidyProposal.id).with_for_update(skip_locked=True)))
    if not rows:
        return 0
    valid = await holds_batch(s, rows)
    for p in rows:
        if not valid.get(p.id, False):
            await s.delete(p)
            n += 1
    await s.flush()
    return n
