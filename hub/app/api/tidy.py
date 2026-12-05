"""«Наведение порядка» (app/tidy): what it found, the answers to it, and the journal of what was accepted.

Anybody signed in answers — the library is everybody's, as its names are (app/library/edits.py); a file to delete
is still the business of who keeps it (app/library/access.py). The look-through by request costs the AI: the
admins start it.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import admin_user, current_user
from app.catalog.models import CatalogCorrectionOut, Source
from app.catalog.schemas import ServiceLinkOut
from app.config import get_settings
from app.db import get_session
from app.events import bus
from app.jobs.queue import notify
from app.made import Made
from app.models import TidyKind, TidyProposal, TidySection, TidyState, TidySubjectType, User
from app.schema import Schema
from app.tidy import ai, kinds, scan
from app.words import plural

router = APIRouter(prefix="/api/tidy", tags=["tidy"])

Tab = Literal["artists", "albums", "tracks", "lyrics"]  # `kinds.TABS`: what a question is about


class TidyFixOut(Schema):
    id: str  # `kinds.FIXES`: what is to be done
    title: str
    count: int
    sure: int = 0


class TidySectionOut(Schema):
    """A tab of the page: what the questions are about, and what is to be done of it (`fixes`)."""
    id: Tab
    title: str
    count: int  # waiting for an answer
    sure: int = 0  # of them, the ones a rule or a sure AI found
    fixes: list[TidyFixOut] = []


class TidyAiOut(Schema):
    state: Literal["ok", "limit", "off"]  # off: no AI set up, or no allowance
    spent_usd: float
    limit_usd: float


class TidyAreaDoneOut(Schema):
    id: str  # an area of «Доверие» (`autopilot.AREAS`)
    title: str
    count: int


class TidyProgressOut(Schema):
    """How far the look-through going on has got (`app.tidy.progress`)."""
    run_id: int
    started_at: datetime
    step: int  # of `steps`, from 1
    steps: int
    key: str
    title: str
    step_started_at: datetime | None = None
    done: int  # of the step
    total: int | None = None  # None: not known
    did: list[TidyAreaDoneOut]  # done by itself so far, by area of «Доверие»


class TidyOverviewOut(Schema):
    checked_at: datetime | None = None
    running: bool
    can_scan: bool
    ai: TidyAiOut
    sections: list[TidySectionOut]
    total: int  # waiting for an answer
    done_week: int  # done by itself in the last seven days
    done_areas: list[TidyAreaDoneOut]  # of them, by area
    progress: TidyProgressOut | None = None  # while a look-through goes
    reading_texts: int = 0  # texts waiting to be laid against their other sources, in the background


class TidyAreaOut(Schema):
    id: str
    title: str
    level: Literal["auto", "ask", "off"]


class TidyTrustOut(Schema):
    areas: list[TidyAreaOut]
    can_edit: bool


class TidyTrustIn(Schema):
    levels: dict[str, Literal["auto", "ask", "off"]]


class TidyRunOut(Schema):
    id: int
    started_at: datetime
    finished_at: datetime | None = None
    found: int
    done: int  # done by itself
    kinds: dict[str, int]  # of them, by kind, still accepted


class TidyRunRevertOut(Schema):
    reverted: int
    failed: int


class TwinClueOut(Schema):
    """A clue of a twin case: an alias in the name, recordings that sound the same, an album of one name."""

    kind: Literal["alias", "sound", "album"]
    text: str
    weight: float  # how much it says the two are one: the clues' sum against the bands decides


class TwinAlbumOut(Schema):
    """An album of a twin case as it is now."""

    id: int
    title: str
    artist: str
    tracks: int
    cover: str | None


class TwinTrackOut(Schema):
    """A track of a twin case: its name, artist and the file that plays."""

    id: int
    title: str
    artist: str
    file: str


class MovesOut(Schema):
    """What of a copy's goes to the track that stays: whether it is in the asker's «Любимое», in how many other
    playlists it stands, how many times it was listened to."""

    liked: bool
    playlists: int
    plays: int


class TwinAlbumMoveOut(Schema):
    source: TwinAlbumOut
    target: TwinAlbumOut


class TwinTrackMoveOut(Schema):
    gone: TwinTrackOut
    keep: TwinTrackOut
    moves: MovesOut


class TwinCaseOut(Schema):
    """What joining a twin case does to the library as it is now: each album of the one that goes into the album of
    that name of the one that stays, each recording of both into one track."""

    albums: list[TwinAlbumMoveOut]
    tracks: list[TwinTrackMoveOut]


class TidyEditionOut(Schema):
    """An edition of an album as a card of joining editions shows it."""

    id: int
    title: str
    artist: str
    source: Source
    sources: list[str] = []
    links: list[ServiceLinkOut] = []
    cover: str | None = None
    tracks: int
    date: str | None = None


class LyricsPairOut(Schema):
    """A censored line of a text and what it becomes."""

    was: str
    to: str
    source: str | None = None


class LyricsCoverageOut(Schema):
    fixed: int
    total: int


class LineSourceOut(Schema):
    source: str
    variant_id: int | None = None


class LineEvidenceOut(Schema):
    """Where a line of a text was read: the sources that have it."""

    line: int
    sources: list[LineSourceOut]


class TidyShowOut(Schema):
    """What a page draws of a proposal's subject; which of the fields there are depends on the kind. Kept as
    `show_json` by the scan and completed as it is listed (`_out`); keys only the scan reads are not sent."""

    source_edition: TidyEditionOut | None = None
    target_edition: TidyEditionOut | None = None
    edition_warning: str | None = None
    attachment: bool | None = None
    # the choice made on a card that offered several ways to resolve a pair
    answer: Literal["project", "duplicate", "different_song"] | None = None
    # a transfer's match: the service it came from, the song as it named it, the transfer's row
    source: str | None = None
    title: str | None = None
    artist: str | None = None
    duration_s: int | None = None
    item_id: int | None = None
    separated_track_id: int | None = None
    what: str | None = None
    line: str | None = None
    cover: str | None = None
    album_id: int | None = None
    artist_id: int | None = None
    title_now: str | None = None
    # a version: the song's track it is a version of, and its library track
    of_title: str | None = None
    of_artist: str | None = None
    of_id: int | None = None
    label: str | None = None
    # a double: its file, the one that stays; its album and the other's; the library track that stays
    file: str | None = None
    album: str | None = None
    keep_title: str | None = None
    keep_file: str | None = None
    keep_album: str | None = None
    keep_id: int | None = None
    likeness: float | None = None  # «Послушайте»: how alike the two sound, in per cent
    clues: list[TwinClueOut] | None = None  # a twin: what tells the two are one person
    case: TwinCaseOut | None = None  # a twin, still open: its albums and tracks as they are now
    moves: MovesOut | None = None  # a double, still open
    ref: str | None = None  # a profile: the catalog's page to untie
    # an artist joined: who into, and the small photos of the one that joins and of the one it joins
    name: str | None = None
    into_name: str | None = None
    into_line: str | None = None
    into_id: int | None = None
    picture: str | None = None
    into_picture: str | None = None
    # a text: the lines to drop, its censored lines and what they become, where they were read, and their places in
    # the text as it is
    lines: list[str] | None = None
    pairs: list[LyricsPairOut] | None = None
    coverage: LyricsCoverageOut | None = None
    evidence: list[LineEvidenceOut] | None = None
    drop_at: list[int] | None = None
    fix_at: list[int] | None = None


class TidyProposalOut(Schema):
    id: int
    kind: TidyKind
    section: TidySection
    tab: Tab  # what it is about
    fix: str  # what is to be done of it
    subject_type: TidySubjectType
    subject_id: int
    was: str  # what the subject is, in words
    to: str  # what it would be
    show: TidyShowOut
    by: Literal["rule", "ai"]
    sure: bool
    why: str
    state: TidyState
    decided_at: datetime | None = None
    decided_by: str | None = None  # who answered; none and `auto` — it was done by itself
    auto: bool = False
    run_id: int | None = None  # the look-through that did it by itself


class WaitingOut(Schema):
    # spotify: the codes of recordings wanted from it; lyrics: how many texts wait to be read against other sources
    kind: Literal["artist", "track", "release", "spotify", "lyrics"]
    id: int
    title: str
    artist: str | None = None
    cover: str | None = None
    reason: str


class EvidenceEditionOut(Schema):
    id: int
    title: str
    artist: str
    cover: str | None = None
    tracks: int | None
    date: str | None = None
    sources: list[str] = []
    links: list[ServiceLinkOut] = []


class TitledCorrectionOut(CatalogCorrectionOut):
    title: str  # of the release or the track it corrects


class AlbumEvidenceOut(Schema):
    id: int
    title: str
    artist: str
    cover: str | None = None
    track_count: int | None
    editions: list[EvidenceEditionOut]
    corrections: list[TitledCorrectionOut]


class AcceptSureIn(Schema):
    tab: Tab
    fix: str | None = None


class AcceptSureOut(Schema):
    accepted: int
    failed: int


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
    from app.library import looks
    from app.models import Artist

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
    from sqlalchemy import func

    from app.models import PlayEvent, Playlist, PlaylistItem
    from app.playlists import LIKED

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
    from app.library import acoustic
    from app.library.artwork import album_cover_url
    from app.library.files import mains
    from app.models import Album, Track
    from app.tidy import twins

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


async def _out(s: AsyncSession, user: User, rows: list[TidyProposal]) -> list[TidyProposalOut]:
    from app.catalog import registry
    from app.catalog.release_editions import edition_links, edition_sources
    from app.models import Track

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
            id=p.id, kind=p.kind, section=p.section, tab=kinds.tab_of(p.kind, p.subject_type),
            fix=kinds.FIXES.get(p.kind, (p.kind, ""))[0], subject_type=p.subject_type, subject_id=p.subject_id, was=was,
            to=to, show=show, by=p.by, sure=p.sure, why=p.why, state=p.state, decided_at=p.decided_at,
            decided_by=who.get(p.decided_by), auto=p.auto, run_id=p.run_id))
    return out


def _mine(user: User):
    """The questions a listener sees: the library's, everybody's, and their own (a match of their transfer)."""
    return or_(TidyProposal.user_id.is_(None), TidyProposal.user_id == user.id)


async def _ready(s: AsyncSession, user: User) -> None:
    if await s.scalar(select(func.pg_try_advisory_xact_lock(7013444, user.id))):
        await kinds.offer_imports(s, user.id)
        await s.commit()


async def _proposal(s: AsyncSession, proposal_id: int, user: User) -> TidyProposal:
    p = await s.get(TidyProposal, proposal_id)
    if p is None or (p.user_id is not None and p.user_id != user.id):
        raise HTTPException(404, "Предложение не найдено")
    return p


async def _done(s: AsyncSession, user: User, after: kinds.After | None) -> None:
    if after is not None:
        await after.queue(s, user)
    await s.commit()
    notify()
    if after is not None:
        bus.publish(user.id, "library", {"kind": "changed", "album_id": None})
    bus.broadcast("tidy", {"kind": "decided"})


@router.get("", response_model=TidyOverviewOut)
async def overview(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    from app.api.library import split_waiting

    await _ready(s, user)  # a transfer's matches are counted; what is gone since the last look-through is not
    # a card of the albums' is the album the editions go with: its questions one
    question = case((TidyProposal.kind == "album_edition", -TidyProposal.to_json["into"].as_integer()), else_=TidyProposal.id)
    tab, fix = kinds.tab_column().label("tab"), kinds.fix_column().label("fix")
    counts: dict[str, dict[str, tuple[int, int]]] = defaultdict(dict)
    for at, what, n, sure in (await s.execute(
            select(tab, fix, func.count(question.distinct()), func.count(TidyProposal.id).filter(TidyProposal.sure))
            .where(kinds.visible_open(), _mine(user)).group_by(tab, fix))).all():
        counts[at][what] = (n, 0 if what == "editions" else sure)  # editions: their cards say what is sure
    albums = await split_waiting(s, user)  # one album in pieces (`AlbumMergeSection`): the albums' too
    sections = []
    for at in kinds.TABS:
        fixes = [TidyFixOut(id=what, title=kinds.FIX_TITLES.get(what, what), count=n, sure=sure)
                 for what, (n, sure) in sorted(counts[at].items(), key=lambda x: -x[1][0])]
        sections.append(TidySectionOut(id=at, title=kinds.TAB_TITLES[at], count=sum(f.count for f in fixes) + (albums if at == "albums" else 0),
                                       sure=sum(f.sure for f in fixes), fixes=fixes))
    from datetime import timedelta

    from app.models import utcnow
    from app.tidy import autopilot

    done_by_kind = dict((await s.execute(
        select(TidyProposal.kind, func.count(TidyProposal.id)).where(
            TidyProposal.auto, TidyProposal.state == "accepted", TidyProposal.decided_at >= utcnow() - timedelta(days=7))
        .group_by(TidyProposal.kind))).all())
    done_areas = [TidyAreaDoneOut(id=area, title=title, count=n) for area, (title, area_kinds) in autopilot.AREAS.items()
                  if (n := sum(done_by_kind.get(k, 0) for k in area_kinds))]
    from app.tidy import lyric_sources, progress

    status = await scan.status(s)
    is_running = await scan.running(s)
    now = await progress.now(s) if is_running else None
    spent = await ai.spent(s)
    limit = get_settings().tidy_ai_usd_month
    state = "off" if not ai.available() else "ok" if spent < limit else "limit"
    return TidyOverviewOut(
        checked_at=datetime.fromisoformat(status["checked_at"]) if status.get("checked_at") else None,
        running=is_running, can_scan=user.is_admin,
        progress=TidyProgressOut.model_validate({**now, "step_started_at": now.get("step_started_at") or None})
        if now and now.get("step") else None,
        reading_texts=len(await lyric_sources.waiting(s)),
        ai=TidyAiOut(state=state, spent_usd=round(spent, 4), limit_usd=limit),
        sections=sections, total=sum(x.count for x in sections),
        done_week=sum(x.count for x in done_areas), done_areas=done_areas)


@router.get("/waiting", response_model=list[WaitingOut])
async def waiting(q: str | None = Query(None, min_length=2, max_length=160), user: User = Depends(current_user),
                  s: AsyncSession = Depends(get_session, scope="function")):
    from datetime import timedelta

    from app.catalog import discographies
    from app.models import Artist, ArtistCatalogRelease, CatalogReleaseRef, Job, Track, TrackFile, utcnow
    from app.tidy import editions, recordings

    snapshot = CatalogReleaseRef.album_json
    track_count = case((func.jsonb_typeof(snapshot["tracks"]) == "array", func.jsonb_array_length(snapshot["tracks"])), else_=0)
    expected = snapshot["nb_tracks"].as_integer()
    releases = select(CatalogReleaseRef.release_id, snapshot).where(snapshot.is_not(None),
        or_(track_count == 0, expected > track_count))
    if q is not None:
        releases = releases.where(snapshot["title"].as_string().icontains(q, autoescape=True)).order_by(CatalogReleaseRef.release_id.desc())
    else:
        releases = releases.join(ArtistCatalogRelease, ArtistCatalogRelease.release_ref == CatalogReleaseRef.ref).where(
            ArtistCatalogRelease.listed, ArtistCatalogRelease.seen_at >= utcnow() - timedelta(days=1),
        ).order_by(ArtistCatalogRelease.seen_at.desc())
    pending = {}
    for ident, album in await s.execute(releases.limit(30)):
        known, total = len(album.get("tracks") or []), album.get("nb_tracks")
        reason = f"Треклист неполный · {known} из {total}" if total else "Треклист недоступен"
        pending.setdefault(("release", ident), WaitingOut(kind="release", id=ident, title=album["title"], artist=album["artist"],
            cover=album.get("cover_small_url") or album.get("cover_url"), reason=reason))
    if q is not None:
        return list(pending.values())

    queued = (await s.execute(select(Job.kind, Job.status, Job.payload_json).where(
        Job.status.in_(("queued", "running")), Job.kind.in_((discographies.JOB, editions.JOB, recordings.JOB)),
    ).order_by((Job.status == "running").desc(), Job.id).limit(60))).all()
    artists = {a.id: a.name for a in await s.scalars(select(Artist).where(Artist.id.in_(
        {payload["artist_id"] for kind, _, payload in queued if kind != recordings.JOB})))}
    tracks = {t.id: t for t in await s.scalars(select(Track).where(Track.id.in_(
        {payload["track_id"] for kind, _, payload in queued if kind == recordings.JOB})))}
    items: dict[tuple[str, int], WaitingOut] = {}
    for kind, status, payload in queued:
        running = status == "running"
        if kind == recordings.JOB:
            if track := tracks.get(payload["track_id"]):
                items.setdefault(("track", track.id), WaitingOut(kind="track", id=track.id, title=track.title,
                    artist=track.artist, cover=(track.catalog or {}).get("cover_small_url"),
                    reason="Сравниваем записи" if running else "В очереди на сравнение записей"))
        elif name := artists.get(ident := payload["artist_id"]):
            reason = (("Загружаем треклисты" if running else "В очереди на обновление дискографии") if kind == discographies.JOB
                      else ("Сверяем издания" if running else "В очереди на сверку изданий"))
            items.setdefault(("artist", ident), WaitingOut(kind="artist", id=ident, title=name, reason=reason))

    items.update(pending)
    items.update(await _waiting_for_codes(s))
    items.update(await _waiting_for_sources(s))

    for track in await s.scalars(select(Track).join(TrackFile).where(
        kinds.waiting_for_fingerprint(), Track.id.not_in(tracks),
    ).order_by(TrackFile.id.desc()).limit(30)):
        items["track", track.id] = WaitingOut(kind="track", id=track.id, title=track.title, artist=track.artist,
            cover=(track.catalog or {}).get("cover_small_url"), reason="Ждём аудиоотпечаток основного файла")
    return list(items.values())


async def _waiting_for_sources(s: AsyncSession) -> dict[tuple[str, int], WaitingOut]:
    """The texts the look-through doubts, waiting to be read against the other sources of the song."""
    from app.models import Track
    from app.tidy import lyric_sources

    queued = await lyric_sources.waiting(s)
    if not queued:
        return {}
    first = sorted(queued, key=lambda i: (not queued[i], i))[:30]
    out = {("lyrics", 0): WaitingOut(kind="lyrics", id=0, title=f"Тексты сверяются с другими источниками · {len(queued)}",
        reason="Строки, похожие на рекламу, и слова под цензурой проверяются по текстам из других источников — "
               "понемногу в фоне")} if len(queued) > len(first) else {}
    for track in await s.scalars(select(Track).where(Track.id.in_(first))):
        out["track", track.id] = WaitingOut(kind="track", id=track.id, title=track.title, artist=track.artist,
            cover=(track.catalog or {}).get("cover_small_url"),
            reason="Сверяем текст с другими источниками" if queued[track.id] else "В очереди на сверку текста с другими источниками")
    return out


async def _waiting_for_codes(s: AsyncSession) -> dict[tuple[str, int], WaitingOut]:
    """The singles and EPs that wait for Spotify to say the codes of their recordings: what they wait for, in a line
    over them (an account to be shared, when nobody shared one: then they wait for it), and the latest of them."""
    from app.integrations import shared_search_connection

    p = TidyProposal
    query = select(p).where(p.state == "open", kinds.waiting_for_codes())
    total = await s.scalar(query.with_only_columns(func.count()))
    if not total:
        return {}
    shared = await shared_search_connection(s, "spotify") is not None
    out = {("spotify", 0): WaitingOut(kind="spotify", id=0, title=f"Синглы и EP ждут коды записей из Spotify · {total}",
        reason="Привяжутся к альбомам сами, когда Spotify подтвердит коды. Получаем их понемногу в фоне" if shared else
        "Общего входа в Spotify нет — кодам неоткуда прийти. Подключите Spotify в «Интеграциях» и разрешите искать "
        "через него всем: привязки закончатся сами")}
    for row in await s.scalars(query.order_by(p.id.desc()).limit(30)):
        part = row.show_json.get("source_edition") or {}
        into = (row.show_json.get("target_edition") or {}).get("title")
        n = len(row.show_json.get("spotify_isrc_refs") or [])
        out["release", row.subject_id] = WaitingOut(kind="release", id=row.subject_id, title=part.get("title") or "Релиз",
            artist=part.get("artist"), cover=part.get("cover"),
            reason=f"К альбому «{into}» · ждём {n} {plural(n, 'код', 'кода', 'кодов')} записей из Spotify")
    return out


@router.get("/album-evidence", response_model=list[AlbumEvidenceOut])
async def album_evidence(q: str = Query(min_length=2, max_length=160), user: User = Depends(current_user),
                         s: AsyncSession = Depends(get_session, scope="function")):
    from app.catalog import corrections, registry
    from app.catalog.release_editions import edition_links, edition_sources
    from app.models import CatalogRelease, CatalogReleaseRef

    parent = func.coalesce(CatalogRelease.edition_of_id, CatalogRelease.id)
    here = CatalogRelease.album_json["title"].as_string().icontains(q, autoescape=True)
    aliases = select(CatalogReleaseRef.release_id).where(CatalogReleaseRef.album_json["title"].as_string().icontains(q, autoescape=True))
    roots = await s.scalars(select(parent).where(CatalogRelease.merged_into_id.is_(None),
        or_(here, CatalogRelease.id.in_(aliases))).distinct().order_by(parent.desc()).limit(16))
    out = []
    for ident in roots:
        root = await s.get_one(CatalogRelease, ident)
        if not root.album_json:
            continue
        members = [r for r in await registry.editions(s, root) if r.album_json]
        fixed = await corrections.albums(s, [registry.edition_snapshot(r) for r in members])
        refs = await registry.edition_refs(s, [r.id for r in members])
        album = await registry.combined_edition(s, members) if len(members) > 1 else fixed[0]
        edits = {}
        for item in fixed:
            for change in item.corrections:
                edits[item.ref, change.field] = {"title": item.title, **change.model_dump()}
            for track in item.tracks or []:
                for change in track.corrections:
                    edits[track.ref, change.field] = {"title": track.title, **change.model_dump()}
        out.append(AlbumEvidenceOut(id=ident, title=album.title, artist=album.artist,
            cover=album.cover_small_url or album.cover_url, track_count=len(album.tracks) if album.tracks else album.nb_tracks,
            editions=[{"id": r.id, "title": a.title, "artist": a.artist, "cover": a.cover_small_url or a.cover_url,
                       "tracks": a.nb_tracks, "date": a.release_date.isoformat() if a.release_date else None,
                       "sources": edition_sources(refs.get(r.id, [])),
                       "links": [link.model_dump() for link in edition_links(refs.get(r.id, []))]}
                      for r, a in zip(members, fixed, strict=True)], corrections=list(edits.values())))
    return sorted(out, key=lambda a: (len(a.editions) == 1, a.title.casefold() != q.casefold(), a.id))


@router.get("/proposals", response_model=list[TidyProposalOut])
async def proposals(tab: Tab | None = None, fix: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(32, ge=1, le=100),
                    focus: int | None = None, user: User = Depends(current_user),
                    s: AsyncSession = Depends(get_session, scope="function")):
    await _ready(s, user)
    p = TidyProposal
    card = case((p.kind == "album_edition", -p.to_json["into"].as_integer()), else_=p.id)
    q = select(p.id, p.sure, card.label("card")).where(kinds.visible_open(), _mine(user))
    if tab is not None:
        q = q.where(kinds.tab_column() == tab)
    if fix is not None:
        q = q.where(kinds.fix_column() == fix)
    visible = q.cte("visible_tidy")
    highlighted = func.bool_or(visible.c.id == focus).label("highlighted")
    sure = func.bool_or(visible.c.sure).label("sure")
    first = func.min(visible.c.id).label("first_id")
    page = (select(visible.c.card, highlighted, sure, first).group_by(visible.c.card)
            .order_by(highlighted.desc(), sure.desc(), first).offset(offset).limit(limit).subquery())
    rows = list(await s.scalars(select(p).join(visible, visible.c.id == p.id).join(page, page.c.card == visible.c.card)
                               .order_by(page.c.highlighted.desc(), page.c.sure.desc(), page.c.first_id, p.id)))
    return await _out(s, user, rows)


@router.get("/marks", response_model=list[TidyProposalOut])
async def marks(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """Everything that waits for an answer, of every section: the pages mark what it is about (a track's row, an
    album's or an artist's name, the lines of a text) and lead from the mark to it."""
    await _ready(s, user)
    which = (kinds.visible_open(), _mine(user), TidyProposal.subject_type != "release")
    # what is open, said shortly: asked every few seconds by every open app while a look-through goes, the marks
    # are made anew only when a proposal came, went or changed (or a while passed: the names shown beside them)
    version = ":".join(str(x) for x in (await s.execute(select(
        func.count(), func.max(TidyProposal.id), func.coalesce(func.sum(func.hashtext(func.concat_ws(
            ":", TidyProposal.id, TidyProposal.kind, TidyProposal.sure, TidyProposal.to_json, TidyProposal.show_json))), 0),
    ).where(*which))).one())

    async def make() -> list[TidyProposalOut]:
        rows = list((await s.execute(select(TidyProposal).where(*which)
                                     .order_by(TidyProposal.sure.desc(), TidyProposal.id))).scalars())
        return await _out(s, user, rows)

    return await _marks.get(user.id, version, make)


_marks: Made[list[TidyProposalOut]] = Made(keep_s=60)


@router.get("/journal", response_model=list[TidyProposalOut])
async def journal(tab: Tab | None = None, before: int | None = None, limit: int = Query(50, ge=1, le=200),
                  applied: bool = False,
                  user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """What was decided — accepted, rejected, taken back — the latest decided first; `before`: the page after that
    proposal."""
    states = ("accepted",) if applied else ("accepted", "rejected", "reverted")
    q = select(TidyProposal).where(TidyProposal.state.in_(states), _mine(user))
    if tab:
        q = q.where(kinds.tab_column() == tab)
    if before and (last := await s.get(TidyProposal, before)) is not None and last.decided_at is not None:
        q = q.where(tuple_(TidyProposal.decided_at, TidyProposal.id) < tuple_(last.decided_at, last.id))
    rows = list((await s.execute(q.order_by(TidyProposal.decided_at.desc(), TidyProposal.id.desc()).limit(limit))).scalars())
    return await _out(s, user, rows)


def _recordings_changed(p: TidyProposal) -> set[int]:
    if p.subject_type != "track" or p.kind not in (*kinds.RECORDING_KINDS, "title", "cyrillic"):
        return set()
    return {i for i in (p.subject_id, p.to_json.get("of"), p.to_json.get("keep")) if i is not None}


async def _decide(s: AsyncSession, user: User, proposal_id: int, what: str,
                  skip: frozenset[str] = frozenset()) -> TidyProposalOut:
    from app.tidy.recordings import request

    p = await _proposal(s, proposal_id, user)
    after = None
    try:
        if what == "accept":
            after = await kinds.accept(s, user, p, skip)
        elif what == "duplicate":
            after = await kinds.accept(s, user, p, duplicate=True)
        elif what == "reject":
            await kinds.reject(s, user, p)
            if p.kind == "import_match":
                after = kinds.After(rewrite=set())
        elif what == "project":
            await kinds.project(s, user, p)
        elif what == "reopen":
            await kinds.reopen(s, p)
        elif what == "review":
            after = await kinds.review(s, user, p)
        else:
            after = await kinds.revert(s, user, p)
    except kinds.Changed as e:
        await s.commit()  # a proposal whose subject changed is gone: so it is for the next asking too
        bus.broadcast("tidy", {"kind": "decided"})
        raise HTTPException(409, str(e)) from e
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await request(s, _recordings_changed(p))
    (out,) = await _out(s, user, [p])
    await _done(s, user, after)
    return out


class AcceptIn(Schema):
    """The steps of a case left out (`twins.apply`): «artist», «album:<id>», «track:<id>»."""
    skip: list[str] = []


@router.post("/proposals/{proposal_id}/accept", response_model=TidyProposalOut)
async def accept(proposal_id: int, body: AcceptIn | None = None, user: User = Depends(current_user),
                 s: AsyncSession = Depends(get_session, scope="function")):
    return await _decide(s, user, proposal_id, "accept", frozenset(body.skip) if body else frozenset())


@router.post("/proposals/{proposal_id}/reject", response_model=TidyProposalOut)
async def reject(proposal_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    return await _decide(s, user, proposal_id, "reject")


@router.post("/proposals/{proposal_id}/duplicate", response_model=TidyProposalOut)
async def as_duplicate(proposal_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """Merge a pair offered as versions after the listener identifies it as one recording."""
    return await _decide(s, user, proposal_id, "duplicate")


@router.post("/proposals/{proposal_id}/project", response_model=TidyProposalOut)
async def as_project(proposal_id: int, user: User = Depends(current_user),
                     s: AsyncSession = Depends(get_session, scope="function")):
    """«Это его проект»: of two artists offered to be joined — two projects of one person."""
    return await _decide(s, user, proposal_id, "project")


@router.post("/proposals/{proposal_id}/reopen", response_model=TidyProposalOut)
async def reopen(proposal_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """A rejection taken back."""
    return await _decide(s, user, proposal_id, "reopen")


@router.post("/proposals/{proposal_id}/review", response_model=TidyProposalOut)
async def review(proposal_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """«Вернуть на рассмотрение»: any decision taken back, the proposal open again (an accepted one undone first)."""
    return await _decide(s, user, proposal_id, "review")


@router.post("/proposals/{proposal_id}/revert", response_model=TidyProposalOut)
async def revert(proposal_id: int, user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """What an accepted proposal did, taken back."""
    return await _decide(s, user, proposal_id, "revert")


@router.post("/accept-sure", response_model=AcceptSureOut)
async def accept_sure(body: AcceptSureIn, user: User = Depends(current_user),
                      s: AsyncSession = Depends(get_session, scope="function")):
    """Accept every sure proposal of the tab (of its fix, if one is told); one that cannot be done (changed since, somebody else's file) is
    left, and the others go on."""
    from app.tidy.recordings import request

    query = select(TidyProposal.id).where(kinds.tab_column() == body.tab, kinds.visible_open(), TidyProposal.sure, _mine(user))
    if body.fix:
        query = query.where(kinds.fix_column() == body.fix)
    ids = list((await s.execute(query.order_by(TidyProposal.id))).scalars())
    accepted = failed = 0
    after = kinds.After(rewrite=set(), playlists=set())
    track_ids: set[int] = set()
    for proposal_id in ids:
        p = await s.get(TidyProposal, proposal_id)
        try:
            async with s.begin_nested():
                done = await kinds.accept(s, user, p, automatic=p.kind == "album_edition")
        except (kinds.Changed, PermissionError, ValueError):
            failed += 1
            continue
        accepted += 1
        track_ids.update(_recordings_changed(p))
        after.rewrite |= done.rewrite
        after.scan = after.scan or done.scan
        after.playlists |= done.playlists or set()
    await request(s, track_ids)
    await _done(s, user, after)
    return AcceptSureOut(accepted=accepted, failed=failed)


@router.get("/trust", response_model=TidyTrustOut)
async def get_trust(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """«Доверие»: what is done by itself, asked about, or not looked for — by area."""
    from app.tidy import autopilot

    level = await autopilot.trust(s)
    return TidyTrustOut(areas=[TidyAreaOut(id=area, title=title, level=level.levels[area])
                               for area, (title, _) in autopilot.AREAS.items()],
                        can_edit=user.is_admin)


@router.put("/trust", response_model=TidyTrustOut)
async def put_trust(body: TidyTrustIn, user: User = Depends(admin_user),
                    s: AsyncSession = Depends(get_session, scope="function")):
    from app.tidy import autopilot

    try:
        await autopilot.set_trust(s, autopilot.Trust(levels=dict(body.levels)))
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await s.commit()
    bus.broadcast("tidy", {"kind": "trust"})
    return await get_trust(user, s)


@router.get("/runs", response_model=list[TidyRunOut])
async def runs(limit: int = Query(20, ge=1, le=100), user: User = Depends(current_user),
               s: AsyncSession = Depends(get_session, scope="function")):
    """The latest look-throughs, and what each did by itself (still standing) by kind."""
    from app.models import TidyRun

    rows = list((await s.execute(select(TidyRun).order_by(TidyRun.id.desc()).limit(limit))).scalars())
    by_run: dict[int, dict[str, int]] = {}
    if rows:
        for run_id, kind, n in (await s.execute(
                select(TidyProposal.run_id, TidyProposal.kind, func.count(TidyProposal.id))
                .where(TidyProposal.run_id.in_([r.id for r in rows]), TidyProposal.state == "accepted")
                .group_by(TidyProposal.run_id, TidyProposal.kind))).all():
            by_run.setdefault(run_id, {})[kind] = n
    return [TidyRunOut(id=r.id, started_at=r.started_at, finished_at=r.finished_at, found=r.found, done=r.done,
                       kinds=by_run.get(r.id, {})) for r in rows]


@router.post("/runs/{run_id}/revert", response_model=TidyRunRevertOut)
async def revert_run(run_id: int, user: User = Depends(admin_user), s: AsyncSession = Depends(get_session, scope="function")):
    """Take back all a look-through did by itself."""
    from app.tidy import autopilot

    back, failed, after = await autopilot.revert_run(s, user, run_id)
    await _done(s, user, after)
    return TidyRunRevertOut(reverted=back, failed=failed)


@router.post("/scan", response_model=TidyOverviewOut)
async def start_scan(user: User = Depends(admin_user), s: AsyncSession = Depends(get_session, scope="function")):
    """«Проверить сейчас»: a look-through is queued (unless one is under way)."""
    await scan.request(s)
    await s.commit()
    notify()
    return await overview(user, s)
