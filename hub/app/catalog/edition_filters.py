"""Compilation, DJ-mix, live-album, remix-album, and speed-single guards for catalog release editions."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

from app.catalog.models import CatalogAlbum
from app.matching import versions
from app.matching.normalize import clean_isrc, normalize_artist, normalize_title, version_kind
from app.matching.score import artist_sim
from app.models.base import utcnow

_COMPILATION_TITLE_RE = re.compile(
    r"(?:\b(?:greatest\s+hits|best\s+of|the\s+best|very\s+best|essential(?:s)?|anthology|retrospective"
    r"|singles\s+collection|studio\s+album\s+collection|complete\s+studio\s+albums|collected\s+works"
    r"|treasure\s+box|box\s+set|compilation|rarities|b-?sides"
    r"|mini\s*mix|megamix|continuous\s+mix|dj\s+mix|mixed\s+by|selected\s+by|classics\s+selected"
    r"|in\s+the\s+mix|yearmix|platinum\s+(?:hits|collection))\b"
    r"|(?:^|[\s(\[—–-])(?:the\s+collection|(?:ultimate|complete|platinum|gold|classic)\s+collection)(?:$|[\s)\]—–-])"
    r"|(?:^|[\s(\[—–-])(?:лучшее|лучшие\s+(?:песни|хиты)|главные\s+песни|избранное|сборник|антология"
    r"|золотая\s+коллекция|легенды\s+русского|все\s+хиты|золотые\s+хиты)(?:$|[\s)\]—–-])"
    r"|\b\d+\s+лет\s+(?:на\s+волне|вместе|лучшее)\b"
    r"|\bpart\s+\S+\s*\+\s*\S+.*\(\d{4}\)\s*\(\d{4}\))",
    re.I,
)
_INTERLUDE_STEMS = frozenset({"intro", "outro", "interlude", "skit", "интро", "аутро", "скит", "интерлюдия"})
_VARIOUS_ARTIST_RE = re.compile(r"^(?:various(?:\s+artists)?|va|сборник|разные\s+исполнители)$", re.I)

_LIVE_ALBUM_TITLE_RE = re.compile(
    r"(?:\blive\s+(?:at|in|from|on)\b"
    r"|\blive\s+(?:19|20)\d\d\b"
    r"|\blive\s+\d{1,2}[./]\d{1,2}\b"
    r"|\baudiotree\s+live\b"
    r"|\blive\s+sessions?\b"
    r"|\b(?:world|anniversary|farewell|final|arena|stadium)\s+tour\b"
    r"|\btour\s+(?:19|20)\d\d\b"
    r"|\bauthorized\s+bootleg\b"
    r"|\b(?:mtv\s+)?unplugged\b"
    r"|\btiny\s+desk\b"
    r"|\bin\s+concert\b"
    r"|\bbbc\s+(?:sessions?|live|in\s+concert)\b"
    r"|\bvs\.?\s+[^()\[\]]*\b(?:orkest|orchestra|symphony|philharmonic)\b"
    r"|(?:[\(\[\-–—]\s*live(?:\s+[^()\[\]]*)?[\)\]]?\s*$)"
    r"|(?:^|[\s(\[—–-])(?:концерт|живой\s+звук|лайв)(?:$|[\s)\]—–-]))",
    re.I,
)

_REMIX_ALBUM_TITLE_RE = re.compile(
    r"(?:\b(?:the\s+remixes|remixes|remixed|reworks|remix\s+album|remix\s+ep|club\s+mixes|dub\s+mixes)\b"
    r"|(?:^|[\s(\[—–-])ремиксы(?:$|[\s)\]—–-]))",
    re.I,
)


def isrc_recording_year(code: str | None, *, ref_year: int | None = None) -> int | None:
    """Extract 4-digit recording year from `ISRC[5:7]` (`YY`), disambiguated against `ref_year` / current year."""
    cleaned = clean_isrc(code)
    if not cleaned:
        return None
    yy = int(cleaned[5:7])
    now_year = utcnow().year
    pivot = (now_year + 1) % 100
    year = 2000 + yy if yy <= pivot else 1900 + yy
    if ref_year and 1950 <= ref_year <= now_year + 1 and year > ref_year + 2 and year >= 2000:
        earlier = year - 100
        if 1950 <= earlier <= ref_year + 2:
            year = earlier
    return year if 1950 <= year <= now_year + 1 else None


def album_effective_year(album: CatalogAlbum) -> int | None:
    """Earliest reliable release year of an album, accounting for modern remasters carrying older original ISRCs."""
    stated = album.release_date.year if album.release_date else album.year
    if stated is not None and not (1950 <= stated <= utcnow().year + 1):
        stated = None
    tracks = album.tracks or []
    isrc_years = [
        yr for t in tracks
        if (yr := isrc_recording_year(t.isrc, ref_year=stated)) is not None
    ]
    if len(isrc_years) >= 3:
        ordered = sorted(isrc_years)
        median_yr = ordered[len(ordered) // 2]
        if stated is None or median_yr < stated - 1:
            return median_yr
    return stated


def is_compilation_or_mix_album(album: CatalogAlbum) -> bool:
    """True when `album` is a compilation, anthology, greatest-hits package, box set, or DJ mix."""
    if album.record_type in ("compile", "compilation"):
        return True
    if _VARIOUS_ARTIST_RE.match((album.artist or "").strip()):
        return True
    if _COMPILATION_TITLE_RE.search(album.title or ""):
        return True
    tracks = album.tracks or []
    base_tracks = [t for t in tracks if not t.album_bonus]
    has_expanded = versions.expanded(album.title) or any(
        versions.expanded(alt) for alt in (album.alternate_titles or ())
    )
    if len(base_tracks) >= 8:
        stated = album.release_date.year if album.release_date else album.year
        years = [
            yr for t in base_tracks
            if (yr := isrc_recording_year(t.isrc, ref_year=stated)) is not None
        ]
        if len(years) >= 6 and len(set(years)) >= 4 and (max(years) - min(years)) >= 7:
            counts = Counter(years)
            best_two_year = max(counts[y] + counts[y + 1] for y in counts)
            if best_two_year / len(years) < 0.55:
                return True
    if len(base_tracks) >= 12 and not has_expanded and not is_remix_album(album):
        stems = [
            (stem, nt.featured)
            for t in base_tracks
            if (nt := normalize_title(t.title)).text
            and nt.version is None
            and (stem := nt.latin or nt.text) not in _INTERLUDE_STEMS
        ]
        if len(stems) >= 10:
            stem_counts = Counter(stems)
            repeated = sum(c - 1 for c in stem_counts.values() if c >= 2)
            if repeated >= 3:
                return True
    return False


def _track_is_live(title: str) -> bool:
    nt = normalize_title(title)
    if version_kind(nt.version) == "live":
        return True
    _, v_label = versions.track_version(title)
    return version_kind(v_label) == "live"


def is_live_album(album: CatalogAlbum) -> bool:
    """True when an LP is a live/concert/orchestral-live album rather than a studio LP."""
    if _LIVE_ALBUM_TITLE_RE.search(album.title or ""):
        return True
    tracks = album.tracks or []
    if len(tracks) >= 4:
        live_n = sum(1 for t in tracks if _track_is_live(t.title))
        if live_n * 5 >= len(tracks) * 3:
            return True
    return False


def is_live_release_or_single(release: CatalogAlbum) -> bool:
    """True when a single, EP, or album is a live recording."""
    if is_live_album(release):
        return True
    tracks = release.tracks or []
    return bool(tracks) and all(_track_is_live(t.title) for t in tracks)


def is_remix_album(album: CatalogAlbum) -> bool:
    """True when an album is a dedicated remix/rework LP (`(The Remixes)`, `(REMIXED)`, `Reworks`)."""
    if _REMIX_ALBUM_TITLE_RE.search(album.title or ""):
        return True
    tracks = album.tracks or []
    if len(tracks) >= 4:
        remix_n = sum(1 for t in tracks if version_kind(normalize_title(t.title).version) == "remix")
        if remix_n * 10 >= len(tracks) * 7:
            return True
    return False


def has_matching_live_album(single: CatalogAlbum, all_albums: Iterable[CatalogAlbum]) -> bool:
    """True when the artist has a separate live LP containing any of `single`'s live recordings or song stems."""
    s_tracks = single.tracks or []
    if not s_tracks:
        return False
    s_refs = {t.ref for t in s_tracks if t.ref}
    s_isrcs = {code for t in s_tracks if (code := clean_isrc(t.isrc))}
    s_stems = {nt.latin or nt.text for t in s_tracks if (nt := normalize_title(t.title)).text}
    for lp in all_albums:
        if (
            lp.record_type != "album"
            or lp.ref == single.ref
            or not is_live_album(lp)
            or is_compilation_or_mix_album(lp)
        ):
            continue
        for tr in lp.tracks or []:
            if tr.ref and tr.ref in s_refs:
                return True
            if (code := clean_isrc(tr.isrc)) and code in s_isrcs:
                return True
            nt = normalize_title(tr.title)
            stem = nt.latin or nt.text
            if stem and stem in s_stems:
                return True
    return False


def valid_speed_single_pair(
    target: CatalogAlbum,
    source: CatalogAlbum,
    source_kind: str,
) -> tuple[bool, bool]:
    """Validate `(is_valid_pair, is_duration_confirmed)` for a 1-track original + sped-up/slowed single pair."""
    if artist_sim(normalize_artist(target.artist), normalize_artist(source.artist)) < 0.85:
        return False, False
    left = (target.tracks or [None])[0]
    right = (source.tracks or [None])[0]
    if left is None or right is None:
        return False, False
    d_orig, d_speed = left.duration_s, right.duration_s
    if d_orig and d_speed and d_orig > 0 and d_speed > 0:
        if source_kind == "sped up":
            if d_speed > d_orig + 2:
                return False, False
            return True, d_speed <= d_orig
        if source_kind == "slowed":
            if d_speed < d_orig - 2:
                return False, False
            return True, d_speed >= d_orig
    return True, False
