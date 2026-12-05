"""The Hub's own: the job queue, its settings, the messages between its two processes, the backups."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_pick", "status", "run_after"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(64))
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued/running/done/failed
    # higher first; imports run below 0 (`queue.PRIORITY_IMPORT`) and never take every worker
    priority: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    run_after: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    locked_by: Mapped[str | None] = mapped_column(String(64))
    locked_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class BackupFile(Base):
    """A file of the library kept in the backups on Google Drive (app/backup): an uploaded track (`upload:<file
    uid>`) or an album's cover set by hand (`cover:<album uid>`). `stamp` — what it was when sent (size and time):
    changed, it is sent again. `gone_at` — no longer in the library; kept as long as the trash keeps things, so that
    an older copy of the database still finds it."""

    __tablename__ = "backup_files"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    drive_id: Mapped[str] = mapped_column(String(128))
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    stamp: Mapped[str] = mapped_column(String(64))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    gone_at: Mapped[datetime | None] = mapped_column(DateTime)


class AppSetting(Base):
    """A setting of the whole server that the admin changes in the app (the order of lyrics sources)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class RelayMessage(Base):
    """A message too long for a NOTIFY, waiting for the other Hub process (`app.relay`, which reads and prunes it in
    SQL by the server's clock: hence the one time kept with its zone)."""

    __tablename__ = "relay_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
