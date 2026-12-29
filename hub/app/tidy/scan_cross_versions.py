"""Cross-artist version discovery for «Наведение порядка».

Finds covers, fan remixes, sped-up/slowed edits, and bootlegs uploaded under a different artist name
(e.g. `neverbadagain — A New Kind Of Love (Hoodtrap)` vs `Frou Frou — A New Kind Of Love (Demo)`)
using three objective signals rather than fragile title-length heuristics:

1. Lyrics / Whisper vocal transcript similarity (`containment` catches sampled choruses in remixes,
   and full-library lyric twin pairs even catch renamed covers/remixes).
2. `MuQ-MuLan` audio vector cosine similarity for same-title tracks without lyrics (e.g. instrumentals).
3. Nightly AI verification (`cross_version`) for grey/unfetched tracks that share a title and carry an
   explicit derivative tag (`Remix`, `Hoodtrap`, `Breakcore`, `Slowed`, `Sped Up`, `Cover`…).

Audio/AI cross-artist proposals remain `sure=False` for human confirmation; only same-title pairs
corroborated on both sides by full curated human lyrics (`is_sure_lyric_cross_version`) emit `sure=True`
for reversible `SongTrack` autopilot linking.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import edition_filters
from app.library.versions import manually_separated
from app.lyrics import similarity
from app.matching.normalize import has_cyrillic, normalize_artist, version_kind
from app.mixes import embedder
from app.models.library import Album, SongTrack, Track, TrackFile
from app.models.lyrics import Lyrics
from app.models.tidy import TidyProposal
from app.tidy import ai, ai_queue, kind_lyrics, kinds, rules
from app.tidy.scan_subjects import albums_of, track_artists, track_show, with_open_proposal

log = logging.getLogger(__name__)

DERIVATIVE_KINDS = frozenset({
    "remix", "slowed", "sped up", "cover", "8d", "bass boosted", "karaoke", "instrumental",
})
_AI_DERIVATIVE_KINDS = frozenset({"remix", "slowed", "sped up", "cover", "8d", "bass boosted"})
_STYLE_REMIX_WORDS = frozenset({
    "remix", "mix", "edit", "version", "flip", "bootleg", "rework", "vip", "dub", "club", "radio",
    "extended", "original", "official", "classic", "sad", "slowed", "sped", "up", "super", "ultra",
    "acoustic", "piano", "vocal", "instrumental", "acapella", "live", "demo", "drill", "hoodtrap",
    "breakcore", "jersey", "phonk", "hardstyle", "nightcore", "bass", "boosted", "8d", "dfm", "cover",
    "reverb", "the", "a", "an", "and", "of", "in", "by", "feat", "ft", "x",
})
_REMIXER_PREFIX_RE = re.compile(r"^(.+?)\s+(?:remix|rework|flip|bootleg|edit|mix)\b", re.I)
_REMASTER_YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-2]\d)\b")
SAME_TITLE_MIN_WORDS = 12
SAME_TITLE_MIN_SHINGLES = 8
SAME_TITLE_CONTAINMENT = 0.55
SAME_TITLE_JACCARD = 0.45
SURE_LYRIC_MIN_WORDS = 25
SURE_LYRIC_MIN_SHINGLES = 15
SURE_LYRIC_CONTAINMENT = 0.85
SURE_LYRIC_JACCARD = 0.70
SURE_DERIV_CONTAINMENT = 0.78
SURE_DERIV_JACCARD = 0.65
_EMBEDDER_COOLDOWN_S = 60.0
_embedder_down_until: float = 0.0
CROSS_TITLE_CONTAINMENT = 0.78
CROSS_TITLE_JACCARD = 0.55
MUQ_COS_MIN = 0.80
MUQ_COS_PLAIN_MIN = 0.90  # tighter threshold when neither track carries a derivative tag
MUQ_VETO_MAX = 0.72  # audio below this proves different songs -> never escalate to text-only LLM

_TRIBUTE_ARTIST_RE = re.compile(
    r"\b(?:karaoke|instrumental|tribute|cover|nightcore|sped\s*up|slowed|8-?bit|lullaby|piano\s+version"
    r"|backing\s+track|minus|remix(?:es)?|bootleg|studio\s+allstars)\b|караоке|минус(?:овка)?|кавер",
    re.I,
)
_COVER_ALBUM_RE = re.compile(
    r"\b(?:cover\s+sessions?|covers\s+vol|tribute\s+to|karaoke|originally\s+performed\s+by"
    r"|made\s+famous\s+by|in\s+the\s+style\s+of|lullaby\s+renditions?)\b|кавер\w*|трибьют|караоке",
    re.I,
)
_OWN_CUT_REMIX_RE = re.compile(
    r"\b(?:extended\s+mix|radio\s+(?:mix|edit)|club\s+mix|original\s+mix|dub\s+mix|dub\b|vip(?:\s+mix)?|instrumental\s+mix)\b",
    re.I,
)
_TITLE_STOPWORDS = frozenset({
    "a", "an", "the", "of", "in", "on", "at", "to", "for", "by", "with", "from", "up", "out", "off", "over",
    "and", "or", "but", "is", "are", "was", "were", "be", "am", "im", "ive", "id", "ill", "you", "your",
    "me", "my", "mine", "we", "our", "us", "he", "him", "his", "she", "her", "it", "its", "they", "them",
    "who", "what", "why", "how", "when", "where", "dont", "cant", "wont", "not", "no", "so", "all", "just",
    "и", "в", "во", "на", "с", "со", "к", "ко", "по", "за", "из", "от", "до", "о", "об", "у", "не", "ни",
    "я", "ты", "он", "она", "мы", "вы", "они", "мой", "моя", "мое", "мои", "твой", "твоя", "это", "как", "что",
})

# Generic single-word titles that collide constantly across unrelated songs -> never send to text-only AI.
_GENERIC_AI_TITLES = frozenset({
    "stay", "home", "alone", "memories", "mine", "love", "time", "run", "away", "dreams", "dream", "night",
    "light", "fire", "rain", "fall", "fade", "lost", "gone", "back", "high", "low", "free", "real", "numb",
    "hurt", "pain", "cold", "dark", "blue", "red", "gold", "angel", "ghost", "devil", "demon", "intro",
    "outro", "interlude", "untitled", "forever", "never", "always", "again", "sorry", "goodbye", "hello",
    "believe", "breathe", "broken", "change", "closer", "crazy", "cry", "dance", "escape", "eyes", "feel",
    "fly", "forget", "heart", "heaven", "hell", "hero", "hold on", "hope", "inside", "kiss", "life", "live",
    "lonely", "magic", "mirror", "missing", "money", "moon", "more", "music", "nothing", "now", "ocean",
    "one", "only", "open", "over", "paradise", "peace", "perfect", "play", "please", "poison", "power",
    "promise", "quiet", "ready", "remember", "ride", "rise", "river", "rock", "rose", "runaway", "sad",
    "safe", "save me", "scream", "secret", "shadow", "shadows", "shine", "silence", "silent", "sky", "sleep",
    "smile", "smoke", "snow", "soul", "sound", "space", "star", "stars", "still", "stop", "storm", "story",
    "summer", "sun", "sunrise", "sunset", "sweet", "tears", "today", "together", "tomorrow", "tonight",
    "touch", "trouble", "true", "trust", "truth", "waiting", "wake up", "walk", "war", "water", "waves",
    "way", "why", "wild", "wind", "wings", "winter", "wish", "without you", "world", "you", "young",
    "dom", "noch", "son", "bol", "lyubov", "vremya", "dozhd", "svet", "ogon", "zima", "leto", "vesna", "osen",
})


def is_derivative(title: str | None) -> bool:
    """True when the title carries an explicit derivative version tag (remix, slowed, sped up, cover…)."""
    v = rules.version_of(title)
    if v is None:
        return False
    return version_kind(v.label) in DERIVATIVE_KINDS


def _is_tribute_artist(artist: str | None) -> bool:
    return bool(artist and _TRIBUTE_ARTIST_RE.search(artist))


def _is_cover_context(track: Track) -> bool:
    return _is_tribute_artist(track.artist) or bool(track.album and _COVER_ALBUM_RE.search(track.album))


def _effective_track_year(track: Track) -> int:
    stated = track.year if (track.year and 1900 <= track.year <= 2100) else None
    isrc_yr = edition_filters.isrc_recording_year(track.isrc, ref_year=stated)
    remaster_yr: int | None = None
    v = rules.version_of(track.title)
    if v is not None and version_kind(v.label) == "remaster":
        if m := _REMASTER_YEAR_RE.search(v.label):
            remaster_yr = int(m.group(1))
    candidates = [y for y in (stated, isrc_yr, remaster_yr) if y is not None]
    return min(candidates) if candidates else 9999


def _named_as_remixer(track: Track, peers: list[Track]) -> bool:
    """True when `track`'s artist name appears inside a derivative version tag of `track` itself
    (e.g. `Dazegxd` in `... (Dazegxd Remix)` or `Astrophysics` in `... (Astrophysics Cover)`)."""
    artist_lat = normalize_artist(track.artist).latin
    if len(artist_lat) < 3:
        return False
    for peer in peers:
        if peer.id != track.id:
            continue
        v = rules.version_of(peer.title)
        if v is None or version_kind(v.label) not in DERIVATIVE_KINDS:
            continue
        label_lat = normalize_artist(v.label).latin
        if artist_lat in label_lat:
            return True
    return False


def _spotify_plays(track: Track) -> int:
    raw = (track.catalog or {}).get("spotify_plays")
    return raw if isinstance(raw, int) and raw > 0 else 0


def _has_third_party_remixer(track: Track, base: Track) -> bool:
    """True when `track` is an official remix of `track.artist`'s own song by a third party
    (e.g. `The Weeknd - After Hours (The Blaze Remix)` vs unrelated `Plum Shed - AFTER HOURS`)."""
    v = rules.version_of(track.title)
    if v is None:
        return False
    m = _REMIXER_PREFIX_RE.match(v.label.strip())
    if not m:
        return False
    prefix_words = [w for w in re.findall(r"[a-zа-яё0-9]+", m.group(1).casefold()) if w not in _STYLE_REMIX_WORDS]
    if not prefix_words:
        return False
    remixer_lat = normalize_artist(m.group(1)).latin
    t_art_lat = normalize_artist(track.artist).latin
    b_art_lat = normalize_artist(base.artist).latin
    if len(b_art_lat) >= 3 and (b_art_lat in normalize_artist(track.title).latin or b_art_lat in t_art_lat):
        return False
    if len(remixer_lat) >= 3 and len(t_art_lat) >= 3 and (remixer_lat in t_art_lat or t_art_lat in remixer_lat):
        return False
    return True


def eligible_for_text_ai(base: Track, track: Track, key: str) -> bool:
    """Strict gate before sending a lyric-less, vector-less cross-artist pair to text-only LLM."""
    if not key or len(key) < 4 or key in _GENERIC_AI_TITLES:
        return False
    if has_cyrillic(base.title) != has_cyrillic(track.title):
        return False
    v = rules.version_of(track.title)
    if v is None:
        return False
    vkind = version_kind(v.label)
    if vkind not in _AI_DERIVATIVE_KINDS and not (_is_tribute_artist(track.artist) and vkind in DERIVATIVE_KINDS):
        return False
    if base.duration_s and track.duration_s and base.duration_s > 0 and track.duration_s > 0:
        if vkind == "sped up" and track.duration_s > base.duration_s + 2:
            return False
        if vkind == "slowed" and track.duration_s < base.duration_s - 2:
            return False
    if _has_third_party_remixer(track, base):
        return False
    if _is_cover_context(track):
        return True
    b_art = normalize_artist(base.artist).latin
    if len(b_art) >= 3 and (b_art in normalize_artist(track.title).latin or b_art in normalize_artist(track.artist).latin):
        return True
    if _OWN_CUT_REMIX_RE.search(v.label):
        return False
    words = key.split()
    if len(words) < 3:
        return False
    content_words = [w for w in words if len(w) >= 3 and w not in _TITLE_STOPWORDS]
    if len(content_words) < 2:
        return False
    return _spotify_plays(base) >= 1_000_000 or bool(base.isrc)


def has_proven_anchor(base: Track, track: Track) -> bool:
    """True only when `base` is unambiguously proven to be the original and `track` the cover/derivative
    (so stamping `preferred_track_id=base.id` and `label='Кавер'` will not invert real originals vs cover bands)."""
    if _is_cover_context(base) or is_derivative(base.title) or rules.version_of(base.title) is not None:
        return False
    if _is_cover_context(track):
        return True
    bp, tp = _spotify_plays(base), _spotify_plays(track)
    if bp >= 50_000 and bp >= 3 * max(tp, 1):
        return True
    yb, yt = _effective_track_year(base), _effective_track_year(track)
    if yb < 9999 and yt < 9999 and yb <= yt - 5 and ((bp > tp and bp >= 5_000) or (bp >= 10_000 and tp == 0)):
        return True
    b_art = normalize_artist(base.artist).latin
    if len(b_art) >= 3 and b_art in normalize_artist(track.title).latin:
        return True
    return False


def own_version_label(track: Track) -> str | None:
    """Version label stated by the track's own title (`Remix`, `Slowed`, `Single Mix`…), or None (never invents `Кавер`)."""
    v = rules.version_of(track.title)
    return v.label[:64] if v is not None else None


