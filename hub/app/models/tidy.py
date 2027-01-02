"""«Наведение порядка»: its runs, its proposals, what it asked."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    column,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow

TidyKind = Literal["title", "cyrillic", "version", "double", "listen", "artist", "twin", "profile", "vtail", "lyrics",
                   "uncensor", "import_match", "album_edition", "wrong_file", "wrong_lyrics", "censored_audio",
                   "truncated_audio"]  # `tidy.kinds.KINDS`


TidySection = Literal["names", "twins", "versions", "artists", "albums", "lyrics", "imports", "files"]  # `tidy.kinds.SECTIONS`


TidySubjectType = Literal["track", "album", "artist", "release"]


TidyState = Literal["open", "accepted", "rejected", "reverted"]


class TidyRun(Base):
    """One look-through of «Наведение порядка» (app/tidy/scan.py): when, what it found, what it did by itself
    (`app/tidy/autopilot.py`). What it did is taken back as one (its proposals, `TidyProposal.run_id`)."""

    __tablename__ = "tidy_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    found: Mapped[int] = mapped_column(Integer, default=0)
    done: Mapped[int] = mapped_column(Integer, default=0)


class TidyProposal(Base):
    """A change «Наведение порядка» offers (app/tidy): to put a name right, to join two tracks as versions, two
    artists as one, to drop a file twice there or the lines of a text that are not the song. A sure one is done by
    the look-through itself where «Доверие» lets it (`auto`, `run_id`: which look-through); the rest wait for
    somebody to accept them. An accepted one can be taken back (`undo_json`: what it takes).

    `key` is the question itself — the kind, the subject and what it is and would be: one asked and answered (even
    «нет») is not asked again, and a subject that has changed since is a new question."""

    __tablename__ = "tidy_proposals"
    __table_args__ = (
        Index("ix_tidy_proposals_open", "section", "state"),
        Index("ix_tidy_proposals_open_kind", "kind", "subject_id", postgresql_where=column("state") == "open"),
        Index(
            "ix_tidy_proposals_open_sure", "kind", "id",
            postgresql_where=(column("state") == "open") & column("sure").is_(True) & column("user_id").is_(None),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(128), unique=True)
    kind: Mapped[TidyKind] = mapped_column(String(16))  # app.tidy.kinds
    section: Mapped[TidySection] = mapped_column(String(16))
    subject_type: Mapped[TidySubjectType] = mapped_column(String(8))
    subject_id: Mapped[int] = mapped_column(Integer, index=True)
    was_json: Mapped[dict[str, Any]] = mapped_column(JSONB)  # what the subject is: a proposal holds while it still is
    to_json: Mapped[dict[str, Any]] = mapped_column(JSONB)  # what it would be
    show_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # what a page shows of it
    by: Mapped[str] = mapped_column(String(8))  # rule / ai
    sure: Mapped[bool] = mapped_column(Boolean, default=True)
    why: Mapped[str] = mapped_column(String(300), default="")
    state: Mapped[TidyState] = mapped_column(String(10), default="open")
    undo_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    auto: Mapped[bool] = mapped_column(Boolean, default=False)  # done by the look-through itself, nobody asked
    run_id: Mapped[int | None] = mapped_column(ForeignKey("tidy_runs.id", ondelete="SET NULL"), index=True)
    # whose question it is: one of the library, everybody's (None), or one of a listener's own (a match of their
    # transfer to look over, «import_match»): shown to them alone
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


class TidyAsked(Base):
    """A question the AI of «Наведение порядка» has answered with «nothing to do»: not paid for again. `key` — the
    kind and what was asked, hashed; a subject that changes is a new question."""

    __tablename__ = "tidy_asked"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    task: Mapped[str | None] = mapped_column(String(32), index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TidyAiQueue(Base):
    """Buffered single-item AI questions waiting to be flushed in a cost-efficient batch."""

    __tablename__ = "tidy_ai_queue"
    __table_args__ = (Index("ix_tidy_ai_queue_task_created", "task", "created_at"),)

    asked_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    task: Mapped[str] = mapped_column(String(32))
    subject_type: Mapped[str] = mapped_column(String(16))
    subject_id: Mapped[int] = mapped_column(Integer, index=True)
    question_json: Mapped[dict[str, object]] = mapped_column(JSONB)
    meta_json: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


ReportReason = Literal[
    "bad_file", "censored", "wrong_lyrics", "lyrics_desync", "wrong_meta", "other",
    "wrong_audio", "bad_quality", "bad_lyrics", "bad_meta",
]
ReportStatus = Literal["open", "resolved", "dismissed"]


class TrackReport(Base):
    """A listener's report of a broken file, bad lyrics, karaoke desync, or wrong metadata."""

    __tablename__ = "track_reports"
    __table_args__ = (
        Index("ix_track_reports_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    reason: Mapped[ReportReason] = mapped_column(String(32))
    comment: Mapped[str] = mapped_column(String(300), default="", server_default="")
    status: Mapped[ReportStatus] = mapped_column(String(16), default="open", server_default="open", index=True)
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)
    resolution_note: Mapped[str | None] = mapped_column(String(300))
    context_json: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
