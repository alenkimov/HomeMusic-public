"""Shared lyrics query and result types used by all lyrics providers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.identity.recordings import SAME_RECORDING_S, Recording, version_of
from app.lyrics import parse
from app.matching.normalize import version_kind
from app.models.lyrics import LyricsKind

UA = "HomeMusicHub/0.1 (self-hosted music server; https://github.com/justman-1/HomeMusic-public)"
DURATION_TOLERANCE_S = SAME_RECORDING_S
ISRC_TOLERANCE_S = 5  # an ISRC names the recording: the length only guards against a wrong record


@dataclass
class Query:
    artist: str  # the main artist
    title: str
    album: str | None = None
    duration_s: int | None = None
    path: Path | None = None  # the file in the library
    isrc: str | None = None  # the recording's code: a source that knows it needs no guessing by names
    version: str | None = None
    explicit: bool | None = None
    spotify_id: str | None = None
    yandex_id: str | None = None

    def recording(self) -> Recording:
        return Recording(self.title, (self.artist,), version=self.version, explicit=self.explicit, duration=self.duration_s)

    def versioned(self) -> bool:
        return bool(self.version or version_kind(version_of(self.recording())))


@dataclass
class Found:
    source: str
    lines: list[parse.Line] | None = None
    plain: str | None = None
    instrumental: bool = False  # the source says the track has no words at all (then there is no text)
    variant_id: int | None = None

    @property
    def kind(self) -> LyricsKind:
        return parse.kind_of(self.lines, self.plain)


def make_found(source: str, *, lines: list[parse.Line] | None = None, plain: str | None = None) -> Found | None:
    if parse.is_instrumental(lines, plain):
        return Found(source, instrumental=True)
    if lines:
        return Found(source, lines=lines)
    if (plain or "").strip():
        return Found(source, plain=plain)
    return None


def from_text(source: str, text: str | None) -> Found | None:
    text = (text or "").strip()
    if not text:
        return None
    if parse.has_timestamps(text):
        lines = parse.parse_lrc(text)
        if lines:
            return make_found(source, lines=lines)
    return make_found(source, plain=text)
