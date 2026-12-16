"""Typed favorite decisions, causal rollback and verified aliases: the journal of a listener's ♥. «Любимое» is laid out
of it in `app.favorites_liked`, Navidrome's stars are reconciled with it in `app.favorites_navidrome`.

The journal is the source of own state. Imported stars remain display-only provenance.
No scoring window is applied when folding state; consumers decide how old a contribution may be.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import any_, literal, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import auth
from app.imports.row_tracks import unlike_refs
from app.library import artists
from app.library import tracks as registry
from app.models.accounts import User
from app.models.base import utcnow
from app.models.catalog import CatalogRelease, CatalogReleaseRef
from app.models.imports import Import, ImportCollection, ImportItem
from app.models.library import Track, TrackCatalogRef, TrackFile
from app.models.plays import FavoriteSubject, PlayEvent
from app.play_events import FavoriteTarget, event_time
from app.song_ids import Ids

log = logging.getLogger(__name__)
ND_FIELDS = {"track": "nd_song_id", "album": "nd_album_id", "artist": "nd_artist_id"}
ND_LISTS = {"track": "song", "album": "album", "artist": "artist"}
GRACE = timedelta(hours=24)


def decision_id(operation: str, target_type: str, key: str) -> str:
    return "fav:" + hashlib.sha256(f"{operation}\0{target_type}\0{key}".encode()).hexdigest()[:48]


def subject_data(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Keep the shared directory small even after many different client snapshots."""
    raw = raw or {}
    data = {k: str(raw[k])[:512] for k in ("name", "title", "artist", "artist_ref", "album_ref",
                                         "album_title", "cover_url", "cover_small_url") if raw.get(k)}
    for k in ("duration", "duration_s"):
        if isinstance(raw.get(k), (int, float)):
            data[k] = raw[k]
    if isinstance(raw.get("track_refs"), list):
        data["track_refs"] = [x[:64] for x in raw["track_refs"][:100] if isinstance(x, str)]
    return data


def aliases(obj: Any) -> set[str]:
    typ = obj.target_type or "track"
    nd = getattr(obj, ND_FIELDS[typ], None)
    # an event that knows its track (`PlayEvent.track_id`) is tied to every other event of that track by it
    track = getattr(obj, "track_id", None) if typ == "track" else None
    return {x for x in (f"ref:{obj.ref}" if obj.ref else None, f"nd:{nd}" if nd else None,
                        f"t:{track}" if track else None) if x}


@dataclass(slots=True)
class FavoriteEventRow:
    """Lightweight read-only view of a favorite `PlayEvent` without SQLAlchemy ORM weakref instrumentation."""

    id: int
    user_id: int
    event_id: str
    ts: datetime
    kind: str
    ref: str | None = None
    nd_song_id: str | None = None
    track_id: int | None = None
    target_type: str = "track"
    nd_album_id: str | None = None
    nd_artist_id: str | None = None
    target_data: dict[str, object] | None = None
    reverts_event_id: str | None = None
    client: str = "pwa"
    context: str | None = None
    received_at: datetime | None = None
    mirror_pending: bool = False


@dataclass(slots=True)
class SubjectView:
    """In-memory subject metadata derived from the library without SQLAlchemy ORM instrumentation."""

    target_type: str
    canonical_key: str
    ref: str | None = None
    nd_id: str | None = None
    aliases: list[str] = field(default_factory=list)
    data: dict[str, object] = field(default_factory=dict)


Subject = FavoriteSubject | SubjectView
EventLike = PlayEvent | FavoriteEventRow