def is_sure_lyric_cross_version(
    base: Track,
    track: Track,
    key: str,
    *,
    cont: float,
    jac: float,
    tok_count: int,
    shingle_count: int,
    both_curated_lyrics: bool,
) -> bool:
    """True when a cross-artist same-title pair is objectively verified as the same song by full curated lyrics
    on both tracks (safe for reversible `SongTrack` autopilot; links neutrally when `has_proven_anchor` is False)."""
    if not both_curated_lyrics or len(key) < 4:
        return False
    if tok_count < SURE_LYRIC_MIN_WORDS or shingle_count < SURE_LYRIC_MIN_SHINGLES:
        return False
    is_deriv_or_tribute = (
        _is_tribute_artist(track.artist)
        or _is_tribute_artist(base.artist)
        or is_derivative(track.title)
        or is_derivative(base.title)
    )
    if key in _GENERIC_AI_TITLES and not is_deriv_or_tribute:
        return cont >= 0.92 and jac >= 0.80
    shared_shingles = round(cont * shingle_count)
    if is_deriv_or_tribute and cont >= 0.75 and shared_shingles >= 14:
        return True
    if cont >= 0.78 and shared_shingles >= 18:
        return True
    if cont >= SURE_LYRIC_CONTAINMENT and jac >= SURE_LYRIC_JACCARD:
        return True
    if cont >= SURE_DERIV_CONTAINMENT and jac >= SURE_DERIV_JACCARD and is_deriv_or_tribute:
        return True
    return False


