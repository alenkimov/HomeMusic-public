"""Offline comparison of the current Tidy rules with an experimental comparison of saved evidence."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Any

from app.catalog import identity, release_links, release_matches
from app.catalog.models import CatalogAlbum, CatalogTrack
from app.identity.tracklists import pair_positions
from app.library import acoustic, artists
from app.matching.normalize import clean_isrc, normalize_artist, normalize_title, same_version
from app.tidy import editions
from tests.tidy_history import history_report
from tests.tidy_text_replay import compare_removal, compare_restoration

FIXTURES = Path(__file__).with_name("fixtures") / "tidy_replay"
Case = dict[str, Any]


def load_cases() -> list[Case]:
    return [case for name in ("cases.json", "imports.json", "lyrics.json")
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


def _name(value: str) -> str:
    return normalize_artist(value).text


def _credits(track: CatalogTrack) -> set[str]:
    return {_name(name) for name in (track.artists or [track.artist, *normalize_title(track.title).featured])}


def _base_album_name(album: CatalogAlbum) -> str:
    return normalize_title(album.title.partition(" (")[0]).text


def _recording(a: CatalogTrack, b: CatalogTrack, *, album_position: bool = False) -> str:
    title_a, title_b = normalize_title(a.title), normalize_title(b.title)
    same_artist = bool(_name(a.artist)) and _name(a.artist) == _name(b.artist)
    same_song_name = same_artist and bool(title_a.text) and title_a.text == title_b.text
    labels = [release_links._name_version(t)[1] for t in (a, b)]
    if a.explicit is not None and b.explicit is not None and a.explicit != b.explicit:
        return "different_versions" if same_song_name else "needs_evidence"
    if bool(labels[0]) != bool(labels[1]) or not same_version(title_a.version, title_b.version):
        return "different_versions" if same_song_name and title_a.version and title_b.version else "needs_evidence"
    code_a, code_b = clean_isrc(a.isrc), clean_isrc(b.isrc)
    if code_a and code_b and code_a != code_b:
        return "needs_evidence"
    if a.ref == b.ref or a.verified_audio_ref == b.ref or b.verified_audio_ref == a.ref:
        return "same_recording"
    near = bool(a.duration_s and b.duration_s and abs(a.duration_s - b.duration_s) <= 2)
    if same_artist and code_a and code_a == code_b and (near or not a.duration_s or not b.duration_s):
        return "same_recording"
    if album_position and same_song_name and near:
        left, right = _credits(a), _credits(b)
        if left <= right or right <= left:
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
        current_pairs.append(await release_matches._same_numbered_edition(a, b, cover))
        experimental_pairs.append(_edition(a, b, verified_artist=verified_artist))
    if all(current_pairs):
        current = "same_edition"
    elif len(albums) == 2 and editions.evidence(*albums):
        current = "edition_family"
    else:
        current = "no_offer"
    candidate = experimental_pairs[0]
    if len(albums) > 2 and any(p["decision"] != "same_edition" for p in experimental_pairs):
        candidate = {"decision": "needs_evidence"}
    return {"decision": current, "compatible_pairs": sum(current_pairs), "pairs": len(current_pairs)}, candidate


def _recording_report(case: Case) -> tuple[dict, dict]:
    a, b = [_track(raw) for raw in case["tracks"]]
    catalog_clues = release_matches._tracklist(
        CatalogAlbum(ref=a.ref, source=a.source, id=a.id, title="Album", artist=a.artist, tracks=[a]),
        CatalogAlbum(ref=b.ref, source=b.source, id=b.id, title="Album", artist=b.artist, tracks=[b]),
    )
    return {
        "album_tracks": "same_recording" if identity.edition_weight(a, b) else "unlinked",
        "single_tracks": "same_recording" if release_links.recording_weight(a, b) else "unlinked",
        "catalog_tracks": "unlinked" if any(c.veto for c in catalog_clues) else "same_recording",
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
    if likeness >= acoustic.SAME:
        band = "duplicate_candidate"
    elif likeness >= acoustic.LISTEN:
        band = "listen_candidate"
    else:
        band = "unlinked"
    owner = case.get("verified_file_recording")
    code_expected, code_peer = clean_isrc(expected.isrc), clean_isrc(peer.isrc)
    verified_conflict = owner == peer.ref and code_expected and code_peer and code_expected != code_peer
    decision = "wrong_file" if verified_conflict else "needs_evidence"
    return {"acoustic_band": band, "likeness": likeness}, {"decision": decision}


async def compare(case: Case) -> tuple[dict, dict]:
    if case["kind"] == "edition":
        return await _edition_report(_albums(case), verified_artist=case.get("verified_artist", False),
                                     same_cover=case.get("same_cover", False))
    checks = {"recording": _recording_report, "artist": _artist_report, "file": _file_report,
              "lyric_removal": compare_removal, "lyric_restoration": compare_restoration}
    return checks[case["kind"]](case)


async def library_report(artist_id: int) -> dict:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db import engine

    db_engine = engine()
    try:
        async with db_engine.connect() as conn, conn.begin():
            await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            async with AsyncSession(bind=conn) as s:
                records = await editions._records(s, artist_id)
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


async def _main(artist_id: int | None, *, history: bool) -> int:
    if history:
        from app.db import dispose

        try:
            print(json.dumps(await history_report(), ensure_ascii=False, indent=2))
        finally:
            await dispose()
        return 0
    if artist_id is not None:
        print(json.dumps(await library_report(artist_id), ensure_ascii=False, indent=2))
        return 0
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
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_main(args.artist_id, history=args.history)))
