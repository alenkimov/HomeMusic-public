"""What the page of «Наведение порядка» reads: the overview of its tabs, a page of questions, the marks the other pages
show, the journal of answers, what waits for what, the look-throughs done."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import case, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import corrections, discographies, registry, release_links
from app.catalog.release_editions import edition_links, edition_sources
from app.config import get_settings
from app.integrations import shared_search_connection
from app.library import album_splits
from app.made import Made
from app.models.accounts import User
from app.models.artists import Artist
from app.models.base import utcnow
from app.models.catalog import ArtistCatalogRelease, CatalogRelease, CatalogReleaseRef
from app.models.library import Track, TrackFile
from app.models.system import Job
from app.models.tidy import TidyAsked, TidyProposal, TidyRun, TrackReport
from app.permissions import has_perm
from app.tidy import (
    ai,
    areas,
    edition_recheck,
    kind_common,
    kind_lyrics,
    kinds,
    lyric_requests,
    progress,
    recheck,
    scan,
)
from app.tidy.schemas import (
    AlbumEvidenceOut,
    Tab,
    TidyAiOut,
    TidyAreaDoneOut,
    TidyFixOut,
    TidyOverviewOut,
    TidyProgressOut,
    TidyProposalOut,
    TidyRunOut,
    TidySectionOut,
    WaitingOut,
)
from app.tidy.shown import mine, ready, shown
from app.words import plural


async def overview(s: AsyncSession, user: User) -> TidyOverviewOut:
    await ready(s, user)  # a transfer's matches are counted; what is gone since the last look-through is not
    # a card of the albums' is the album the editions go with: its questions one
    question = case((TidyProposal.kind == "album_edition", -TidyProposal.to_json["into"].as_integer()), else_=TidyProposal.id)
    tab, fix = kind_common.tab_column().label("tab"), kind_common.fix_column().label("fix")
    counts: dict[str, dict[str, tuple[int, int]]] = defaultdict(dict)
    for at, what, n, sure in (await s.execute(
            select(tab, fix, func.count(question.distinct()), func.count(TidyProposal.id).filter(TidyProposal.sure))
            .where(kinds.visible_open(), mine(user)).group_by(tab, fix))).all():
        counts[at][what] = (n, 0 if what == "editions" else sure)  # editions: their cards say what is sure
    albums = await album_splits.waiting(s, user)  # one album in pieces (`AlbumMergeSection`): the albums' too
    sections = []
    for at in kind_common.TABS:
        fixes = [TidyFixOut(id=what, title=kind_common.FIX_TITLES.get(what, what), count=n, sure=sure)
                 for what, (n, sure) in sorted(counts[at].items(), key=lambda x: -x[1][0])]
        sections.append(TidySectionOut(id=at, title=kind_common.TAB_TITLES[at], count=sum(f.count for f in fixes) + (albums if at == "albums" else 0),
                                       sure=sum(f.sure for f in fixes), fixes=fixes))

    done_by_kind = dict((await s.execute(
        select(TidyProposal.kind, func.count(TidyProposal.id)).where(
            TidyProposal.auto, TidyProposal.state == "accepted", TidyProposal.decided_at >= utcnow() - timedelta(days=7))
        .group_by(TidyProposal.kind))).all())
    done_areas = [TidyAreaDoneOut(id=area, title=title, count=n) for area, (title, area_kinds) in areas.AREAS.items()
                  if (n := sum(done_by_kind.get(k, 0) for k in area_kinds))]
    status = await scan.status(s)
    is_running = await scan.running(s)
    now = await progress.now(s) if is_running else None
    spent = await ai.spent(s)
    limit = get_settings().tidy_ai_usd_month
    state = "off" if not ai.available() else "ok" if spent < limit else "limit"
    reports_open = 0
    uploads_pending = 0
    no_clean_audio = 0
    if has_perm(user, "manage_tidy"):
        reports_open = int((await s.scalar(
            select(func.count(TrackReport.id)).where(TrackReport.status == "open")
        )) or 0)
        reviewed_keys = select(TidyAsked.key).where(TidyAsked.key.like("upload_review:%"))
        uploads_pending = int((await s.scalar(
            select(func.count(Track.id)).where(
                Track.personal_only.is_(True),
                func.concat("upload_review:", Track.id).not_in(reviewed_keys),
            )
        )) or 0)
        no_clean_audio = int((await s.scalar(
            select(func.count(TidyProposal.id)).where(
                kinds.visible_open(include_exhausted=True),
                kinds.exhausted_censored_audio(),
                mine(user),
            )
        )) or 0)
    return TidyOverviewOut(
        checked_at=datetime.fromisoformat(status["checked_at"]) if status.get("checked_at") else None,
        running=is_running, can_scan=has_perm(user, "manage_tidy"),
        progress=TidyProgressOut.model_validate({**now, "step_started_at": now.get("step_started_at") or None})
        if now and now.get("step") else None,
        reading_texts=len(await lyric_requests.waiting(s)),
        reports_open=reports_open,
        uploads_pending=uploads_pending,
        no_clean_audio=no_clean_audio,
        ai=TidyAiOut(state=state, spent_usd=round(spent, 4), limit_usd=limit),
        sections=sections, total=sum(x.count for x in sections) + reports_open + uploads_pending,
        done_week=sum(x.count for x in done_areas), done_areas=done_areas)


async def waiting(s: AsyncSession, q: str | None) -> list[WaitingOut]:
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
        Job.status.in_(("queued", "running")), Job.kind.in_((discographies.JOB, edition_recheck.JOB, recheck.JOB)),
    ).order_by((Job.status == "running").desc(), Job.id).limit(60))).all()
    artists = {a.id: a.name for a in await s.scalars(select(Artist).where(Artist.id.in_(
        {payload["artist_id"] for kind, _, payload in queued if kind != recheck.JOB})))}
    tracks = {t.id: t for t in await s.scalars(select(Track).where(Track.id.in_(
        {payload["track_id"] for kind, _, payload in queued if kind == recheck.JOB})))}
    items: dict[tuple[str, int], WaitingOut] = {}
    for kind, status, payload in queued:
        running = status == "running"
        if kind == recheck.JOB:
            if track := tracks.get(payload["track_id"]):
                items.setdefault(("track", track.id), WaitingOut(kind="track", id=track.id, title=track.title,
                    artist=track.artist, cover=(track.catalog or {}).get("cover_small_url"),
                    reason="Сравниваем записи" if running else "В очереди на сравнение записей"))
        elif name := artists.get(ident := payload["artist_id"]):
            reason = (("Загружаем треклисты" if running else "В очереди на обновление дискографии") if kind == discographies.JOB
                      else ("Сверяем издания" if running else "В очереди на сверку изданий"))
            items.setdefault(("artist", ident), WaitingOut(kind="artist", id=ident, title=name, reason=reason))

    items.update(pending)
    items.update(await waiting_for_codes(s))
    items.update(await waiting_for_sources(s))

    for track in await s.scalars(select(Track).join(TrackFile).where(
        kind_lyrics.waiting_for_fingerprint(), Track.id.not_in(tracks),
    ).order_by(TrackFile.id.desc()).limit(30)):
        items["track", track.id] = WaitingOut(kind="track", id=track.id, title=track.title, artist=track.artist,
            cover=(track.catalog or {}).get("cover_small_url"), reason="Ждём аудиоотпечаток основного файла")
    return list(items.values())


async def waiting_for_sources(s: AsyncSession) -> dict[tuple[str, int], WaitingOut]:
    """The texts the look-through doubts, waiting to be read against the other sources of the song."""

    queued = await lyric_requests.waiting(s)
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


async def waiting_for_codes(s: AsyncSession) -> dict[tuple[str, int], WaitingOut]:
    """The singles and EPs that wait for Spotify to say the codes of their recordings: what they wait for, in a line
    over them (an account to be shared, when nobody shared one: then they wait for it), and the latest of them."""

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


async def album_evidence(s: AsyncSession, q: str) -> list[AlbumEvidenceOut]:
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
        fixed = await corrections.albums(s, [release_links.edition_snapshot(r) for r in members])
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


NO_CLEAN_AUDIO_FIX = "no_clean_audio"


async def proposals(s: AsyncSession, user: User, *, tab: Tab | None, fix: str | None, offset: int, limit: int,
                    focus: int | None) -> list[TidyProposalOut]:
    await ready(s, user)
    p = TidyProposal
    card = case((p.kind == "album_edition", -p.to_json["into"].as_integer()), else_=p.id)
    if fix == NO_CLEAN_AUDIO_FIX:
        q = select(p.id, p.sure, card.label("card")).where(
            kinds.visible_open(include_exhausted=True),
            kinds.exhausted_censored_audio(),
            mine(user),
        )
    else:
        q = select(p.id, p.sure, card.label("card")).where(
            kinds.visible_open(include_exhausted=focus is not None),
            mine(user),
        )
        if focus is not None:
            q = q.where(or_(~kinds.exhausted_censored_audio(), p.id == focus))
        if tab is not None:
            q = q.where(kind_common.tab_column() == tab)
        if fix is not None:
            q = q.where(kind_common.fix_column() == fix)
    visible = q.cte("visible_tidy")
    highlighted = func.bool_or(visible.c.id == focus).label("highlighted")
    sure = func.bool_or(visible.c.sure).label("sure")
    first = func.min(visible.c.id).label("first_id")
    page = (select(visible.c.card, highlighted, sure, first).group_by(visible.c.card)
            .order_by(highlighted.desc(), sure.desc(), first).offset(offset).limit(limit).subquery())
    rows = list(await s.scalars(select(p).join(visible, visible.c.id == p.id).join(page, page.c.card == visible.c.card)
                               .order_by(page.c.highlighted.desc(), page.c.sure.desc(), page.c.first_id, p.id)))
    return await shown(s, user, rows)


async def marks(s: AsyncSession, user: User) -> list[TidyProposalOut]:
    await ready(s, user)
    which = (kinds.visible_open(), mine(user), TidyProposal.subject_type != "release")
    # what is open, said shortly: asked every few seconds by every open app while a look-through goes, the marks
    # are made anew only when a proposal came, went or changed (or a while passed: the names shown beside them)
    version = ":".join(str(x) for x in (await s.execute(select(
        func.count(), func.max(TidyProposal.id), func.coalesce(func.sum(func.hashtext(func.concat_ws(
            ":", TidyProposal.id, TidyProposal.kind, TidyProposal.sure, TidyProposal.to_json, TidyProposal.show_json))), 0),
    ).where(*which))).one())

    async def make() -> list[TidyProposalOut]:
        rows = list((await s.execute(select(TidyProposal).where(*which)
                                     .order_by(TidyProposal.sure.desc(), TidyProposal.id))).scalars())
        return await shown(s, user, rows)

    return await _marks.get(user.id, version, make)


_marks: Made[list[TidyProposalOut]] = Made(keep_s=60)


async def journal(s: AsyncSession, user: User, *, tab: Tab | None, before: int | None, limit: int,
                  applied: bool) -> list[TidyProposalOut]:
    states = ("accepted",) if applied else ("accepted", "rejected", "reverted")
    q = select(TidyProposal).where(TidyProposal.state.in_(states), mine(user))
    if tab:
        q = q.where(kind_common.tab_column() == tab)
    if before and (last := await s.get(TidyProposal, before)) is not None and last.decided_at is not None:
        q = q.where(tuple_(TidyProposal.decided_at, TidyProposal.id) < tuple_(last.decided_at, last.id))
    rows = list((await s.execute(q.order_by(TidyProposal.decided_at.desc(), TidyProposal.id.desc()).limit(limit))).scalars())
    return await shown(s, user, rows)


async def runs(s: AsyncSession, limit: int) -> list[TidyRunOut]:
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