def _anchor_key(t: Track, peers: list[Track], songs: dict[int, int], with_file: set[int]) -> tuple[object, ...]:
    year = _effective_track_year(t)
    plays = _spotify_plays(t)
    obscure_vs_hit = any(
        _spotify_plays(p) >= 500_000
        and _spotify_plays(p) >= 10 * max(plays, 1)
        and not _is_cover_context(p)
        for p in peers
        if p.id != t.id
    )
    v = rules.version_of(t.title)
    non_studio_ver = v is not None and version_kind(v.label) not in ("remaster", "edit")
    return (
        _is_cover_context(t),
        _named_as_remixer(t, peers),
        obscure_vs_hit,
        is_derivative(t.title),
        -plays,
        year,
        non_studio_ver,
        t.id not in with_file,
        t.id not in songs,
        t.id,
    )


def choose_anchor(cands: list[Track], songs: dict[int, int], with_file: set[int]) -> Track:
    """Pick the best canonical anchor track in a version group (original before tribute/karaoke/remix, popular/earlier first)."""
    return min(cands, key=lambda t: _anchor_key(t, cands, songs, with_file))


def _cross_label(track: Track) -> str:
    v = rules.version_of(track.title)
    if v is not None:
        return v.label[:64]
    return "Кавер"


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return dot / (na * nb)