class AliasIndex:
    """Union of explicit ref/ND pairs and persisted verified aliases, isolated by type."""

    def __init__(self, events: Iterable[Any] = (), subjects: Iterable[Subject] = ()):
        self.parent: dict[tuple[str, str], tuple[str, str]] = {}
        for subject in subjects:
            if subject.aliases:
                self.join(subject.target_type, subject.aliases)
        for ev in events:
            self.join(ev.target_type or "track", aliases(ev))

    def root(self, key: tuple[str, str]) -> tuple[str, str]:
        parent = self.parent
        p = parent.get(key)
        if p is None:
            parent[key] = key
            return key
        if p == key:
            return key
        cur = key
        while parent[cur] != cur:
            cur = parent[cur]
        while key != cur:
            nxt = parent[key]
            parent[key] = cur
            key = nxt
        return cur

    def join(self, typ: str, keys: Iterable[str]):
        if not isinstance(keys, (list, tuple, set, frozenset)):
            keys = list(keys)
        n = len(keys)
        if n == 0:
            return
        if n == 1:
            self.root((typ, next(iter(keys))))
            return
        if n == 2:
            it = iter(keys)
            r1 = self.root((typ, next(it)))
            r2 = self.root((typ, next(it)))
            if r1 < r2:
                self.parent[r2] = r1
            elif r2 < r1:
                self.parent[r1] = r2
            return
        roots = sorted({self.root((typ, k)) for k in keys})
        if roots:
            first = roots[0]
            for r in roots[1:]:
                self.parent[r] = first

    def key(self, obj: Any) -> tuple[str, str]:
        return self.root((obj.target_type or "track", min(aliases(obj))))


@dataclass
class State:
    target_type: str
    key: str
    liked: bool
    since: datetime | None
    event: EventLike  # latest effective independent decision
    received_at: datetime  # latest arrival including causal compensation
    ref: str | None = None
    nd_id: str | None = None
    data: dict[str, Any] | None = None
    aliases: list[str] = field(default_factory=list)


def causal_activity(rows: list[PlayEvent], index: AliasIndex):
    """Resolve a functional causal graph iteratively, including untrusted cycles/long chains.

    Only chains ending at a same-user, same-subject independent decision have an effect.
    A node is active iff none of its active retractors remain; parallel retractors are OR.
    """
    by_id = {(e.user_id, e.event_id): e for e in rows}
    parents = {}
    for key, e in by_id.items():
        target = (e.user_id, e.reverts_event_id)
        if e.reverts_event_id and target in by_id and index.key(e) == index.key(by_id[target]):
            parents[key] = target
    roots = {}
    for start in by_id:
        path, visiting = [], set()
        key = start
        while key not in roots and key not in visiting:
            visiting.add(key)
            path.append(key)
            e = by_id[key]
            if not e.reverts_event_id:
                roots[key] = key
                break
            if key not in parents:
                roots[key] = None
                break
            key = parents[key]
        root = roots.get(key)  # A cycle (and every chain into it) is inert.
        for key in path:
            roots[key] = root
    remaining = {key: 0 for key, root in roots.items() if root is not None}
    for child, parent in parents.items():
        if child in remaining:
            remaining[parent] += 1
    queue = deque(key for key, count in remaining.items() if not count)
    active, blocked = set(), set()
    while queue:
        key = queue.popleft()
        if key not in blocked:
            active.add(key)
        if key in parents:
            parent = parents[key]
            if key in active:
                blocked.add(parent)
            remaining[parent] -= 1
            if not remaining[parent]:
                queue.append(parent)
    return active, roots


def _decision_inputs(events, subjects, now):
    """Shared causal/redundancy resolution for current state and activity consumers."""
    rows = list({(e.user_id, e.event_id): e for e in events
                 if e.kind in ("like", "unlike") and (now is None or e.ts <= now)}.values())
    index = AliasIndex(rows, subjects)
    active, roots = causal_activity(rows, index)
    def identity(e):
        return e.user_id, e.event_id
    ordered = sorted(rows, key=lambda e: (e.ts, e.received_at, e.id or 0, e.event_id))
    last_kind: dict[tuple[int, tuple[str, str]], str] = {}
    series: dict[tuple[int, tuple[str, str]], tuple[int, str]] = {}
    redundant = set()
    for e in ordered:
        if e.reverts_event_id:
            key = (e.user_id, index.key(e))
            if roots[identity(e)] == (e.user_id, e.reverts_event_id) and series.get(key) == (e.user_id, e.reverts_event_id):
                last_kind.pop(key, None)
                series.pop(key, None)
            continue
        key = (e.user_id, index.key(e))
        if last_kind.get(key) == e.kind:
            redundant.add(identity(e))
        else:
            series[key] = identity(e)
        last_kind[key] = e.kind
    return rows, index, active, roots, ordered, redundant


