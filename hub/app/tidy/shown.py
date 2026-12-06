"""How a proposal of «Наведение порядка» is shown: its two sides in words, what the page needs beside them (a case's
albums and tracks, the pictures of two artists, what of a copy's is the listener's), and which questions are a
listener's."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import registry
from app.catalog.release_editions import edition_links, edition_sources
from app.library import acoustic, looks
from app.library.artwork import album_cover_url
from app.library.files import mains
from app.models.accounts import User
from app.models.artists import Artist
from app.models.library import Album, Track
from app.models.playlists import Playlist, PlaylistItem
from app.models.plays import PlayEvent
from app.models.tidy import TidyProposal
from app.playlists import LIKED
from app.tidy import (
    kind_common,
    kinds,
    twins,
)
from app.tidy.schemas import (
    TidyProposalOut,
)


def _words(p: TidyProposal, show: dict[str, Any]) -> tuple[str, str]:
    if p.kind == "album_edition":
        return show["source_edition"]["title"], show["target_edition"]["title"]
    if p.kind in ("title", "cyrillic"):
        return p.was_json["name"], p.to_json["name"]
    if p.kind == "vtail":
        return show.get("title_now") or "", f"Версия: {p.to_json.get('version')}"
    if p.kind == "version":
        return show.get("title_now") or "", f"Версия «{p.to_json.get('label')}» трека «{show.get('of_title')}»"
    if p.kind in ("double", "listen"):
        def copy(file: str | None, album: str | None) -> str:
            return " · ".join(x for x in (file, f"«{album}»" if album else "без альбома") if x)

        return copy(show.get("file"), show.get("album")), copy(show.get("keep_file"), show.get("keep_album"))
    if p.kind == "artist":
        return show.get("name") or "", show.get("into_name") or ""
    if p.kind == "profile":
        return show.get("name") or "", "Отвязать пустую страницу каталога"
    if p.kind == "uncensor":
        n = sum(len(w) for w in (p.to_json.get("replace") or {}).values())
        return "", f"Вернуть {n} {'слово' if n % 10 == 1 and n % 100 != 11 else 'слова' if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 'слов'} без цензуры"
    if p.kind == "import_match":
        said = " — ".join(x for x in (show.get("artist"), show.get("title")) if x)
        return said, show.get("title_now") or ""
    if p.kind == "lyrics":
        n = len(p.to_json.get("drop") or [])
        return "", f"Убрать {n} {'строку' if n % 10 == 1 and n % 100 != 11 else 'строки' if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 'строк'}"
    return "", ""


async def _pictures(s: AsyncSession, artist_id: int | None) -> str | None:
    """An artist's small photo for a card of joining two (`app/library/looks.py`); None: none, or it could not be had."""

    a = await s.get(Artist, artist_id) if artist_id else None
    if a is None:
        return None
    try:
        found = await looks.photo(s, a)
    except Exception:
        return None
    return found[1] if found else None


async def _moves(s: AsyncSession, user: User, track_ids: set[int]) -> dict[int, dict[str, Any]]:
    """What of a copy's is the listener's and goes to the track it is joined with: whether it is in their «Любимое»,
    in how many playlists (anybody's, «Любимое» not counted) it stands, how many times it was listened to."""
    out = {i: {"liked": False, "playlists": 0, "plays": 0} for i in track_ids}
    for track_id, kind, owner, n in (await s.execute(
            select(PlaylistItem.track_id, Playlist.kind, Playlist.user_id, func.count())
            .join(Playlist, Playlist.id == PlaylistItem.playlist_id).where(PlaylistItem.track_id.in_(track_ids))
            .group_by(PlaylistItem.track_id, Playlist.kind, Playlist.user_id))).all():
        if kind == LIKED:
            out[track_id]["liked"] |= owner == user.id
        else:
            out[track_id]["playlists"] += n
    for track_id, n in (await s.execute(select(PlayEvent.track_id, func.count()).where(PlayEvent.track_id.in_(track_ids))
                                        .group_by(PlayEvent.track_id))).all():
        out[track_id]["plays"] = n
    return out


