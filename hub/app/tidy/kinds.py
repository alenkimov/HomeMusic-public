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
from app.library.layout import lock_library
from app.library.versions import manually_separated
from app.models.accounts import User
from app.models.artists import Artist, ArtistApart, ArtistLink
from app.models.base import utcnow
from app.models.catalog import CatalogRelease
from app.models.imports import Import, ImportItem
from app.models.library import Album, Track, TrackApart, TrackFile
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
from app.tidy.kind_lyrics import RECORDING_KINDS, lyrics_apply, lyrics_now, lyrics_revert, recording_peer
from app.tidy.kind_names import name_apply, name_now, name_revert
from app.tidy.kind_versions import (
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


async def accept(s: AsyncSession, user: User, p: TidyProposal, skip: frozenset[str] = frozenset(), *,
                 duplicate: bool = False, automatic: bool = False) -> After:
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
            if not await edition_ties.still_confirmed(s, p):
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


def visible_open():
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
    return and_(p.state == "open", subject, counterpart, ~waiting_for_codes())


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
        query = query.where(TidyProposal.subject_type == "track",
                            TidyProposal.kind.in_(("title", "cyrillic", *RECORDING_KINDS, "lyrics", "uncensor")),
                            or_(TidyProposal.subject_id.in_(track_ids), recording_peer().in_(track_ids)))
    for p in await s.scalars(query.order_by(TidyProposal.id).with_for_update(skip_locked=True)):
        if not await holds(s, p):
            await s.delete(p)
            n += 1
    await s.flush()
    return n