def effective_decisions(events: Iterable[EventLike], subjects: Iterable[Subject] = (),
                        now: datetime | None = None) -> list[EventLike]:
    """Effective independent rows only; causal nodes and legacy redundant retries are not actions."""
    _rows, _index, active, _roots, ordered, redundant = _decision_inputs(events, list(subjects), now)
    return [e for e in ordered if not e.reverts_event_id and
            (e.user_id, e.event_id) in active and (e.user_id, e.event_id) not in redundant]


def fold(events: Iterable[EventLike], subjects: Iterable[Subject] = (),
         now: datetime | None = None) -> dict[tuple[str, str], State]:
    """Pure fold. Rollbacks remove their exact decision, even if delivered before it.

    Repeated states don't renew `since`. A rollback never becomes an independent opposite decision.
    Its target is checked as well as its id, so an unrelated object cannot be rolled back.
    """
    return fold_with_aliases(events, list(subjects), now)[0]


def fold_with_aliases(
    events: Iterable[EventLike], subjects: Sequence[Subject], now: datetime | None,
) -> tuple[dict[tuple[str, str], State], AliasIndex]:
    out, index, _effective = fold_and_decisions(events, subjects, now)
    return out, index


def fold_and_decisions(
    events: Iterable[EventLike], subjects: Sequence[Subject], now: datetime | None,
) -> tuple[dict[tuple[str, str], State], AliasIndex, list[EventLike]]:
    """Compute folded favorite state, the shared `AliasIndex`, and effective independent decisions in one pass."""
    rows, index, active, roots, ordered, redundant = _decision_inputs(events, subjects, now)
    def identity(e):
        return e.user_id, e.event_id
    arrivals: dict[tuple[str, str], datetime] = {}
    for e in rows:
        if identity(e) in redundant or (e.reverts_event_id and
                (roots[identity(e)] is None or roots[identity(e)] in redundant)):
            continue
        k = index.key(e)
        arrivals[k] = max(arrivals.get(k, e.received_at), e.received_at)
    out: dict[tuple[str, str], State] = {}
    effective: list[EventLike] = []
    for e in ordered:
        if e.reverts_event_id or identity(e) not in active or identity(e) in redundant:
            continue
        effective.append(e)
        k = index.key(e)
        prev = out.get(k)
        liked = e.kind == "like"
        since = e.ts if liked else None
        out[k] = State(k[0], k[1], liked, since, e, arrivals[k],
                       e.ref or (prev.ref if prev else None),
                       getattr(e, ND_FIELDS[k[0]]) or (prev.nd_id if prev else None),
                       {**(prev.data or {} if prev else {}), **(e.target_data or {})})
    # A rolled-back first like still has a neutral state and must not bootstrap from ND as a new like.
    for e in reversed(ordered):
        k = index.key(e)
        if k not in out and not e.reverts_event_id and identity(e) not in redundant:
            out[k] = State(k[0], k[1], False, None, e, arrivals[k], e.ref, getattr(e, ND_FIELDS[k[0]]), e.target_data)
    for subject in subjects:
        k = index.root((subject.target_type, min(subject.aliases))) if subject.aliases else None
        if k in out:
            st = out[k]
            st.ref, st.nd_id = subject.ref or st.ref, subject.nd_id or st.nd_id
            st.data = {**(subject.data or {}), **(st.data or {})}
    # every name under its root, in one pass (roots are of their own type: `AliasIndex` keeps types apart)
    names: dict[tuple[str, str], list[str]] = {}
    for node in list(index.parent):
        names.setdefault(index.root(node), []).append(node[1])
    for key, st in out.items():
        st.aliases = sorted(names.get(key, ()))
    return out, index, effective


async def snapshot(s: AsyncSession, user_id: int, now: datetime | None = None, *, only: str | None = None):
    """The state of every like (`fold`). `only`: of one kind of thing ("artist", "album") — the kinds never share
    a name (`AliasIndex`), so theirs is the same state without reading the thousands of track likes."""
    now = now or utcnow()
    events = await favorite_events(s, user_id, now, only)
    # a track's names are the library's: the albums' and the artists' (all of their records) are not read for it
    subjects = await (_track_subjects(s, events) if only == "track" else subjects_of(s, events))
    if len(events) > 200:
        return await asyncio.to_thread(fold, events, subjects, now)
    return fold(events, subjects, now)