async def _case(s: AsyncSession, user: User, p: TidyProposal) -> dict[str, Any]:
    """A case as it is now (`twins.plan`): its albums — the one that goes and the one it goes into, each with its
    tracks counted — and its tracks: the copy, the track that stays, what of the copy's goes to it (`_moves`)."""

    steps = await twins.plan(s, p.subject_id, p.to_json["into"], await acoustic.main_file_pairs())
    album_ids = {i for a in steps["albums"] for i in (a["source"], a["target"])}
    albums = {a.id: a for a in (await s.execute(select(Album).where(Album.id.in_(album_ids)))).scalars()} if album_ids else {}
    sizes = dict((await s.execute(select(Track.album_id, func.count(Track.id)).where(Track.album_id.in_(album_ids))
                                  .group_by(Track.album_id))).all()) if album_ids else {}
    track_ids = {i for x in steps["tracks"] for i in (x["gone"], x["keep"])}
    tracks = {t.id: t for t in (await s.execute(select(Track).where(Track.id.in_(track_ids)))).scalars()} if track_ids else {}
    files = await mains(s, list(track_ids)) if track_ids else {}
    moves = await _moves(s, user, {x["gone"] for x in steps["tracks"]})

    def album(i: int) -> dict[str, Any]:
        a = albums[i]
        return {"id": a.id, "title": a.title, "artist": a.album_artist, "tracks": sizes.get(a.id, 0), "cover": album_cover_url(a)}

    def track(i: int) -> dict[str, Any]:
        t, f = tracks[i], files.get(i)
        return {"id": t.id, "title": t.title, "artist": t.artist,
                "file": " ".join(x for x in ((f.codec or "").upper(), str(f.bitrate_kbps) if f.bitrate_kbps else "") if x) if f else ""}

    return {
        "albums": [{"source": album(a["source"]), "target": album(a["target"])} for a in steps["albums"]
                   if a["source"] in albums and a["target"] in albums],
        "tracks": [{"gone": track(x["gone"]), "keep": track(x["keep"]), "moves": moves[x["gone"]]} for x in steps["tracks"]
                   if x["gone"] in tracks and x["keep"] in tracks],
    }


async def shown(s: AsyncSession, user: User, rows: list[TidyProposal]) -> list[TidyProposalOut]:
    who = {}
    ids = {p.decided_by for p in rows if p.decided_by}
    if ids:
        who = dict((await s.execute(select(User.id, User.nd_username).where(User.id.in_(ids)))).all())
    titles = {}
    track_ids = {p.subject_id for p in rows if p.subject_type == "track"}
    if track_ids:
        titles = dict((await s.execute(select(Track.id, Track.title).where(Track.id.in_(track_ids)))).all())
    moves = await _moves(s, user, {p.subject_id for p in rows if p.kind in ("double", "listen") and p.state == "open"})
    edition_ids = {ident for p in rows if p.kind == "album_edition" for ident in (p.subject_id, p.to_json["into"])}
    refs = await registry.edition_refs(s, edition_ids) if edition_ids else {}
    out = []
    for p in rows:
        show = dict(p.show_json or {})
        if p.subject_type == "track":
            show["title_now"] = titles.get(p.subject_id) or show.get("title") or ""
        # where it is in the text, by the places of its lines; who an artist joins
        if p.kind == "lyrics":
            show["drop_at"] = list(p.to_json.get("drop") or [])
        elif p.kind == "uncensor":
            show["fix_at"] = sorted(int(k) for k in (p.to_json.get("replace") or {}))
        elif p.kind == "artist":
            show["into_id"] = p.to_json.get("into")
            show["picture"], show["into_picture"] = await _pictures(s, p.subject_id), await _pictures(s, p.to_json.get("into"))
            if p.state == "accepted" and (p.undo_json or {}).get("project"):
                show["answer"] = "project"  # «Это его проект», not joined
        elif p.kind == "twin":
            show["into_id"] = p.to_json.get("into")
            show["picture"], show["into_picture"] = await _pictures(s, p.subject_id), await _pictures(s, p.to_json.get("into"))
            if p.state == "open":
                show["case"] = await _case(s, user, p)
            elif p.state == "accepted" and (p.undo_json or {}).get("project"):
                show["answer"] = "project"
        elif p.kind == "album_edition":
            for key, ident in (("source_edition", p.subject_id), ("target_edition", p.to_json["into"])):
                records = refs.get(ident, [])
                show[key] = {**show[key], "sources": edition_sources(records),
                             "links": [link.model_dump() for link in edition_links(records)]}
        elif p.kind in ("double", "listen"):
            show["keep_id"] = p.to_json.get("keep")  # the copy that stays: its own row beside the one that goes
            if p.subject_id in moves:
                show["moves"] = moves[p.subject_id]
        elif p.kind == "version":
            show["of_id"] = p.to_json.get("of")  # the original: its own row above the version
            undo = p.undo_json or {}
            if p.state == "accepted" and (keep := undo.get("duplicate_keep")) is not None:
                show.update(answer="duplicate", keep_id=keep)
            elif p.state == "rejected" and undo.get("different_song"):
                show["answer"] = "different_song"
        was, to = _words(p, show)
        out.append(TidyProposalOut(
            id=p.id, kind=p.kind, section=p.section, tab=kind_common.tab_of(p.kind, p.subject_type),
            fix=kind_common.FIXES.get(p.kind, (p.kind, ""))[0], subject_type=p.subject_type, subject_id=p.subject_id, was=was,
            to=to, show=show, by=p.by, sure=p.sure, why=p.why, state=p.state, decided_at=p.decided_at,
            decided_by=who.get(p.decided_by), auto=p.auto, run_id=p.run_id))
    return out


def mine(user: User):
    """The questions a listener sees: the library's, everybody's, and their own (a match of their transfer)."""
    return or_(TidyProposal.user_id.is_(None), TidyProposal.user_id == user.id)


async def ready(s: AsyncSession, user: User) -> None:
    if await s.scalar(select(func.pg_try_advisory_xact_lock(7013444, user.id))):
        await kinds.offer_imports(s, user.id)
        await s.commit()
