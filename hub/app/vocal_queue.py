"""Priority ordering and fast windowed censorship extraction for the GPU vocal queue."""

from __future__ import annotations

import re

from sqlalchemy import case, exists, or_, select

from app.lyrics import archive
from app.models.library import Track, TrackFile
from app.models.lyrics import Lyrics
from app.models.playlists import Playlist, PlaylistItem
from app.tidy import profanity

_WORD_RE = re.compile(r"[\w']+", re.UNICODE)


def extract_watch_words(lines: list[str]) -> list[str]:
    """Unique normalized profanity words appearing in `lines`."""
    watched = profanity.all_words()
    found: list[str] = []
    seen: set[str] = set()
    for line in lines:
        for m in _WORD_RE.finditer(line):
            norm = m.group(0).casefold().replace("ё", "е")
            if norm in watched and norm not in seen:
                seen.add(norm)
                found.append(norm)
    return found


def extract_censor_windows(lyr: Lyrics | None, watch: list[str]) -> list[dict[str, object]] | None:
    """When word-level karaoke timestamps already exist (non-manual), return offset-adjusted word stamps
    for watched profanity words so embedder can run BS-RoFormer ONLY on short windows around them."""
    if (
        lyr is None
        or lyr.kind != "word"
        or lyr.source == archive.MANUAL_SOURCE
        or not watch
        or not lyr.lines_json
    ):
        return None
    watch_set = set(watch)
    offset_ms = int(lyr.offset_ms or 0)
    stamps: list[dict[str, object]] = []
    for line in lyr.lines_json:
        if not isinstance(line, dict):
            continue
        words = line.get("words")
        if not isinstance(words, list):
            continue
        for entry in words:
            if not isinstance(entry, dict):
                continue
            raw = str(entry.get("text") or entry.get("w") or "")
            m = _WORD_RE.search(raw)
            w = m.group(0) if m else raw.strip()
            norm = w.casefold().replace("ё", "е")
            if norm not in watch_set:
                continue
            raw_t = entry.get("t")
            if not isinstance(raw_t, (int, float)):
                continue
            t0 = max(0, int(raw_t) + offset_ms)
            raw_end = entry.get("end")
            t1 = int(raw_end) + offset_ms if isinstance(raw_end, (int, float)) else t0 + 300
            if t1 <= t0:
                t1 = t0 + 250
            stamps.append({"t": t0, "end": t1, "text": w})
    return stamps or None


def queue_order():
    """Automatic GPU vocal queue priority (no user toggles needed):
    0: Manual lyrics edits (always first)
    1: Plain lyrics (no timings)
    2: Missing lyrics (Whisper transcription or instrumental detection)
    3: Line-synced lyrics (upgrade to word-level karaoke + timing/truncation fix)
    4: Explicit tracks with existing word-level karaoke (fast windowed censorship check)
    5: Tail audit of remaining word-level karaoke tracks
    Within each tier: liked tracks first, then newest files."""
    is_liked = exists(
        select(PlaylistItem.id)
        .join(Playlist, Playlist.id == PlaylistItem.playlist_id)
        .where(PlaylistItem.track_id == Track.id, Playlist.kind == "liked")
    )
    tier = case(
        (Lyrics.source == archive.MANUAL_SOURCE, 0),
        (Lyrics.kind == "plain", 1),
        (or_(Lyrics.track_id.is_(None), Lyrics.kind == "none"), 2),
        (Lyrics.kind == "synced", 3),
        (Track.explicit.is_(True), 4),
        else_=5,
    )
    return (tier.asc(), is_liked.desc(), TrackFile.id.desc())