async def favorite_events(s: AsyncSession, user_id: int, now: datetime, only: str | None = None) -> list[FavoriteEventRow]:
    q = (
        select(
            PlayEvent.id,
            PlayEvent.user_id,
            PlayEvent.event_id,
            PlayEvent.ts,
            PlayEvent.kind,
            PlayEvent.ref,
            PlayEvent.nd_song_id,
            PlayEvent.track_id,
            PlayEvent.target_type,
            PlayEvent.nd_album_id,
            PlayEvent.nd_artist_id,
            PlayEvent.target_data,
            PlayEvent.reverts_event_id,
            PlayEvent.client,
            PlayEvent.context,
            PlayEvent.received_at,
            PlayEvent.mirror_pending,
        )
        .where(PlayEvent.user_id == user_id, PlayEvent.kind.in_(("like", "unlike")), PlayEvent.ts <= now)
    )
    if only == "track":  # a track's like may be told without its kind
        q = q.where(or_(PlayEvent.target_type == "track", PlayEvent.target_type.is_(None)))
    elif only is not None:
        q = q.where(PlayEvent.target_type == only)
    return [FavoriteEventRow(*row) for row in (await s.execute(q)).all()]


async def subjects_of(s: AsyncSession, events: Iterable[Any] = (), *, refs: Iterable[str] = (),
                      songs: Iterable[str] = (), names: Iterable[tuple[str, str]] = (),
                      track_ids: Iterable[int] = ()) -> list[Subject]:
    """What ties the names of one thing together, for `AliasIndex`.

    An album or an artist: the verified pairs kept in `favorite_subjects` (a catalog ref and a Navidrome id that
    were seen to be one). The several records a catalog keeps of one artist are one artist too — read from the
    library (`artists.records`), so a follow by any of them is the artist's, at their one address, and stays so
    whatever is tied or merged later: the records of the artists these events and `names` (a kind and a name, as
    `AliasIndex` keys them: what the caller will look up) come to, through the kept pairs too. A track needs no such
    table: it is the Hub's own track — its id, its catalog ref and the Navidrome song of every file it has — so its
    names are read from the library, for the tracks these events, `refs` and `songs` speak of. An event that knows
    its track (`PlayEvent.track_id`) ties whatever else it called it (a provider's file, say) to that track by
    itself."""
    events = list(events)
    out: list[Subject] = [
        SubjectView(target_type=typ, canonical_key=ckey, ref=ref, nd_id=nd_id,
                    aliases=list(als or ()), data=dict(data or {}))
        for typ, ckey, ref, nd_id, als, data in (await s.execute(
            select(FavoriteSubject.target_type, FavoriteSubject.canonical_key, FavoriteSubject.ref,
                   FavoriteSubject.nd_id, FavoriteSubject.aliases, FavoriteSubject.data)
            .where(FavoriteSubject.target_type != "track")
        )).all()
    ]
    # after the kept ones: the address of an artist is what their state is told by (`fold`)
    out += [SubjectView(target_type="artist", canonical_key=f"ref:{group[0]}", ref=group[0],
                        aliases=sorted(f"ref:{r}" for r in group), data={})
            for group in await _artist_records(s, out, {*(a for e in events if e.target_type == "artist"
                                                          for a in aliases(e)),
                                                        *(name for typ, name in names if typ == "artist")})]
    out += await _album_records(s, out, {*(a for e in events if e.target_type == "album" for a in aliases(e)),
                                         *(name for typ, name in names if typ == "album")})
    return out + await _track_subjects(s, events, refs=refs, songs=songs, track_ids=track_ids)