def _version_show(t: Track, of: Track, label: str, albums: dict[int, Album]) -> dict[str, object]:
    return track_show(t, albums, title=t.title, of_title=of.title, of_artist=of.artist, label=label)


async def _fetch_vectors(nd_ids: set[str]) -> dict[str, list[float]]:
    global _embedder_down_until
    if not nd_ids or not embedder.configured():
        return {}
    now = time.monotonic()
    if now < _embedder_down_until:
        return {}
    keys = [embedder.song_key(nd) for nd in sorted(nd_ids)]
    try:
        async with embedder.EmbedderClient() as client:
            return await client.vectors(keys)
    except embedder.EmbedderDown as exc:
        _embedder_down_until = now + _EMBEDDER_COOLDOWN_S
        log.debug("cross_versions: embedder unavailable for vector check (%s)", exc)
        return {}


async def find(
    s: AsyncSession,
    budget: ai.Budget | None,
    track_id: int | None = None,
    *,
    lyric_pairs: list[tuple[int, int, float]] | None = None,
    defer_ai: bool = False,
) -> int:
    """Find cross-artist version candidates (covers, fan remixes, bootlegs) and offer them for review.

    Uses the BTREE index `tracks.song_key` to touch only colliding title groups (O(1) on single-track events),
    checks full `TrackArtist` credit sets so collaborations are not treated as cross-artist covers, applies a hard
    MuQ audio veto (`cos < MUQ_VETO_MAX`) before text LLM escalation, and uses incremental MinHash-LSH for
    cross-title lyric covers.
    """
    tracks: dict[int, Track] = {}
    if track_id is not None:
        seed = await s.get(Track, track_id)
        if seed is None:
            return 0
        focus_key = seed.song_key or rules.song_key(seed.title)
        if focus_key:
            for t in await s.scalars(select(Track).where(Track.song_key == focus_key)):
                tracks[t.id] = t
        tracks.setdefault(seed.id, seed)
    else:
        shared_keys = (
            select(Track.song_key)
            .where(Track.song_key != "")
            .group_by(Track.song_key)
            .having(func.count(Track.id) >= 2)
            .subquery()
        )
        last_id = 0
        while True:
            chunk = list(await s.scalars(
                select(Track)
                .join(shared_keys, Track.song_key == shared_keys.c.song_key)
                .where(Track.id > last_id)
                .order_by(Track.id)
                .limit(2000)
            ))
            if not chunk:
                break
            last_id = chunk[-1].id
            for t in chunk:
                tracks[t.id] = t

    scope_ids = set(tracks) if track_id is not None else None
    all_ids = set(tracks)
    credits = await track_artists(s, all_ids) if all_ids else {}
    busy = await with_open_proposal(s, "versions", scope_ids)
    pending = await kind_lyrics.lyrics_waiting(s, scope_ids, comparison_only=True)
    songs: dict[int, int] = {}
    id_list = list(all_ids)
    for start in range(0, len(id_list), 500):
        chunk = id_list[start : start + 500]
        songs.update((await s.execute(select(SongTrack.track_id, SongTrack.song_id).where(SongTrack.track_id.in_(chunk)))).all())

    diff_q = select(
        TidyProposal.subject_id, TidyProposal.to_json["of"].as_integer(),
    ).where(
        TidyProposal.kind == "version", TidyProposal.state == "rejected",
        TidyProposal.undo_json["different_song"].as_boolean().is_(True),
    )
    if scope_ids is not None:
        diff_q = diff_q.where(
            TidyProposal.subject_id.in_(scope_ids) | TidyProposal.to_json["of"].as_integer().in_(scope_ids)
        )
    different = {frozenset((int(tr), int(oth))) for tr, oth in (await s.execute(diff_q)).all()}
    different.update(await manually_separated(s, scope_ids))

    with_file: set[int] = set()
    nd_by_track: dict[int, str] = {}
    for start in range(0, len(id_list), 500):
        chunk = id_list[start : start + 500]
        for tid, nd in (await s.execute(
            select(TrackFile.track_id, TrackFile.nd_song_id)
            .where(TrackFile.main.is_(True), TrackFile.track_id.in_(chunk))
        )).all():
            with_file.add(tid)
            if nd:
                nd_by_track[tid] = nd

    def answered(a: int, b: int) -> bool:
        return (a in songs and songs.get(a) == songs.get(b)) or frozenset((a, b)) in different

    def share_artist(a: int, b: int) -> bool:
        ca, cb = credits.get(a), credits.get(b)
        if not ca or not cb:
            return True  # tracks without artist credits are skipped from cross-artist matching
        return not ca.isdisjoint(cb)

    # Group tracks by base song_key across artists; keep groups with disjoint-artist pairs.
    by_key: dict[str, list[Track]] = defaultdict(list)
    for idx, t in enumerate(tracks.values()):
        if idx and idx % 1000 == 0:
            await asyncio.sleep(0)
        if t.id in pending or not credits.get(t.id):
            continue
        key = t.song_key or rules.song_key(t.title)
        if not key:
            continue
        by_key[key].append(t)

    cand_pairs: list[tuple[Track, Track, str]] = []
    for k_idx, (key, grp) in enumerate(by_key.items()):
        if k_idx and k_idx % 500 == 0:
            await asyncio.sleep(0)
        if len(grp) < 2:
            continue
        base = choose_anchor(grp, songs, with_file)
        for t in grp:
            if t.id == base.id or share_artist(t.id, base.id):
                continue
            if track_id is not None and track_id not in (base.id, t.id):
                continue
            if answered(base.id, t.id) or ("track", t.id) in busy:
                continue
            cand_pairs.append((base, t, key))

    involved_ids = {t.id for base, t, _ in cand_pairs for t in (base, t)}
    albums = await albums_of(s, [tracks[i] for i in involved_ids]) if involved_ids else {}
    texts = await similarity.track_texts(s, involved_ids) if involved_ids else {}
    curated_lyrics_ids: set[int] = set()
    if involved_ids:
        inv_list = list(involved_ids)
        for start in range(0, len(inv_list), 500):
            curated_lyrics_ids.update(await s.scalars(
                select(Lyrics.track_id).where(
                    Lyrics.track_id.in_(inv_list[start : start + 500]),
                    Lyrics.kind != "none",
                    Lyrics.source != "whisper",
                    Lyrics.search_text.is_not(None),
                )
            ))

    offered = 0
    claimed: set[int] = set()
    unresolved_muq: list[tuple[Track, Track, str]] = []
    unresolved_ai: list[tuple[Track, Track, str]] = []

    # 1. Lyrics / Whisper vocal transcript similarity for same-title cross-artist pairs.
    for p_idx, (base, t, key) in enumerate(cand_pairs):
        if p_idx and p_idx % 100 == 0:
            await asyncio.sleep(0)
        if t.id in claimed:
            continue
        ta, tb = texts.get(base.id), texts.get(t.id)
        if ta and tb:
            toks_a, toks_b = similarity.word_tokens(ta), similarity.word_tokens(tb)
            if len(toks_a) >= SAME_TITLE_MIN_WORDS and len(toks_b) >= SAME_TITLE_MIN_WORDS:
                sh_a, sh_b = similarity.shingles(ta), similarity.shingles(tb)
                if min(len(sh_a), len(sh_b)) >= SAME_TITLE_MIN_SHINGLES:
                    jac, cont = similarity.text_similarity(sh_a, sh_b)
                    title_toks = set(key.split()) | _TITLE_STOPWORDS
                    shared_non_title = (set(toks_a) & set(toks_b)) - title_toks
                    if (cont >= SAME_TITLE_CONTAINMENT or jac >= SAME_TITLE_JACCARD) and len(shared_non_title) >= 3:
                        pct = round(max(cont, jac) * 100)
                        sure = is_sure_lyric_cross_version(
                            base,
                            t,
                            key,
                            cont=cont,
                            jac=jac,
                            tok_count=min(len(toks_a), len(toks_b)),
                            shingle_count=min(len(sh_a), len(sh_b)),
                            both_curated_lyrics=(base.id in curated_lyrics_ids and t.id in curated_lyrics_ids),
                        )
                        proven = has_proven_anchor(base, t)
                        if sure and not proven:
                            label = own_version_label(t)
                            to_payload: dict[str, object] = {"of": base.id, "label": label, "neutral": True}
                            show_label = label or "Версия"
                            why_text = f"Совпадает текст песни ({pct}%) и название (равноправные версии)"
                        else:
                            label = _cross_label(t)
                            to_payload = {"of": base.id, "label": label}
                            show_label = label
                            why_text = f"Совпадает текст песни ({pct}%) и название"
                        offered += await kinds.offer(
                            s, kind="version", subject_type="track", subject_id=t.id, was={"together": False},
                            to=to_payload, show=_version_show(t, base, show_label, albums),
                            by="rule", sure=sure, why=why_text,
                        )
                        claimed.add(t.id)
                        continue
                    if cont < 0.25 and has_cyrillic(ta) == has_cyrillic(tb):
                        continue  # lyrics clearly disagree: never fall through to MuQ or text LLM
        if base.id in nd_by_track and t.id in nd_by_track:
            unresolved_muq.append((base, t, key))
        else:
            unresolved_ai.append((base, t, key))

    # 2. MuQ-MuLan audio vector similarity for same-title pairs with downloaded files (with hard veto < MUQ_VETO_MAX).
    if unresolved_muq:
        nd_needed = {nd_by_track[tr.id] for base, t, _ in unresolved_muq for tr in (base, t)}
        vecs = await _fetch_vectors(nd_needed)
        for base, t, key in unresolved_muq:
            if t.id in claimed:
                continue
            va = vecs.get(embedder.song_key(nd_by_track[base.id]))
            vb = vecs.get(embedder.song_key(nd_by_track[t.id]))
            if va and vb:
                cos = _cosine(va, vb)
                min_cos = MUQ_COS_MIN if is_derivative(t.title) else MUQ_COS_PLAIN_MIN
                if cos >= min_cos:
                    label = _cross_label(t)
                    offered += await kinds.offer(
                        s, kind="version", subject_type="track", subject_id=t.id, was={"together": False},
                        to={"of": base.id, "label": label}, show=_version_show(t, base, label, albums),
                        by="rule", sure=False,
                        why=f"Похожее звучание (аудио-модель {round(cos * 100)}%) и то же название",
                    )
                    claimed.add(t.id)
                    continue
                if cos < MUQ_VETO_MAX:
                    continue  # audio proves different songs -> hard veto, never send to text LLM
            unresolved_ai.append((base, t, key))

    # 3. AI check for grey/unmatched cross-artist pairs passing strict text-AI eligibility gates.
    if budget is not None:
        ai_pairs = [
            (base, t)
            for base, t, key in unresolved_ai
            if t.id not in claimed and eligible_for_text_ai(base, t, key)
        ]
        if ai_pairs:
            questions: list[dict[str, object]] = []
            for idx, (base, t) in enumerate(ai_pairs):
                q: dict[str, object] = {
                    "id": idx,
                    "base_artist": base.artist,
                    "base_title": base.title,
                    "other_artist": t.artist,
                    "other_title": t.title,
                }
                if base.album:
                    q["base_album"] = base.album
                if bp := _spotify_plays(base):
                    q["base_plays"] = bp
                if t.album:
                    q["other_album"] = t.album
                if op := _spotify_plays(t):
                    q["other_plays"] = op
                questions.append(q)
            if defer_ai:
                await ai_queue.enqueue(s, "cross_version", [
                    ("track", t.id, q, {"of": base.id, "default_label": _cross_label(t)})
                    for (base, t), q in zip(ai_pairs, questions, strict=True)
                ])
            else:
                for item in await ai.ask(s, budget, "cross_version", questions):
                    base, t = ai_pairs[item["id"]]
                    if t.id in claimed:
                        continue
                    label = " ".join(str(item.get("label") or _cross_label(t)).split())[:64]
                    if not label:
                        continue
                    offered += await kinds.offer(
                        s, kind="version", subject_type="track", subject_id=t.id, was={"together": False},
                        to={"of": base.id, "label": label}, show=_version_show(t, base, label, albums),
                        by="ai", sure=False, why=str(item.get("why") or f"Версия другого исполнителя: {label}"),
                    )
                    claimed.add(t.id)

    # 4. Cross-title lyric twin pairs (incremental MinHash-LSH both in real-time and full scan!).
    if lyric_pairs is None:
        lyric_pairs = await similarity.find_lyric_twin_pairs(
            s, min_containment=CROSS_TITLE_CONTAINMENT, min_jaccard=CROSS_TITLE_JACCARD, track_id=track_id,
        )
    if lyric_pairs:
        extra_track_ids = {tid for a, b, _ in lyric_pairs for tid in (a, b) if tid not in tracks}
        if extra_track_ids:
            e_list = list(extra_track_ids)
            for start in range(0, len(e_list), 500):
                for t in await s.scalars(select(Track).where(Track.id.in_(e_list[start : start + 500]))):
                    tracks[t.id] = t
            credits.update(await track_artists(s, extra_track_ids))
            for start in range(0, len(e_list), 500):
                chunk = e_list[start : start + 500]
                songs.update((await s.execute(select(SongTrack.track_id, SongTrack.song_id).where(SongTrack.track_id.in_(chunk)))).all())
                with_file.update(await s.scalars(select(TrackFile.track_id).where(TrackFile.main.is_(True), TrackFile.track_id.in_(chunk))))
            if scope_ids is not None:
                busy.update(await with_open_proposal(s, "versions", extra_track_ids))
                pending.update(await kind_lyrics.lyrics_waiting(s, extra_track_ids, comparison_only=True))
                different.update(await manually_separated(s, extra_track_ids))

        def _pair_rank(pair: tuple[int, int, float]) -> tuple[object, ...]:
            a, b, _ = pair
            if a not in tracks or b not in tracks:
                return (True, True, True, True, 0, 9999, True, True, max(a, b))
            grp = [tracks[a], tracks[b]]
            anchor = choose_anchor(grp, songs, with_file)
            return _anchor_key(anchor, grp, songs, with_file)

        need_albums = {tid for a, b, _ in lyric_pairs for tid in (a, b) if tid in tracks and tracks[tid].album_id and tracks[tid].album_id not in albums}
        if need_albums:
            albums.update(await albums_of(s, [tracks[i] for i in need_albums]))
        for lp_idx, (a, b, cont) in enumerate(sorted(lyric_pairs, key=_pair_rank)):
            if lp_idx and lp_idx % 100 == 0:
                await asyncio.sleep(0)
            if a not in tracks or b not in tracks or share_artist(a, b):
                continue
            if a in pending or b in pending or answered(a, b):
                continue
            base = choose_anchor([tracks[a], tracks[b]], songs, with_file)
            other = tracks[b] if base.id == a else tracks[a]
            if other.id in claimed or base.id in claimed or ("track", other.id) in busy:
                continue
            label = _cross_label(other)
            offered += await kinds.offer(
                s, kind="version", subject_type="track", subject_id=other.id, was={"together": False},
                to={"of": base.id, "label": label}, show=_version_show(other, base, label, albums),
                by="rule", sure=False, why=f"Один и тот же текст песни (совпадение {round(cont * 100)}%)",
            )
            claimed.add(other.id)

    return offered
