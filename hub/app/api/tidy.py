"""«Наведение порядка» (app/tidy): what it found, the answers to it, and the journal of what was accepted.

Anybody signed in answers — the library is everybody's, as its names are (app/library/edits.py); a file to delete
is still the business of who keeps it (app/library/access.py). The look-through by request costs the AI: the
admins start it.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import admin_user, current_user, ensure_perm, has_perm, require_perm
from app.db import get_session
from app.events import bus
from app.jobs.queue import notify
from app.models.accounts import User
from app.models.tidy import TidyProposal
from app.tidy import (
    answers,
    areas,
    audio_status,
    autopilot,
    kinds,
    outcome,
    page,
    scan,
    shown,
)
from app.tidy.recheck import request
from app.tidy.schemas import (
    AcceptIn,
    AcceptSureIn,
    AcceptSureOut,
    AlbumEvidenceOut,
    AudioIntelStatusOut,
    Tab,
    TidyAiOut,
    TidyAreaOut,
    TidyOverviewOut,
    TidyProposalOut,
    TidyRunOut,
    TidyRunRevertOut,
    TidyTrustIn,
    TidyTrustOut,
    WaitingOut,
)

router = APIRouter(prefix="/api/tidy", tags=["tidy"])


async def _proposal(s: AsyncSession, proposal_id: int, user: User) -> TidyProposal:
    p = await s.get(TidyProposal, proposal_id)
    if p is None or (p.user_id is not None and p.user_id != user.id):
        raise HTTPException(404, "Предложение не найдено")
    if p.user_id is None:
        ensure_perm(user, "manage_tidy", detail="Разбирать общие предложения могут только модераторы и администратор")
    return p


@router.get("", response_model=TidyOverviewOut)
async def overview(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    if not has_perm(user, "manage_tidy"):
        return TidyOverviewOut(
            running=False,
            can_scan=False,
            ai=TidyAiOut(state="off", spent_usd=0.0, limit_usd=0.0),
            sections=[],
            total=0,
            done_week=0,
            done_areas=[],
        )
    return await page.overview(s, user)


@router.get("/audio-status", response_model=AudioIntelStatusOut)
async def audio_intel_status(user: User = Depends(require_perm("manage_tidy")), s: AsyncSession = Depends(get_session, scope="function")):
    """Live background progress of GPU vocal/Whisper analysis, moods, and BPM/Key extraction."""
    return await audio_status.snapshot(s)


@router.get("/waiting", response_model=list[WaitingOut])
async def waiting(q: str | None = Query(None, min_length=2, max_length=160), user: User = Depends(require_perm("manage_tidy")),
                  s: AsyncSession = Depends(get_session, scope="function")):
    return await page.waiting(s, q)


@router.get("/album-evidence", response_model=list[AlbumEvidenceOut])
async def album_evidence(q: str = Query(min_length=2, max_length=160), user: User = Depends(require_perm("manage_tidy")),
                         s: AsyncSession = Depends(get_session, scope="function")):
    return await page.album_evidence(s, q)


@router.get("/proposals", response_model=list[TidyProposalOut])
async def proposals(tab: Tab | None = None, fix: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(32, ge=1, le=100),
                    focus: int | None = None, user: User = Depends(current_user),
                    s: AsyncSession = Depends(get_session, scope="function")):
    if tab != "imports" and not has_perm(user, "manage_tidy"):
        raise HTTPException(403, "Доступно только модераторам и администратору")
    return await page.proposals(s, user, tab=tab, fix=fix, offset=offset, limit=limit, focus=focus)


@router.get("/marks", response_model=list[TidyProposalOut])
async def marks(user: User = Depends(current_user), s: AsyncSession = Depends(get_session, scope="function")):
    """Everything that waits for an answer, of every section: the pages mark what it is about (a track's row, an
    album's or an artist's name, the lines of a text) and lead from the mark to it."""
    if not has_perm(user, "manage_tidy"):
        return []
    return await page.marks(s, user)


@router.get("/journal", response_model=list[TidyProposalOut])
async def journal(tab: Tab | None = None, before: int | None = None, limit: int = Query(50, ge=1, le=200),
                  applied: bool = False,
                  user: User = Depends(require_perm("manage_tidy")), s: AsyncSession = Depends(get_session, scope="function")):
    """What was decided — accepted, rejected, taken back — the latest decided first; `before`: the page after that
    proposal."""
    return await page.journal(s, user, tab=tab, before=before, limit=limit, applied=applied)


async def _decide(s: AsyncSession, user: User, proposal_id: int, what: str,
                  skip: frozenset[str] = frozenset()) -> TidyProposalOut:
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
                after = outcome.After(rewrite=set())
        elif what == "project":
            await kinds.project(s, user, p)
        elif what == "reopen":
            await kinds.reopen(s, p)
        elif what == "review":
            after = await kinds.review(s, user, p)
        else:
            after = await kinds.revert(s, user, p)
    except outcome.Changed as e:
        await s.commit()  # a proposal whose subject changed is gone: so it is for the next asking too
        bus.broadcast("tidy", {"kind": "decided"})
        raise HTTPException(409, str(e)) from e
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await request(s, answers.recordings_changed(p))
    (out,) = await shown.shown(s, user, [p])
    await answers.done(s, user, after)
    return out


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
async def accept_sure(body: AcceptSureIn, user: User = Depends(require_perm("manage_tidy")),
                      s: AsyncSession = Depends(get_session, scope="function")):
    """Accept every sure proposal of the tab (of its fix, if one is told); one that cannot be done (changed since, somebody else's file) is
    left, and the others go on."""
    return await answers.accept_sure(s, user, body.tab, body.fix)


@router.get("/trust", response_model=TidyTrustOut)
async def get_trust(user: User = Depends(require_perm("manage_tidy")), s: AsyncSession = Depends(get_session, scope="function")):
    """«Доверие»: what is done by itself, asked about, or not looked for — by area."""

    level = await autopilot.trust(s)
    return TidyTrustOut(areas=[TidyAreaOut(id=area, title=title, level=level.levels[area])
                               for area, (title, _) in areas.AREAS.items()],
                        can_edit=user.is_admin)


@router.put("/trust", response_model=TidyTrustOut)
async def put_trust(body: TidyTrustIn, user: User = Depends(admin_user),
                    s: AsyncSession = Depends(get_session, scope="function")):
    try:
        await autopilot.set_trust(s, autopilot.Trust(levels=dict(body.levels)))
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await s.commit()
    bus.broadcast("tidy", {"kind": "trust"})
    return await get_trust(user, s)


@router.get("/runs", response_model=list[TidyRunOut])
async def runs(limit: int = Query(20, ge=1, le=100), user: User = Depends(require_perm("manage_tidy")),
               s: AsyncSession = Depends(get_session, scope="function")):
    """The latest look-throughs, and what each did by itself (still standing) by kind."""
    return await page.runs(s, limit)


@router.post("/runs/{run_id}/revert", response_model=TidyRunRevertOut)
async def revert_run(run_id: int, user: User = Depends(admin_user), s: AsyncSession = Depends(get_session, scope="function")):
    """Take back all a look-through did by itself."""

    back, failed, after = await autopilot.revert_run(s, user, run_id)
    await answers.done(s, user, after)
    return TidyRunRevertOut(reverted=back, failed=failed)


@router.post("/scan", response_model=TidyOverviewOut)
async def start_scan(user: User = Depends(admin_user), s: AsyncSession = Depends(get_session, scope="function")):
    """«Проверить сейчас»: a look-through is queued (unless one is under way)."""
    await scan.request(s)
    await s.commit()
    notify()
    return await overview(user, s)