async def _album_records(s: AsyncSession, kept: Sequence[Subject], seen: set[str]) -> list[SubjectView]:
    """Tie all catalog/library refs of a release (`ref:<release_id>`, `ref:dz:...`, `ref:ym:...`, `ref:lib:<album_id>`)
    so album likes and unlikes stay consistent regardless of which address or edition opened the album."""
    pairs = [set(x.aliases or ()) for x in kept if x.target_type == "album"]
    expanded = set(seen)
    changed = True
    while changed:
        changed = False
        for pair in pairs:
            if pair & expanded and not pair <= expanded:
                expanded |= pair
                changed = True
    refs = {a[4:] for a in expanded if a.startswith("ref:")}
    if not refs:
        return []
    rel_ids = {int(r) for r in refs if r.isdecimal()}
    lib_ids = {int(r[4:]) for r in refs if r.startswith("lib:") and r[4:].isdecimal()}
    ext_refs = {r for r in refs if ":" in r and not r.startswith("lib:")}
    if ext_refs:
        rel_ids.update((await s.execute(
            select(CatalogReleaseRef.release_id).where(CatalogReleaseRef.ref == any_(literal(list(ext_refs))))
        )).scalars())
    if lib_ids:
        rel_ids.update((await s.execute(
            select(CatalogRelease.id).where(CatalogRelease.album_id == any_(literal(list(lib_ids))))
        )).scalars())
    if not rel_ids:
        return []
    # Follow merged_into_id and edition_of_id chains using lightweight Core tuples (skipping large `album_json`).
    rel_cols = (CatalogRelease.id, CatalogRelease.merged_into_id, CatalogRelease.edition_of_id, CatalogRelease.album_id)
    rows = (await s.execute(select(*rel_cols).where(CatalogRelease.id == any_(literal(list(rel_ids)))))).all()
    by_id: dict[int, tuple[int | None, int | None, int | None]] = {
        int(rid): (merged, ed, alb) for rid, merged, ed, alb in rows
    }
    frontier = {
        t for merged, ed, _alb in by_id.values() for t in (merged, ed) if t and t not in by_id
    }
    while frontier:
        more = (await s.execute(select(*rel_cols).where(CatalogRelease.id == any_(literal(list(frontier)))))).all()
        for rid, merged, ed, alb in more:
            by_id[int(rid)] = (merged, ed, alb)
        frontier = {
            t for _rid, merged, ed, _alb in more for t in (merged, ed) if t and t not in by_id
        }
    all_ids = list(by_id)
    # Also include releases merged into or attached as editions of any of these roots.
    related_in = (await s.execute(
        select(*rel_cols).where(
            or_(CatalogRelease.merged_into_id == any_(literal(all_ids)), CatalogRelease.edition_of_id == any_(literal(all_ids)))
        )
    )).all()
    for rid, merged, ed, alb in related_in:
        by_id[int(rid)] = (merged, ed, alb)
    all_ids = list(by_id)

    def root_of(rid: int) -> int:
        seen_ids: set[int] = set()
        cur = rid
        while cur not in seen_ids and (row := by_id.get(cur)) is not None:
            merged, ed, _alb = row
            nxt = merged if merged in by_id else (ed if ed in by_id else None)
            if nxt is None:
                break
            seen_ids.add(cur)
            cur = nxt
        return cur

    groups: dict[int, set[str]] = {}
    for rid, (_merged, _ed, alb) in by_id.items():
        rt = root_of(rid)
        g = groups.setdefault(rt, set())
        g.add(f"ref:{rid}")
        if alb is not None:
            g.add(f"ref:lib:{alb}")
    for ref, rid in (await s.execute(
        select(CatalogReleaseRef.ref, CatalogReleaseRef.release_id).where(CatalogReleaseRef.release_id == any_(literal(all_ids)))
    )).all():
        groups.setdefault(root_of(rid), set()).add(f"ref:{ref}")
    return [
        SubjectView(target_type="album", canonical_key=f"ref:{rt}", ref=str(rt), aliases=sorted(group), data={})
        for rt, group in groups.items() if len(group) > 1
    ]


async def _artist_records(s: AsyncSession, kept: Sequence[Subject], seen: set[str]) -> list[list[str]]:
    """The records of the artists these names come to (`artists.records`): a name a kept pair ties to another is
    followed too, and a record of an artist found leads on in turn, until nothing new comes. Given at the end in
    one reading, in the order the library keeps them (the last subject of a thing is what `fold` tells it by)."""
    pairs = [set(x.aliases or ()) for x in kept if x.target_type == "artist"]
    asked: set[str] = set()
    while True:
        seen |= {a for pair in pairs if pair & seen for a in pair}
        new = {a[4:] for a in seen if a.startswith("ref:")} - asked
        if not new:
            return await artists.records(s, asked)
        asked |= new
        seen |= {f"ref:{r}" for group in await artists.records(s, new) for r in group}


