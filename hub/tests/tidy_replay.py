"""Offline comparison of the current Tidy rules with an experimental comparison of saved evidence."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Any

from app import uncensor_audio
from app.catalog import identity, release_consolidation, release_links, release_matches
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.identity.recordings import SAME_AUDIO, SIMILAR_AUDIO, Recording
from app.identity.recordings import compare as compare_recording
from app.identity.tracklists import pair_positions
from app.imports.resolve import is_obvious_match
from app.library import artists, recording_checks
from app.matching.normalize import clean_isrc, normalize_title
from app.models.library import Track, TrackFile
from app.providers.base import TrackQuery
from app.tidy import (
    edition_recheck,
    edition_ties,
    editions,
    profanity,
    rules,
    scan_cross_versions,
    scan_lyrics,
    scan_names,
    vocal_match,
)
from tests.tidy_history import history_report
from tests.tidy_text_replay import compare_removal, compare_restoration

FIXTURES = Path(__file__).with_name("fixtures") / "tidy_replay"
Case = dict[str, Any]


def load_cases() -> list[Case]:
    return [case for name in ("cases.json", "imports.json", "lyrics.json", "adversarial.json")
            for case in json.loads((FIXTURES / name).read_text(encoding="utf-8"))]


def _parts(ref: str) -> dict[str, str]:
    source, ident = ref.split(":", 1)
    return {"source": source, "id": ident}


def _track(raw: dict, album: dict | None = None) -> CatalogTrack:
    album = album or {"artist": "Example", "title": "Album"}
    return CatalogTrack.model_validate({
        "artist": album["artist"], "album_ref": album.get("ref"), "album_title": album["title"],
        **_parts(raw["ref"]), **raw,
    })


def _albums(case: Case) -> list[CatalogAlbum]:
    snapshots = json.loads((FIXTURES / "albums.json").read_text(encoding="utf-8"))
    out = []
    for key in case["albums"]:
        raw = snapshots[key]
        out.append(CatalogAlbum.model_validate({
            **_parts(raw["ref"]), **raw, "tracks": [_track(track, raw) for track in raw["tracks"]],
        }))
    if case.get("omit_last_track"):
        out[-1].tracks = out[-1].tracks[:-1]
    if case.get("repeat_first_track"):
        for album in out:
            first, second, *_ = album.tracks
            album.tracks[1] = first.model_copy(update={"ref": second.ref, "id": second.id, "track_no": second.track_no})
    return out


def _base_album_name(album: CatalogAlbum) -> str:
    return normalize_title(album.title.partition(" (")[0]).text


def _recording(a: CatalogTrack, b: CatalogTrack, *, album_position: bool = False) -> str:
    evidence = identity.recording_evidence(a, b)
    if evidence.same_recording:
        return "same_recording"
    if evidence.same_names and ("explicit" in evidence.conflicts or (
        "version" in evidence.conflicts and normalize_title(a.title).version and normalize_title(b.title).version
    )):
        return "different_versions"
    if (album_position and not evidence.conflicts and evidence.same_names
            and evidence.duration_delta is not None and evidence.duration_delta <= 2):
        return "aligned_position"
    return "needs_evidence"


def _edition(a: CatalogAlbum, b: CatalogAlbum, *, verified_artist: bool) -> dict:
    left = release_matches._ordered(a)
    right = release_matches._ordered(b)
    if (not verified_artist or not left or not right or len(left) != a.nb_tracks or len(right) != b.nb_tracks
            or a.record_type != b.record_type or (a.upc and b.upc and a.upc.lstrip("0") != b.upc.lstrip("0"))
            or (a.explicit is not None and b.explicit is not None and a.explicit != b.explicit)
            or len({t.ref for t in left}) != len(left) or len({t.ref for t in right}) != len(right)):
        return {"decision": "needs_evidence"}

    def key(track: CatalogTrack) -> tuple[str, str | None]:
        title = normalize_title(track.title)
        return title.text, title.version

    left_counts, right_counts = (Counter(map(key, tracks)) for tracks in (left, right))

    def weight(x: CatalogTrack, y: CatalogTrack) -> int:
        unique_position = left_counts[key(x)] == 1 and right_counts[key(y)] == 1
        relation = _recording(x, y, album_position=unique_position)
        return {"same_recording": 2, "aligned_position": 1}.get(relation, 0)

    pairs = pair_positions(left, right, weight)
    matched = len(pairs)
    used_left, used_right = ({i for i, _ in pairs}, {j for _, j in pairs})
    extra = [t.title for j, t in enumerate(right) if j not in used_right]
    same_title = normalize_title(a.title).text == normalize_title(b.title).text
    same_family = normalize_title(a.title).text == _base_album_name(b)
    near_date = a.release_date and b.release_date and abs((a.release_date - b.release_date).days) <= 1
    date_or_code = near_date or (a.upc and b.upc and a.upc.lstrip("0") == b.upc.lstrip("0"))
    if same_title and matched == len(left) == len(right) and date_or_code:
        return {"decision": "same_edition", "matched": matched, "additional": []}
    if same_family and a.record_type == "album" and matched == len(left) < len(right) and near_date:
        return {"decision": "edition_family", "matched": matched, "additional": extra}
    remaining = [t.title for j, t in enumerate(left) if j not in used_left]
    return {"decision": "needs_evidence", "matched": matched, "unresolved": remaining}


async def _edition_report(
    albums: list[CatalogAlbum], *, verified_artist: bool, same_cover: bool = False,
) -> tuple[dict, dict]:
    async def cover(_album: CatalogAlbum) -> bytes | None:
        return b"same saved cover" if same_cover else None

    current_pairs, experimental_pairs = [], []
    for a, b in combinations(albums, 2):
        current_pairs.append((await release_matches.same_release(a, b, cover)).one)
        experimental_pairs.append(_edition(a, b, verified_artist=verified_artist))
    if all(current_pairs):
        current = "same_edition"
    elif len(albums) == 2 and edition_ties.evidence(*albums):
        current = "edition_family"
    else:
        current = "no_offer"
    candidate = experimental_pairs[0]
    if len(albums) > 2 and any(p["decision"] != "same_edition" for p in experimental_pairs):
        candidate = {"decision": "needs_evidence"}
    return {"decision": current, "compatible_pairs": sum(current_pairs), "pairs": len(current_pairs)}, candidate


def _recording_report(case: Case) -> tuple[dict, dict]:
    a, b = [_track(raw) for raw in case["tracks"]]
    catalog_veto = release_matches._tracklist_veto(
        CatalogAlbum(ref=a.ref, source=a.source, id=a.id, title="Album", artist=a.artist, tracks=[a]),
        CatalogAlbum(ref=b.ref, source=b.source, id=b.id, title="Album", artist=b.artist, tracks=[b]),
    )
    return {
        "album_tracks": "same_recording" if identity.edition_weight(a, b) else "unlinked",
        "single_tracks": "same_recording" if release_links.recording_weight(a, b) else "unlinked",
        "catalog_tracks": "unlinked" if catalog_veto else "same_recording",
    }, {"decision": _recording(a, b)}


def _artist_report(case: Case) -> tuple[dict, dict]:
    a, b = case["artists"]
    same_profile = a["ref"] == b["ref"]
    same_name = artists.fold(a["name"]) == artists.fold(b["name"])
    separate_profiles = not same_profile and _parts(a["ref"])["source"] == _parts(b["ref"])["source"]
    return {
        "same_folded_name": same_name, "separate_provider_profiles": separate_profiles,
    }, {"decision": "same_artist" if same_profile else "needs_evidence"}


def _file_report(case: Case) -> tuple[dict, dict]:
    expected, peer = [_track(raw) for raw in case["tracks"]]
    likeness = case["likeness"]
    if likeness >= SAME_AUDIO:
        band = "duplicate_candidate"
    elif likeness >= SIMILAR_AUDIO:
        band = "listen_candidate"
    else:
        band = "unlinked"
    owner = case.get("verified_file_recording")
    code_expected, code_peer = clean_isrc(expected.isrc), clean_isrc(peer.isrc)
    verified_conflict = owner == peer.ref and code_expected and code_peer and code_expected != code_peer
    decision = "wrong_file" if verified_conflict else "needs_evidence"
    return {"acoustic_band": band, "likeness": likeness}, {"decision": decision}


def _title_clean_report(case: Case) -> tuple[dict, dict]:
    got = rules.clean_title(case["title"], case.get("artist"), case.get("track_no"))
    res = {"cleaned": got.title if got else None}
    return res, res


def _cyrillic_artist_report(case: Case) -> tuple[dict, dict]:
    entries = [(src, nm) for src, nm in case.get("catalog_names") or []]
    official = scan_names._official_latin(entries, case["artist"])
    res: dict[str, object] = {"official_latin": official}
    if "sample_titles" in case:
        res["translit_signal"] = scan_names._has_translit_signal(case["artist"], case["sample_titles"])
    return res, res


def _cross_anchor_report(case: Case) -> tuple[dict, dict]:
    cands = [
        Track(
            id=int(t["id"]),
            artist=t["artist"],
            title=t["title"],
            year=t.get("year"),
            fingerprint=f"{t['artist']}|{t['title']}",
            catalog={"spotify_plays": t.get("plays", 0)},
        )
        for t in case["tracks"]
    ]
    anchor = scan_cross_versions.choose_anchor(cands, {}, {t.id for t in cands})
    res = {"anchor_id": anchor.id}
    return res, res


def _censored_bitrate_report(case: Case) -> tuple[dict, dict]:
    old = TrackFile(track_id=1, uid="old", path="old.audio", codec=case["old_codec"], bitrate_kbps=case["old_kbps"], main=True)
    ok = uncensor_audio._bitrate_acceptable(old, case["new_codec"], case["new_kbps"])
    res = {"acceptable": ok}
    return res, res


def _vocal_lyrics_report(case: Case) -> tuple[dict, dict]:
    bucket, score = vocal_match.classify_match(
        case["lyrics"], case["whisper"], vocal_ratio=case.get("vocal_ratio"),
    )
    return {"bucket": bucket, "score": score}, {"bucket": bucket}


def _cross_ai_gate_report(case: Case) -> tuple[dict, dict]:
    base_raw, other_raw = case["base"], case["other"]
    base = Track(
        id=1,
        artist=base_raw["artist"],
        title=base_raw["title"],
        fingerprint="b",
        isrc=base_raw.get("isrc"),
        catalog={"spotify_plays": base_raw.get("plays", 0)},
    )
    other = Track(id=2, artist=other_raw["artist"], title=other_raw["title"], fingerprint="o")
    key = rules.song_key(other.title)
    res = {"eligible": scan_cross_versions.eligible_for_text_ai(base, other, key)}
    return res, res


def _import_exact_report(case: Case) -> tuple[dict, dict]:
    q_raw, t_raw = case["query"], case["track"]
    q = TrackQuery(artist=q_raw["artist"], title=q_raw["title"], duration_s=q_raw.get("duration_s"), isrc=q_raw.get("isrc"))
    ok = is_obvious_match(
        q, title=t_raw["title"], artist=t_raw["artist"], version=t_raw.get("version"),
        duration_s=t_raw.get("duration_s"), isrc=t_raw.get("isrc"),
        credited=tuple(t_raw.get("credited") or ()),
        incoming_artists=tuple(q_raw.get("artists") or ()),
    )
    res = {"obvious": ok}
    return res, res


def _double_split_report(case: Case) -> tuple[dict, dict]:
    left, right = case["left"], case["right"]
    ev = compare_recording(
        Recording(title=left["title"], artists=(left["artist"],), duration=left.get("duration_s")),
        Recording(title=right["title"], artists=(right["artist"],), duration=right.get("duration_s")),
        sound=case["likeness"],
    )
    kind = recording_checks.review_pair(ev, left_title=left["title"], right_title=right["title"])
    res = {"kind": kind}
    return res, res


def _uncensor_guard_report(case: Case) -> tuple[dict, dict]:
    if "word" in case:
        res = {"known": profanity.known(case["word"])}
        return res, res
    u = rules.unmask(case["line"], case["other_lines"])
    accepted = bool(u and not any(rules.is_mask(w) or w.casefold() in scan_lyrics._BLEEP_WORDS for w in u.words))
    res = {"accepted": accepted}
    return res, res


async def compare(case: Case) -> tuple[dict, dict]:
    if case["kind"] == "edition":
        return await _edition_report(_albums(case), verified_artist=case.get("verified_artist", False),
                                     same_cover=case.get("same_cover", False))
    checks = {
        "recording": _recording_report,
        "artist": _artist_report,
        "file": _file_report,
        "lyric_removal": compare_removal,
        "lyric_restoration": compare_restoration,
        "title_clean": _title_clean_report,
        "cyrillic_artist": _cyrillic_artist_report,
        "cross_anchor": _cross_anchor_report,
        "cross_ai_gate": _cross_ai_gate_report,
        "censored_bitrate": _censored_bitrate_report,
        "vocal_lyrics": _vocal_lyrics_report,
        "import_exact": _import_exact_report,
        "double_split": _double_split_report,
        "uncensor_guard": _uncensor_guard_report,
    }
    return checks[case["kind"]](case)


async def library_report(artist_id: int, release_titles: list[str] | None = None) -> dict:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db import engine

    db_engine = engine()
    try:
        async with db_engine.connect() as conn, conn.begin():
            await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            async with AsyncSession(bind=conn) as s:
                records = await edition_ties.artist_records(s, artist_id)
                if release_titles:
                    all_editions = await edition_ties.artist_records(s, artist_id, include_attached=True)
                    changes = edition_recheck.ReleaseChanges()
                    for copies in all_editions.values():
                        for album in copies:
                            if any(title.casefold() in album.title.casefold() for title in release_titles):
                                changes.include(album)
                    affected = await editions.affected_ids(s, changes)
                    pairs = await release_consolidation.consolidation_pairs(s, all_editions, affected=affected)
                    subjects, proposals = await edition_ties.plan(s, records, affected=affected, changes=changes)
                    return {"artist_id": artist_id, "matched_releases": sorted(changes.refs),
                            "complete_roots": len(records), "checked_roots": [
                                {"id": i, "title": records[i][0].title} for i in sorted(subjects & records.keys())],
                            "same_edition_pairs": [[{"ref": a.ref, "title": a.title} for a in pair] for pair in pairs],
                            "proposals": [{"reason": reason, **show} for _, _, reason, show in proposals]}
        albums = [copies[0] for copies in records.values() if copies[0].record_type == "album"]
        rows = []
        for a, b in combinations(albums, 2):
            if _base_album_name(a) != _base_album_name(b):
                continue
            pair = sorted((a, b), key=lambda album: (len(album.tracks), len(album.title), album.ref))
            current, candidate = await _edition_report(pair, verified_artist=True)
            rows.append({"albums": [{"ref": album.ref, "title": album.title} for album in pair],
                         "current": current, "candidate": candidate})
        return {"artist_id": artist_id, "complete_album_roots": len(albums), "pairs": rows}
    finally:
        await db_engine.dispose()


async def _main(artist_id: int | None, *, history: bool, release_titles: list[str] | None = None) -> int:
    if history:
        from app.db import dispose

        try:
            print(json.dumps(await history_report(), ensure_ascii=False, indent=2))
        finally:
            await dispose()
        return 0
    if artist_id is not None:
        report = await library_report(artist_id, release_titles)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return int(bool(release_titles) and not report["matched_releases"])
    report = []
    for case in load_cases():
        current, candidate = await compare(case)
        report.append({
            "id": case["id"], "origin": case["origin"], "current": current,
            "candidate": candidate, "expected": case["expected"], "passed": candidate == case["expected"],
        })
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(any(not row["passed"] for row in report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--artist-id", type=int, help="Compare saved album roots of one Hub artist in a read-only transaction")
    modes.add_argument("--history", action="store_true", help="Audit saved proposals and lyric evidence in a read-only transaction")
    parser.add_argument("--release-title", action="append", help="Check the scoped proposal plan for this title (requires --artist-id)")
    args = parser.parse_args()
    if args.release_title and args.artist_id is None:
        parser.error("--release-title requires --artist-id")
    raise SystemExit(asyncio.run(_main(args.artist_id, history=args.history, release_titles=args.release_title)))
