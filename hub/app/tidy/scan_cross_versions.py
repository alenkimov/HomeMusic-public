"""Cross-artist version discovery for «Наведение порядка».

Finds covers, fan remixes, sped-up/slowed edits, and bootlegs uploaded under a different artist name
(e.g. `neverbadagain — A New Kind Of Love (Hoodtrap)` vs `Frou Frou — A New Kind Of Love (Demo)`)
using three objective signals rather than fragile title-length heuristics:

1. Lyrics / Whisper vocal transcript similarity (`containment` catches sampled choruses in remixes,
   and full-library lyric twin pairs even catch renamed covers/remixes).
2. `MuQ-MuLan` audio vector cosine similarity for same-title tracks without lyrics (e.g. instrumentals).
3. Nightly AI verification (`cross_version`) for grey/unfetched tracks that share a title and carry an
   explicit derivative tag (`Remix`, `Hoodtrap`, `Breakcore`, `Slowed`, `Sped Up`, `Cover`…).

All cross-artist version proposals are emitted with `sure=False` so a human always confirms them.
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.library.versions import manually_separated
from app.lyrics import similarity
from app.matching.normalize import version_kind
from app.mixes import embedder
from app.models.library import Album, SongTrack, Track, TrackFile
from app.models.tidy import TidyProposal
from app.tidy import ai, kind_lyrics, kinds, rules
from app.tidy.scan_subjects import albums_of, first_artist, track_show, with_open_proposal

log = logging.getLogger(__name__)

DERIVATIVE_KINDS = frozenset({
    "remix", "slowed", "sped up", "cover", "8d", "bass boosted", "karaoke", "instrumental",
})
SAME_TITLE_MIN_WORDS = 12
SAME_TITLE_MIN_SHINGLES = 8
SAME_TITLE_CONTAINMENT = 0.55
SAME_TITLE_JACCARD = 0.45
CROSS_TITLE_CONTAINMENT = 0.78
CROSS_TITLE_JACCARD = 0.55
MUQ_COS_MIN = 0.80


def is_derivative(title: str | None) -> bool:
    """True when the title carries an explicit derivative version tag (remix, slowed, sped up, cover…)."""
    v = rules.version_of(title)
    if v is None:
        return False
    return version_kind(v.label) in DERIVATIVE_KINDS


def _spotify_plays(track: Track) -> int:
    raw = (track.catalog or {}).get("spotify_plays")
    return raw if isinstance(raw, int) and raw > 0 else 0


def choose_anchor(cands: list[Track], songs: dict[int, int], with_file: set[int]) -> Track:
    """Pick the best canonical anchor track in a version group (original/demo before remix, popular/filed first)."""
    return min(
        cands,
        key=lambda t: (
            is_derivative(t.title),
            -_spotify_plays(t),
            t.id not in with_file,
            rules.version_of(t.title) is not None,
            t.id not in songs,
            t.id,
        ),
    )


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
    if not nd_ids or not embedder.configured():
        return {}
    keys = [embedder.song_key(nd) for nd in sorted(nd_ids)]
    try:
        async with embedder.EmbedderClient() as client:
            return await client.vectors(keys)
    except embedder.EmbedderDown as exc:
        log.debug("cross_versions: embedder unavailable for vector check (%s)", exc)
        return {}


async def find(s: AsyncSession, budget: ai.Budget | None, track_id: int | None = None) -> int:
    """Find cross-artist version candidates (covers, fan remixes, bootlegs) and offer them for review."""
    first = await first_artist(s)
    if len(first) < 2:
        return 0
    all_ids = set(first)
    tracks = {t.id: t for t in (await s.execute(select(Track).where(Track.id.in_(all_ids)))).scalars()}
    if track_id is not None and track_id not in tracks:
        return 0

    focus_key = rules.song_key(tracks[track_id].title) if track_id is not None else None
    busy = await with_open_proposal(s, "versions", None)
    pending = await kind_lyrics.lyrics_waiting(s, None, comparison_only=True)
    songs = dict((await s.execute(select(SongTrack.track_id, SongTrack.song_id).where(SongTrack.track_id.in_(all_ids)))).all())
    different = {
        frozenset((track, other)) for track, other in (await s.execute(select(
            TidyProposal.subject_id, TidyProposal.to_json["of"].as_integer(),
        ).where(TidyProposal.kind == "version", TidyProposal.state == "rejected",
                TidyProposal.undo_json["different_song"].as_boolean().is_(True)))).all()
    }
    different.update(await manually_separated(s, None))

    file_rows = (await s.execute(
        select(TrackFile.track_id, TrackFile.nd_song_id).where(TrackFile.main.is_(True), TrackFile.track_id.in_(all_ids))
    )).all()
    with_file = {tid for tid, _ in file_rows}
    nd_by_track = {tid: nd for tid, nd in file_rows if nd}

    def answered(a: int, b: int) -> bool:
        return (a in songs and songs.get(a) == songs.get(b)) or frozenset((a, b)) in different

    # Group tracks by base song_key across ALL artists; keep groups with >= 2 distinct primary artists.
    by_key: dict[str, list[Track]] = defaultdict(list)
    for t in tracks.values():
        if t.id in pending:
            continue
        key = rules.song_key(t.title)
        if not key:
            continue
        if focus_key is not None and key != focus_key:
            continue
        by_key[key].append(t)

    cand_pairs: list[tuple[Track, Track]] = []
    for grp in by_key.values():
        if len({first[t.id] for t in grp}) < 2:
            continue
        base = choose_anchor(grp, songs, with_file)
        for t in grp:
            if t.id == base.id or first[t.id] == first[base.id]:
                continue
            if track_id is not None and track_id not in (base.id, t.id):
                continue
            if answered(base.id, t.id) or ("track", t.id) in busy:
                continue
            cand_pairs.append((base, t))

    involved_ids = {t.id for pair in cand_pairs for t in pair}
    albums = await albums_of(s, [tracks[i] for i in involved_ids]) if involved_ids else {}
    texts = await similarity.track_texts(s, involved_ids) if involved_ids else {}

    offered = 0
    claimed: set[int] = set()
    unresolved_muq: list[tuple[Track, Track]] = []
    unresolved_ai: list[tuple[Track, Track]] = []

    # 1. Lyrics / Whisper vocal transcript similarity for same-title cross-artist pairs.
    for base, t in cand_pairs:
        if t.id in claimed:
            continue
        ta, tb = texts.get(base.id), texts.get(t.id)
        if ta and tb:
            toks_a, toks_b = similarity.word_tokens(ta), similarity.word_tokens(tb)
            if len(toks_a) >= SAME_TITLE_MIN_WORDS and len(toks_b) >= SAME_TITLE_MIN_WORDS:
                sh_a, sh_b = similarity.shingles(ta), similarity.shingles(tb)
                if min(len(sh_a), len(sh_b)) >= SAME_TITLE_MIN_SHINGLES:
                    jac, cont = similarity.text_similarity(sh_a, sh_b)
                    if cont >= SAME_TITLE_CONTAINMENT or jac >= SAME_TITLE_JACCARD:
                        label = _cross_label(t)
                        pct = round(max(cont, jac) * 100)
                        offered += await kinds.offer(
                            s, kind="version", subject_type="track", subject_id=t.id, was={"together": False},
                            to={"of": base.id, "label": label}, show=_version_show(t, base, label, albums),
                            by="rule", sure=False, why=f"Совпадает текст песни ({pct}%) и название",
                        )
                        claimed.add(t.id)
                        continue
                    if min(len(toks_a), len(toks_b)) >= 20 and cont < 0.25:
                        continue  # full lyrics clearly disagree: two unrelated songs sharing a title
        if base.id in nd_by_track and t.id in nd_by_track:
            unresolved_muq.append((base, t))
        else:
            unresolved_ai.append((base, t))

    # 2. MuQ-MuLan audio vector similarity for same-title pairs with downloaded files (e.g. instrumentals/remixes).
    if unresolved_muq:
        nd_needed = {nd_by_track[t.id] for pair in unresolved_muq for t in pair}
        vecs = await _fetch_vectors(nd_needed)
        for base, t in unresolved_muq:
            if t.id in claimed:
                continue
            va = vecs.get(embedder.song_key(nd_by_track[base.id]))
            vb = vecs.get(embedder.song_key(nd_by_track[t.id]))
            if va and vb:
                cos = _cosine(va, vb)
                if cos >= MUQ_COS_MIN:
                    label = _cross_label(t)
                    offered += await kinds.offer(
                        s, kind="version", subject_type="track", subject_id=t.id, was={"together": False},
                        to={"of": base.id, "label": label}, show=_version_show(t, base, label, albums),
                        by="rule", sure=False,
                        why=f"Похожее звучание (аудио-модель {round(cos * 100)}%) и то же название",
                    )
                    claimed.add(t.id)
                    continue
            unresolved_ai.append((base, t))

    # 3. AI check for grey/unmatched cross-artist pairs where `t` carries an explicit derivative tag.
    if budget is not None:
        ai_pairs = [(base, t) for base, t in unresolved_ai if t.id not in claimed and is_derivative(t.title)]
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

    # 4. Full-library scan: catch cross-artist covers/remixes with strong lyric match even when titles differ.
    if track_id is None:
        lyric_pairs = await similarity.find_lyric_twin_pairs(
            s, min_containment=CROSS_TITLE_CONTAINMENT, min_jaccard=CROSS_TITLE_JACCARD,
        )
        # Process pairs anchored by the strongest original first (e.g. popular/non-derivative before remix-to-cover).
        def _pair_rank(pair: tuple[int, int, float]) -> tuple[bool, int, bool, bool, bool, int]:
            a, b, _ = pair
            if a not in tracks or b not in tracks:
                return (True, 0, True, True, True, max(a, b))
            anchor = choose_anchor([tracks[a], tracks[b]], songs, with_file)
            return (
                is_derivative(anchor.title),
                -_spotify_plays(anchor),
                anchor.id not in with_file,
                rules.version_of(anchor.title) is not None,
                anchor.id not in songs,
                anchor.id,
            )

        extra_ids = {tid for a, b, _ in lyric_pairs for tid in (a, b) if tid in tracks and tid not in albums}
        if extra_ids:
            albums.update(await albums_of(s, [tracks[i] for i in extra_ids]))
        for a, b, cont in sorted(lyric_pairs, key=_pair_rank):
            if a not in tracks or b not in tracks or first.get(a) == first.get(b):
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