async def _track_subjects(s: AsyncSession, events: Iterable[Any] = (), *, refs: Iterable[str] = (),
                          songs: Iterable[str] = (), track_ids: Iterable[int] = ()) -> list[SubjectView]:
    """The names of the tracks these events, `refs` and `songs` speak of (`subjects_of`), read from the library."""

    out: list[SubjectView] = []
    ids: set[int] = {tid for tid in track_ids if tid}
    refs, songs = {x for x in refs if x}, {x for x in songs if x}
    for e in events:
        if (e.target_type or "track") != "track":
            continue
        if getattr(e, "track_id", None):
            ids.add(e.track_id)
        if e.ref:
            refs.add(e.ref)
        if nd := getattr(e, "nd_song_id", None):
            songs.add(nd)

    ref_list = list(refs)
    song_list = list(songs)
    if ref_list:
        ids.update((await s.execute(select(Track.id).where(Track.ref == any_(literal(ref_list))))).scalars())
        ids.update((await s.execute(select(TrackCatalogRef.track_id).where(TrackCatalogRef.ref == any_(literal(ref_list))))).scalars())
    if song_list:
        ids.update((await s.execute(select(TrackFile.track_id).where(TrackFile.nd_song_id == any_(literal(song_list))))).scalars())
    tracks: dict[int, tuple] = {}
    files: dict[int, list[str]] = {}
    extra_refs: dict[int, set[str]] = {}
    id_list = list(ids)
    if id_list:
        for row in (await s.execute(select(Track.id, Track.ref, Track.title, Track.artist, Track.duration_s)
                                    .where(Track.id == any_(literal(id_list))))).all():
            tracks[row[0]] = row
        for track_id, song in (await s.execute(select(TrackFile.track_id, TrackFile.nd_song_id).where(
                TrackFile.track_id == any_(literal(id_list)), TrackFile.nd_song_id.is_not(None))
                .order_by(TrackFile.main, TrackFile.id))).all():
            files.setdefault(track_id, []).append(song)
        for track_id, cref in (await s.execute(
            select(TrackCatalogRef.track_id, TrackCatalogRef.ref).where(TrackCatalogRef.track_id == any_(literal(id_list)))
        )).all():
            extra_refs.setdefault(track_id, set()).add(cref)
    for track_id, ref, title, artist, duration in tracks.values():
        own = files.get(track_id, [])
        all_refs = {*(extra_refs.get(track_id, set())), *([ref] if ref else [])}
        names = [f"t:{track_id}", *(f"ref:{r}" for r in all_refs), *(f"nd:{x}" for x in own)]
        data = {k: v for k, v in (("title", title), ("artist", artist), ("duration_s", duration)) if v}
        out.append(SubjectView(target_type="track", canonical_key=f"t:{track_id}", ref=ref,
                               nd_id=own[-1] if own else None,  # the main file's song (the last) is the one that plays
                               aliases=sorted(set(names)), data=data))
    return out


async def name_track(s: AsyncSession, target: FavoriteTarget) -> None:
    """Fill in what the target does not say of its track: given the Hub's id — the catalog ref and the Navidrome
    song it has; given those — the Hub's id, if the Hub knows the track."""
    if target.track_id:
        names = await registry.names_of(s, target.track_id)
        if names is None:
            raise HTTPException(404, "Хаб не знает этот трек")
        target.ref, target.nd_song_id = target.ref or names[0], target.nd_song_id or names[1]
    else:
        target.track_id = await registry.id_of(s, target.ref, target.nd_song_id)


async def nd_artist_id(s: AsyncSession, nd: Any, name: str, ref: str | None = None) -> str | None:
    """The artist's id in Navidrome: there the artist is under the name the Hub writes in the files — its own name
    for them, whatever a catalog or a transfer calls them («Auktyon» is «Аукцыон» there). The one artist of that name
    in Navidrome's search, or none."""

    people = await artists.reader(s, [name], [ref])
    known = people.artist(name, ref)
    want = known[1] if known else name
    found = (await nd.search3(want, song_count=0, artist_count=5)).get("artist", [])
    same = [a for a in found if artists.key(a.get("name")) == artists.key(want)]
    return same[0].get("id") if len(same) == 1 else None


