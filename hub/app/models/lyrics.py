"""Lyrics: the texts, their variants and sources, translations."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    and_,
    column,
    func,
    literal_column,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow

LyricsKind = Literal["word", "synced", "plain", "none"]  # timed by the word, by the line, not timed, not found


LyricsReadStatus = Literal["found", "none", "instrumental", "timeout", "error"]  # what a source said when asked


class Lyrics(Base):
    """Selected lyrics and their search projection for the player, tags and Subsonic."""

    __tablename__ = "lyrics"
    __table_args__ = (
        Index("ix_lyrics_search_text_trgm", "search_text", postgresql_using="gin", postgresql_ops={"search_text": "gin_trgm_ops"}),
        Index(
            "ix_lyrics_search_text_tsv",
            func.to_tsvector(
                literal_column("'simple'::regconfig"),
                func.replace(func.lower(column("search_text")), literal_column("'ё'"), literal_column("'е'")),
            ),
            postgresql_using="gin",
            postgresql_where=and_(column("kind") != "none", column("search_text").is_not(None)),
        ),
    )

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    variant_id: Mapped[int | None] = mapped_column(ForeignKey("lyrics_variants.id", ondelete="SET NULL"), index=True)
    kind: Mapped[LyricsKind] = mapped_column(String(8), index=True)
    source: Mapped[str | None] = mapped_column(String(16))  # file/lrclib/netease/ovh
    # [{"t": ms, "text": str, "end"?: ms, "words"?: [{"t": ms, "text": str}]}] — a timed text
    lines_json: Mapped[list[Any] | None] = mapped_column(JSONB)
    plain: Mapped[str | None] = mapped_column(Text)  # a text without timings
    search_text: Mapped[str | None] = mapped_column(Text)  # the whole text, case-folded: the search inside lyrics
    offset_ms: Mapped[int] = mapped_column(Integer, default=0)  # the user's shift of the timings
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)  # chosen by hand: the search leaves it alone
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


LYRICS_SEARCH_TSV = func.to_tsvector(
    literal_column("'simple'::regconfig"),
    func.replace(func.lower(Lyrics.search_text), literal_column("'ё'"), literal_column("'е'")),
)


class LyricsVariant(Base):
    """An immutable source snapshot or a text derived from another snapshot."""

    __tablename__ = "lyrics_variants"
    __table_args__ = (UniqueConstraint("track_id", "source", "digest", name="uq_lyrics_variant_content"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(16))
    kind: Mapped[LyricsKind] = mapped_column(String(8))
    digest: Mapped[str] = mapped_column(String(64))
    lines_json: Mapped[list[Any] | None] = mapped_column(JSONB)
    plain: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("lyrics_variants.id", ondelete="SET NULL"), index=True)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LyricsSourceRead(Base):
    """The latest lookup of a source for the recording's current identifiers."""

    __tablename__ = "lyrics_source_reads"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    query_key: Mapped[str] = mapped_column(String(64))
    variant_id: Mapped[int | None] = mapped_column(ForeignKey("lyrics_variants.id", ondelete="SET NULL"), index=True)
    status: Mapped[LyricsReadStatus] = mapped_column(String(12))
    checked_at: Mapped[datetime] = mapped_column(DateTime)


class LyricsTranslation(Base):
    """A translation keyed by the recording, its exact ordered text, and the target language."""

    __tablename__ = "lyrics_translations"

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    lang: Mapped[str] = mapped_column(String(8), primary_key=True)  # ru/en/...
    source_sig: Mapped[str] = mapped_column(String(40), primary_key=True)
    provider: Mapped[str | None] = mapped_column(String(16))  # llm (legacy: google/mymemory)
    model: Mapped[str | None] = mapped_column(String(120))  # LLM model id that produced this translation (NULL = legacy)
    prompt_ver: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    lines_json: Mapped[list[Any] | None] = mapped_column(JSONB)  # line for line with the text it was made of
    edited_json: Mapped[list[Any] | None] = mapped_column(JSONB)  # the lines a listener corrected by hand
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TrackLyricSignature(Base):
    """Incremental 64-int MinHash + LSH band index for O(1) lyric twin and cross-title cover discovery."""

    __tablename__ = "track_lyric_signatures"
    __table_args__ = (
        Index("ix_track_lyric_signatures_bands", "bands", postgresql_using="gin"),
    )

    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    source_hash: Mapped[str] = mapped_column(String(32))
    word_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    shingle_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    minhash: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), default=list, server_default="{}")
    bands: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