async def remember(s: AsyncSession, target: FavoriteTarget, *, extra_aliases: Iterable[str] = ()) -> Subject:
    """Keep the verified names of an album or an artist together. A track is not kept here (`subjects_of`): what
    is known of it is told, nothing is written."""
    typ = target.target_type
    if typ == "track":
        known = await _track_subjects(s, refs=[target.ref or ""], songs=[target.nd_song_id or ""])
        return known[0] if known else SubjectView(
            target_type=typ, canonical_key=min(aliases(target)), ref=target.ref, nd_id=target.nd_song_id,
            aliases=sorted(aliases(target)), data=subject_data(target.target_data))
    keys = aliases(target) | set(extra_aliases)
    # Usually one indexed hit; JSON aliases also retain replaced ND song ids.
    subjects = list((await s.execute(select(FavoriteSubject).where(FavoriteSubject.target_type == typ))).scalars())
    matches = [x for x in subjects if keys.intersection(x.aliases or [])]
    data: dict[str, Any] = {}
    for x in matches:
        keys.update(x.aliases or [])
        data.update(x.data or {})
    data = subject_data({**data, **(target.target_data or {})})
    if matches:
        row = matches[0]
        for other in matches[1:]:
            row.ref, row.nd_id = row.ref or other.ref, row.nd_id or other.nd_id
            await s.delete(other)
    else:
        row = FavoriteSubject(target_type=typ, canonical_key=min(keys), aliases=[], data={})
        s.add(row)
    if target.ref and (not row.ref or target.ref.startswith("artist:") or target.ref.isdecimal()
                       or row.ref.startswith("file:")):
        row.ref = target.ref
    # A snapshot can still contain an old replaced song: observing that alias alone
    # must not move the canonical library id back from the verified replacement.
    if nd_id := getattr(target, ND_FIELDS[typ]):
        if not row.nd_id or target.ref or extra_aliases:
            row.nd_id = nd_id
    row.aliases, row.data, row.enriched_at = sorted(keys), data, utcnow()
    await s.flush()
    return row


async def record(s: AsyncSession, user_id: int, target: FavoriteTarget, liked: bool, *,
                 operation: str | None = None, ts: datetime | None = None, client: str = "hub",
                 context: str | None = None, reverts_event_id: str | None = None,
                 mirror_pending: bool = False, normalize: bool = True, event_id: str | None = None) -> PlayEvent:
    target = target.model_copy()
    if target.target_type == "track":
        target.ref, target.nd_song_id = await Ids(s).complete(target.ref, target.nd_song_id)
        await name_track(s, target)
    if target.target_type == "track":
        # the same name for a track before it has a file and after: its catalog ref, if it has one
        name = (f"ref:{target.ref}" if target.ref else f"nd:{target.nd_song_id}" if target.nd_song_id
                else f"t:{target.track_id}")
    else:
        name = (await remember(s, target)).canonical_key
    eid = event_id or decision_id(operation or uuid.uuid4().hex, target.target_type, name)
    now = utcnow()
    await s.execute(insert(PlayEvent).values(
        **target.model_dump(), user_id=user_id, event_id=eid, ts=event_time(ts or now, now) if normalize else ts or now,
        kind="like" if liked else "unlike", client=client, context=context, received_at=now,
        reverts_event_id=reverts_event_id, mirror_pending=mirror_pending).on_conflict_do_nothing())
    return (await s.execute(select(PlayEvent).where(PlayEvent.user_id == user_id, PlayEvent.event_id == eid))).scalar_one()


def target_of(state: State) -> FavoriteTarget:
    return FavoriteTarget(target_type=state.target_type, ref=state.ref,
                          **{ND_FIELDS[state.target_type]: state.nd_id}, target_data=state.data)


async def command(s: AsyncSession, user: User, targets: list[FavoriteTarget], *, liked: bool,
                  operation: str | None = None, ts: datetime | None = None, client: str = "pwa",
                  context: str | None = None, nd=None) -> list[PlayEvent]:
    """Each successful chunk is journaled immediately; callers may commit successes before reporting failure."""
    own_nd = nd is None
    nd = nd or auth.user_navidrome(user)
    operation = operation or uuid.uuid4().hex
    events = []
    try:
        # Chunk by type so a partial network failure never claims unperformed objects.
        for typ in ND_FIELDS:
            group = [t.model_copy() for t in targets if t.target_type == typ]
            event_ids = {id(t): operation if len(targets) == 1 else decision_id(operation, typ, min(aliases(t)))
                         for t in group}
            for t in group:
                if typ == "track":
                    t.ref, t.nd_song_id = await Ids(s).complete(t.ref, t.nd_song_id)
                    await name_track(s, t)
            active = []
            states = None  # what is liked now: told once for the whole group, not anew for each of its targets
            for target in group:
                subject = await remember(s, target)
                if not getattr(target, ND_FIELDS[typ]) and subject.nd_id:
                    setattr(target, ND_FIELDS[typ], subject.nd_id)
                eid = event_ids[id(target)]
                previous = (await s.execute(select(PlayEvent).where(
                    PlayEvent.user_id == user.id, PlayEvent.event_id == eid))).scalar_one_or_none()
                if previous:
                    events.append(previous)
                    continue  # Retried old commands must not undo a newer decision in Navidrome.
                at = event_time(ts or utcnow())
                if states is None:
                    states = await snapshot(s, user.id)
                current = next((x for x in states.values() if x.target_type == typ and
                    ((x.ref and x.ref == target.ref) or (target.ref and f"ref:{target.ref}" in x.aliases)
                     or (x.nd_id and x.nd_id == getattr(target, ND_FIELDS[typ]))
                     or (target.track_id and f"t:{target.track_id}" in x.aliases))), None)
                if current and current.event.ts > at:
                    events.append(await record(s, user.id, target, liked, ts=at, event_id=eid,
                                               client=client, context=context))
                    states = None  # the journal changed
                    continue  # Delayed commands enter history without overwriting the live mirror.
                active.append(target)
            group = active
            for start in range(0, len(group), 200):
                chunk = group[start:start + 200]
                ids = list(dict.fromkeys(getattr(t, ND_FIELDS[typ]) for t in chunk if getattr(t, ND_FIELDS[typ])))
                if ids:
                    await (nd.star if liked else nd.unstar)(**{typ + "_ids" if typ != "track" else "song_ids": ids})
                for target in chunk:
                    events.append(await record(s, user.id, target, liked, operation=operation, ts=ts,
                                               client=client, context=context,
                                               event_id=event_ids[id(target)],
                                               mirror_pending=not bool(getattr(target, ND_FIELDS[typ]))))
                    if not liked and typ == "track" and target.ref:
                        await clear_pending(s, user.id, target.ref)
    finally:
        if own_nd:
            await nd.aclose()
    return events


async def clear_pending(s: AsyncSession, user_id: int, ref: str):
    """♥ taken off a catalog track: an import that brought it as liked no longer downloads it for that."""

    await unlike_refs(s, user_id, [ref])


async def imported_targets(s: AsyncSession, user_id: int) -> set[tuple[str, str]]:
    """All known import provenance, including old album/artist imports conservatively matched by catalog ref."""
    keys: set[tuple[str, str]] = set()
    imports = (await s.execute(select(Import.id, Import.options_json).where(Import.user_id == user_id))).all()
    if not imports:
        return keys
    imp_ids = [int(imp_id) for imp_id, _ in imports]
    for _imp_id, opts_json in imports:
        opts = opts_json or {}
        for typ, opt in (("track", "liked"), ("album", "liked_album_ids"), ("artist", "liked_artist_ids")):
            keys.update((typ, f"nd:{x}") for x in opts.get(opt, []))
    rows = (await s.execute(select(ImportItem.ref, ImportCollection.kind).join(
        ImportCollection, ImportCollection.id == ImportItem.collection_id).where(
        ImportItem.import_id == any_(literal(imp_ids)), ImportCollection.selected.is_(True),
        ImportCollection.kind.in_(("likes", "albums", "artists")), ImportItem.ref.is_not(None)))).all()
    kinds = {"likes": "track", "albums": "album", "artists": "artist"}
    keys.update((kinds[k], f"ref:{r}") for r, k in rows)
    return keys


# --- «Любимое» -------------------------------------------------------------------------------------------------


def parse_time(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt
    except (ValueError, TypeError):
        return None
