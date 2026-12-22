"""Who an artist is — whatever the name is written as, whichever page of a catalog it is.

An artist (`Artist`) is somebody the Hub knows, with one name everyone sees. Who a track or an album is by is said
by links to artists (`TrackArtist`, `AlbumArtist`), in the order of the credits; the lines written in the rows and
in the files' tags («ЛСП, Pharaoh») are those artists' names, so a new name, or two artists found to be one,
rewrites the lines of exactly their music (`editor.rewrite`, a job) — nobody else's, whatever they are called.

An artist is told in two ways, and they are kept apart:

* by a catalog's own record of them (`ArtistRef`: "dz:8874422") — exact. A catalog may keep several records of
  one artist (the old releases under «LSP», the new under «ЛСП»): each is tied to the artist here, and their page
  is drawn of all of them. A record is tied by itself only when it is the first the artist has; a second record
  under a name the artist is spelt by may as well be a namesake's, so it becomes an artist of its own, and the Hub
  only says the two look alike (`suggestions`) — a listener joins them (`merge`) or says «это другой».
* by a bare spelling (`ArtistName`: a dictionary, one artist per spelling, the letters' case aside) — for music
  that says only a name: an uploaded file, a line typed by hand. A namesake of whoever holds a spelling is still
  an artist, with that very name: only bare text of that spelling is not taken for them.

A side project is not a spelling: «M00NCHILD» has releases of its own and stays an artist of its own — the two are
only linked (`ArtistLink`), and the projects of one person are one group.

What else a track is called (`TrackName`) is `app/library/track_names.py`.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.catalog.cache import drop_artist_pages
from app.catalog.credits import contains_multiple_credits
from app.catalog.models import numeric_id
from app.library.credits import composite, split_artists
from app.matching.normalize import normalize_title
from app.matching.search_keys import fold_text
from app.models.artists import AlbumArtist, Artist, ArtistApart, ArtistLink, ArtistName, ArtistRef, TrackArtist
from app.models.base import utcnow
from app.models.library import Album, Track, TrackCard, TrackCatalogRef


class Taken(Exception):
    """The spelling is another artist's: the two may be one (`artist_id`, `name`)."""

    def __init__(self, artist_id: int, name: str):
        super().__init__(name)
        self.artist_id, self.name = artist_id, name


def key(name: str | None) -> str:
    """What makes two spellings the same one: the letters' case and the spaces do not."""
    return " ".join((name or "").split()).casefold()


def fold(text: str | None) -> str:
    """A name as it reads in Latin letters, without punctuation: «Деньги не проблема» and «Den'gi ne problema»,
    «ЛСП» and «LSP» fold to the same."""
    return fold_text(text)


def _pair(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


# ---------------------------------------------------------------- who an artist is


async def holder(s: AsyncSession, name: str | None) -> Artist | None:
    """Whose a bare spelling is (none: nobody's yet)."""
    k = key(name)
    if not k:
        return None
    return (await s.execute(select(Artist).join(ArtistName, ArtistName.artist_id == Artist.id).where(ArtistName.key == k))).scalar_one_or_none()


async def by_ref(s: AsyncSession, ref: str | None) -> Artist | None:
    if not ref:
        return None

    if ref.startswith("artist:") and (ident := numeric_id(ref[7:])) is not None:
        return await by_id(s, ident)
    return (await s.execute(select(Artist).join(ArtistRef, ArtistRef.artist_id == Artist.id).where(ArtistRef.ref == ref))).scalar_one_or_none()


async def by_id(s: AsyncSession, ident: int) -> Artist | None:
    artist = await s.get(Artist, ident)
    return await s.get(Artist, artist.merged_into_id) if artist and artist.merged_into_id else artist


async def split_composites(s: AsyncSession) -> list[str]:
    """Artists made of a catalog's page of one artist with a guest («Flux Pavilion feat. Kata Kozma» of Yandex),
    before such a page was read as the two of them (`who`, `credits`): the page is nobody's record any more, and
    their tracks and albums are credited anew — to the artist and the guest. Left with nothing, they go with the
    rest (`forget_unused`). Returns their names."""
    found = [a for a in (await s.execute(select(Artist).where(Artist.merged_into_id.is_(None)))).scalars()
             if composite(a.name)]
    for a in found:
        await s.execute(delete(ArtistRef).where(ArtistRef.artist_id == a.id))
        tracks = (await s.execute(select(Track).join(TrackArtist, TrackArtist.track_id == Track.id)
                                  .where(TrackArtist.artist_id == a.id))).scalars().all()
        albums = (await s.execute(select(Album).join(AlbumArtist, AlbumArtist.album_id == Album.id)
                                  .where(AlbumArtist.artist_id == a.id))).scalars().all()
        await s.flush()
        for track in tracks:
            await credit_track(s, track)
        for album in albums:
            await credit_album(s, album)
    return [a.name for a in found]


UNUSED_AFTER = "1 day"  # an artist made this lately may be getting their tracks still (an import, a scan)


async def forget_unused(s: AsyncSession) -> list[str]:
    """The artists nothing is of any more: no track, no album, no catalog's record of them, nobody's like or follow
    of them, no artist joined into them. Their last tracks were deleted, folded into others or credited otherwise
    (or a credit was read whole once — «Shibayan feat.3L» — and read apart since): they are gone, with their names
    and pictures, and no longer offered as somebody to join («Это он — объединить», 0 треков). Returns their names."""
    gone = (await s.execute(text(f"""
        DELETE FROM artists a
        WHERE a.merged_into_id IS NULL AND a.created_at < now() - interval '{UNUSED_AFTER}'
          AND NOT EXISTS (SELECT 1 FROM track_artists x WHERE x.artist_id = a.id)
          AND NOT EXISTS (SELECT 1 FROM album_artists x WHERE x.artist_id = a.id)
          AND NOT EXISTS (SELECT 1 FROM artist_refs x WHERE x.artist_id = a.id)
          AND NOT EXISTS (SELECT 1 FROM artists m WHERE m.merged_into_id = a.id)
          AND NOT EXISTS (SELECT 1 FROM play_events e
                          WHERE e.target_type = 'artist' AND e.ref = 'artist:' || a.id)
        RETURNING a.name"""))).scalars().all()
    return list(gone)


async def profiles(s: AsyncSession, artist_id: int) -> list[str]:
    """The catalog's records of the artist, the first one tied first."""
    return list((await s.execute(select(ArtistRef.ref).where(ArtistRef.artist_id == artist_id).order_by(ArtistRef.tied_at, ArtistRef.ref))).scalars())


async def addresses(s: AsyncSession, refs: Iterable[str | None]) -> dict[str, str]:
    """A catalog's records -> the one each artist is addressed by: the first tied of that catalog's records of them.
    Whatever is said of an artist by a record — their page, a follow, a pick — is said at this one address, so
    the several records a catalog keeps of one artist never look like several artists. A record nobody is tied
    to is its own address."""
    refs = {r for r in refs if r}
    if not refs:
        return {}
    whose = dict((await s.execute(select(ArtistRef.ref, ArtistRef.artist_id).where(ArtistRef.ref.in_(refs)))).all())
    first: dict[tuple[int, str], str] = {}
    if whose:
        for id_, ref in (await s.execute(select(ArtistRef.artist_id, ArtistRef.ref).where(
                ArtistRef.artist_id.in_(set(whose.values()))).order_by(ArtistRef.tied_at, ArtistRef.ref))).all():
            first.setdefault((id_, ref.partition(":")[0]), ref)
    return {r: first[(whose[r], r.partition(":")[0])] if r in whose else r for r in refs}


async def records(s: AsyncSession, names: set[str]) -> list[list[str]]:
    """The verified catalog records of the artists these names — catalog records or Hub addresses (`artist:N`) —
    are of, each artist's followed by their Hub addresses (theirs and of those merged into them). An artist with
    one name only is left out: there is nothing to tie."""
    if not names:
        return []
    ids = {int(n.removeprefix("artist:")) for n in names if n.startswith("artist:") and n[7:].isdigit()}
    whose = set((await s.execute(select(ArtistRef.artist_id).where(ArtistRef.ref.in_(names)))).scalars())
    if ids:
        whose |= set((await s.execute(select(func.coalesce(Artist.merged_into_id, Artist.id))
                                      .where(Artist.id.in_(ids)))).scalars())
    if not whose:
        return []
    by: dict[int, list[str]] = {}
    for id_, ref in (await s.execute(select(ArtistRef.artist_id, ArtistRef.ref).where(ArtistRef.artist_id.in_(whose))
                                     .order_by(ArtistRef.tied_at, ArtistRef.ref))).all():
        by.setdefault(id_, []).append(ref)
    for ident, merged in (await s.execute(select(Artist.id, Artist.merged_into_id).where(
            or_(Artist.id.in_(whose), Artist.merged_into_id.in_(whose))).order_by(Artist.id))).all():
        by.setdefault(merged or ident, []).append(f"artist:{ident}")
    return [refs for refs in by.values() if len(refs) > 1]


async def _new(s: AsyncSession, name: str, source: str, *, spelling: bool) -> Artist:
    a = Artist(name=" ".join(name.split()))
    s.add(a)
    await s.flush()
    if spelling:
        s.add(ArtistName(artist_id=a.id, name=a.name, key=key(a.name), source=source))
        await s.flush()
    return a


async def who(s: AsyncSession, name: str | None, ref: str | None = None, source: str = "library", *,
              allow_name_match: bool = True) -> Artist | None:
    """The artist that a name — and, where a catalog said it, the catalog's record — stands for; somebody not met
    yet becomes an artist. None: neither was given.

    A record the Hub has tied says who it is, whatever the name. One not tied yet is the artist's of that
    spelling when they have no record in that catalog so far (their first there), and a new artist's otherwise —
    perhaps a namesake: a catalog that keeps two records under one name may well mean two artists."""
    a = await by_ref(s, ref)
    if a is not None:
        return a
    if whole := composite(name):
        # a catalog's page of one artist with a guest («Flux Pavilion feat. Kata Kozma» of Yandex) is not somebody
        # of its own, nor a record of the artist's (their own page is): it is the artist, by name
        return await who(s, whole[0], None, source, allow_name_match=allow_name_match)
    if not key(name):
        return None
    a = await holder(s, name)
    if ref is None:
        return a or await _new(s, name, source, spelling=True)
    if a is None:
        a = await _new(s, name, source, spelling=True)
    elif (not allow_name_match or ref.startswith("sp:")
          or any(r.partition(":")[0] == ref.partition(":")[0] for r in await profiles(s, a.id))):
        a = await _new(s, name, source, spelling=False)
    s.add(ArtistRef(ref=ref, artist_id=a.id))
    await s.flush()
    return a


async def whole(s: AsyncSession, ref: str | None, name: str | None = None) -> tuple[list[str], list[str]]:
    """Everything an artist is known by — every record a catalog keeps of them, and their name with every
    spelling — for the artist a record (or, with none, a name) stands for. What is said of an artist (they are
    not to be played, say) is said of all of this. Somebody the Hub does not know is what was given."""
    a = await by_ref(s, ref) if ref else await holder(s, name)
    if a is None:
        return ([ref] if ref else []), ([name] if name else [])
    refs = await profiles(s, a.id)
    spelt = (await s.execute(select(ArtistName.name).where(ArtistName.artist_id == a.id).order_by(ArtistName.id))).scalars().all()
    names_: list[str] = []
    for n in (a.name, *spelt):
        if key(n) not in {key(x) for x in names_}:
            names_.append(n)
    refs = list(dict.fromkeys([*refs, f"artist:{a.id}", *([ref] if ref else [])]))
    return refs, names_


class Reader:
    """Names as they are here, for what a catalog says (`reader`): nothing is made, nobody is tied."""

    def __init__(self, tied: dict[str, tuple[int, str]], held: dict[str, tuple[int, str, set[str]]]):
        self.tied, self.held = tied, held  # `held`: spelling -> (artist, name, the catalogs they have a record in)

    def artist(self, name: str | None, ref: str | None = None) -> tuple[int, str] | None:
        """(the artist's id, their name) for a name and the catalog's record of them; None: not somebody known —
        or a record not tied, under a spelling of an artist who has a record of their own in that catalog (a
        namesake, perhaps)."""
        if ref and ref in self.tied:
            return self.tied[ref]
        if whole := composite(name):  # a catalog's page of an artist with a guest: the artist's
            return self.artist(whole[0])
        hit = self.held.get(key(name))
        if hit is None or (ref and ref.partition(":")[0] in hit[2]):
            return None
        return hit[0], hit[1]

    def name(self, name: str | None, ref: str | None = None) -> str | None:
        hit = self.artist(name, ref)
        return hit[1] if hit else name

    def who(self, name: str | None, ref: str | None = None) -> str:
        """One person, whatever a catalog calls them: «artist:<id>» — an artist here, by the catalog's record of
        them or a spelling of theirs («Auktyon» of Spotify and «АукцЫон» of Yandex are «Аукцыон»); else the name
        read in Latin letters (`fold`). Every comparison of who made a release or a recording asks this, and only
        this: what is one artist here is one, wherever their names part."""
        if hit := self.artist(name, ref):
            return f"artist:{hit[0]}"
        if whole := composite(name):
            name = whole[0]
        folded = fold(name)
        return f"name:{folded}" if folded else ""

    def main(self, o: Any) -> str:
        """Who a release or a track is first of all (its catalog's main artist)."""
        return self.who(getattr(o, "artist", None), getattr(o, "artist_ref", None))

    def credited(self, o: Any) -> set[str]:
        """Everyone a release or a track is credited to: its main artist, the others it names (with their records
        where the catalog gave them), the guests in its title («(feat. X)»)."""

        names = list(getattr(o, "artists", None) or [])
        refs = list(getattr(o, "artist_refs", None) or [])
        out = {self.main(o)}
        out.update(self.who(n, refs[i] if i < len(refs) else None) for i, n in enumerate(names))
        out.update(self.who(n) for n in normalize_title(getattr(o, "title", "") or "").featured)
        return out - {""}


NOBODY_KNOWN = Reader({}, {})  # nobody here: names only, read in Latin letters


async def reader(s: AsyncSession, names_: Iterable[str | None], refs: Iterable[str | None] = ()) -> Reader:
    keys: set[str] = set()
    for n in names_:
        if n:
            keys.add(key(n))
            if whole := composite(n):  # read as its artist (`Reader.artist`)
                keys.add(key(whole[0]))
    keys -= {""}
    refs = {r for r in refs if r}
    tied = {r: (i, n) for r, i, n in (await s.execute(
        select(ArtistRef.ref, Artist.id, Artist.name).join(Artist, Artist.id == ArtistRef.artist_id).where(ArtistRef.ref.in_(refs)))).all()} if refs else {}
    held: dict[str, tuple[int, str, set[str]]] = {}
    if keys:
        rows = (await s.execute(select(ArtistName.key, Artist.id, Artist.name).join(Artist, Artist.id == ArtistName.artist_id).where(ArtistName.key.in_(keys)))).all()
        catalogs: dict[int, set[str]] = {}
        if rows:
            for i, r in (await s.execute(select(ArtistRef.artist_id, ArtistRef.ref).where(ArtistRef.artist_id.in_({i for _, i, _ in rows})))).all():
                catalogs.setdefault(i, set()).add(r.partition(":")[0])
        held = {k: (i, n, catalogs.get(i, set())) for k, i, n in rows}
    return Reader(tied, held)


async def spellings(s: AsyncSession, artist_id: int) -> set[str]:
    """Every name the artist is known by here, as compared (`key`): their own, and the others they were found under."""
    out = set(await s.scalars(select(ArtistName.key).where(ArtistName.artist_id == artist_id)))
    if (a := await s.get(Artist, artist_id)) is not None:
        out.add(key(a.name))
    return out


async def reader_of(s: AsyncSession, things: Iterable[Any]) -> Reader:
    """The `Reader` of everyone credited on these releases and their tracks."""
    names: list[str | None] = []
    refs: list[str | None] = []
    for o in things:
        for x in (o, *(getattr(o, "tracks", None) or [])):
            names += [getattr(x, "artist", None), *(getattr(x, "artists", None) or [])]
            refs += [getattr(x, "artist_ref", None), *(getattr(x, "artist_refs", None) or [])]
    return await reader(s, names, refs)


def put_right(o: Any, r: Reader) -> None:
    """What a catalog says of a track or an album, in the artists' names here."""
    main_ref = getattr(o, "artist_ref", None)
    main = getattr(o, "artist", None)
    if isinstance(main, str):
        o.artist = r.name(main, main_ref)
        if hasattr(o, "hub_artist_id") and (hit := r.artist(main, main_ref)):
            o.hub_artist_id = hit[0]
        own = getattr(o, "album_artist", None)
        if isinstance(own, str):
            o.album_artist = r.name(own, main_ref if key(own) == key(main) else None)
    names_ = getattr(o, "artists", None)
    if isinstance(names_, list) and names_:
        refs = list(getattr(o, "artist_refs", None) or [])
        refs += [None] * (len(names_) - len(refs))
        if hasattr(o, "hub_artist_ids"):
            o.hub_artist_ids = [hit[0] if isinstance(n, str) and (hit := r.artist(n, ref)) else None
                                for n, ref in zip(names_, refs, strict=False)]
        o.artists = [r.name(n, ref) if isinstance(n, str) else n for n, ref in zip(names_, refs, strict=False)]


# ---------------------------------------------------------------- who the music is by


def beside(names_: list[str] | None, refs: list[str | None] | None) -> dict[str, str]:
    """Spelling (as `key`) -> the catalog's record that stands beside it. The records stand beside the names one to
    one, or say nothing: a list of another length is of other names (a service's names by the catalog's records),
    and would give an artist somebody else's record."""
    names_, refs = names_ or [], refs or []
    return {key(n): r for n, r in zip(names_, refs, strict=True) if n and r} if len(names_) == len(refs) else {}


def refs_of(catalog: dict[str, Any] | None) -> dict[str, str]:
    """Spelling (as `key`) -> the catalog's record, as the catalog's word of a track says."""
    c = catalog or {}
    out = beside(c.get("artists"), c.get("artist_refs"))
    if c.get("artist") and c.get("artist_ref"):
        out.setdefault(key(c["artist"]), c["artist_ref"])
    return out


def credit_line(text: str | None, parts: list[str], theirs: list[Artist]) -> str:
    """A line of credits in the artists' names; one that names them rightly already stays as it was written."""
    if all(a.name == p for a, p in zip(theirs, parts, strict=False)):
        return (text or "").strip()
    out: list[str] = []
    for a in theirs:
        if key(a.name) not in {key(x) for x in out}:
            out.append(a.name)
    return ", ".join(out)


async def credits(s: AsyncSession, text: str | None, refs: dict[str, str] | None = None, source: str = "library",
                  *, names: list[str] | None = None,
                  profile_refs: list[str | None] | None = None) -> tuple[str, list[Artist]]:
    """Who a line of credits names, and the line in their names. `refs`: the catalog's records by spelling."""
    parts = names or split_artists(text)
    addresses = profile_refs if profile_refs and len(profile_refs) == len(parts) else [
        (refs or {}).get(key(p)) for p in parts
    ]
    # a catalog's page of an artist with a guest (not tied to anybody here) is the two of them: the artist, then
    # the guest — each once in the line
    if any(composite(p) for p in parts):
        pairs: list[tuple[str, str | None]] = []
        for p, ref in zip(parts, addresses, strict=True):
            whole = composite(p)
            pairs += ([(n, None) for n in (whole[0], *whole[1])] if whole and await by_ref(s, ref) is None
                      else [(p, ref)])
        seen: set[str] = set()
        pairs = [(n, ref) for n, ref in pairs if not (key(n) in seen or seen.add(key(n)))]
        parts, addresses = [n for n, _ in pairs], [ref for _, ref in pairs]
    theirs = [a for a in [await who(s, p, ref, source) for p, ref in zip(parts, addresses, strict=True)] if a is not None]
    if len(theirs) != len(parts) or not parts:
        return (text or "").strip(), theirs
    return credit_line(text, parts, theirs), theirs


async def _set(s: AsyncSession, table: Any, column: Any, owner_id: int, theirs: list[Artist]) -> None:
    await s.execute(delete(table).where(column == owner_id))
    seen: set[int] = set()
    for a in theirs:
        if a.id not in seen:
            s.add(table(**{column.key: owner_id, "position": len(seen), "artist_id": a.id}))
            seen.add(a.id)
    await s.flush()


async def credit_track(s: AsyncSession, track: Track, theirs: list[Artist] | None = None,
                       *, credited: list[str] | None = None) -> None:
    """Say who the track is by — as given, or as its line and the catalog's word of it tell."""
    if theirs is None:
        catalog = track.catalog or {}
        names = (catalog.get("artists") or credited) if track.renamed_at is None else None
        refs = catalog.get("artist_refs") if names else None
        if refs and not refs[0] and key(names[0]) == key(catalog.get("artist")):
            refs = [catalog.get("artist_ref"), *refs[1:]]
        _, theirs = await credits(s, track.artist, refs_of(catalog), names=names,
                                  profile_refs=refs)
    await _set(s, TrackArtist, TrackArtist.track_id, track.id, theirs)
    await s.execute(update(TrackCard).where(TrackCard.track_id == track.id)
                    .values(dirty=True, gen=TrackCard.gen + 1))


async def track_credits(s: AsyncSession, track_ids: Iterable[int]) -> dict[int, list[Artist]]:
    ids = set(track_ids)
    out: dict[int, list[Artist]] = {}
    if ids:
        rows = await s.execute(select(TrackArtist.track_id, Artist).join(Artist).where(
            TrackArtist.track_id.in_(ids)).order_by(TrackArtist.track_id, TrackArtist.position))
        for track_id, artist in rows:
            out.setdefault(track_id, []).append(artist)
    return out


async def complete_track_credits(s: AsyncSession, track: Track, existing: list[Artist] | None = None,
                                 *, catalog: dict[str, Any] | None = None) -> list[Artist]:
    """Add identified catalog credits to an existing track, in catalog order after its saved credits."""
    if track.renamed_at is not None:
        return existing or []
    catalog = catalog or track.catalog or {}
    names, refs = catalog.get("artists") or [], catalog.get("artist_refs") or []
    if len(names) != len(refs) or len(set(r for r in refs if r)) < 2:
        return existing or []
    catalog_ref = catalog.get("ref")
    if not catalog_ref or (catalog_ref != track.ref and await s.scalar(select(TrackCatalogRef.ref).where(
            TrackCatalogRef.track_id == track.id, TrackCatalogRef.ref == catalog_ref)) is None):
        return existing or []
    if track.isrc and catalog.get("isrc") and track.isrc.upper() != catalog["isrc"].upper():
        return existing or []
    if existing is None:
        existing = (await track_credits(s, [track.id])).get(track.id, [])
    known = (await reader(s, [], refs)).tied
    saved = {a.id for a in existing}
    if existing and not any(ident in saved for ident, _ in known.values()):
        return existing
    additions = []
    for name, ref in zip(names, refs, strict=True):
        if not (name and ref) or (ref in known and known[ref][0] in saved):
            continue
        artist = await who(s, name, ref, "catalog", allow_name_match=False)
        if artist is not None and artist.id not in saved:
            additions.append(artist)
            saved.add(artist.id)
    if additions:
        existing = [*existing, *additions]
        await credit_track(s, track, existing)
    return existing


def trusted_track_credits(track: Track, credits: list[Artist]) -> list[Artist]:
    """An old punctuation split cannot override a catalog's single identified artist."""

    word = track.catalog or {}
    names = word.get("artists") or []
    if (track.renamed_at is None and len(names) == 1 and word.get("artist_ref")
            and contains_multiple_credits(names[0], [a.name for a in credits])):
        return []
    return credits


def put_track_credits(out: Any, track: Track, credits: list[Artist]) -> None:
    credits = trusted_track_credits(track, credits)
    if not credits:
        return
    refs = {i: r for i, r in zip(out.hub_artist_ids, out.artist_refs, strict=False) if i is not None and r}
    if out.hub_artist_id and out.artist_ref:
        refs.setdefault(out.hub_artist_id, out.artist_ref)
    out.artists = [a.name for a in credits]
    out.artist = ", ".join(out.artists)
    out.hub_artist_ids = [a.id for a in credits]
    out.artist_refs = [refs.get(a.id) for a in credits]
    out.hub_artist_id, out.artist_ref = out.hub_artist_ids[0], out.artist_refs[0]


async def credit_album(s: AsyncSession, album: Album, theirs: list[Artist] | None = None) -> None:
    if theirs is None:
        _, theirs = await credits(s, album.album_artist)
    await _set(s, AlbumArtist, AlbumArtist.album_id, album.id, theirs)


async def seed(s: AsyncSession) -> int:
    """Every track and album of the library says who it is by (run when the Hub starts: it heals what was made
    before the links, and costs nothing once all are said)."""
    n = 0
    said = select(TrackArtist.track_id).where(TrackArtist.track_id == Track.id).exists()
    for t in (await s.execute(select(Track).where(~said, Track.artist != ""))).scalars().all():
        await credit_track(s, t)
        n += 1
    said = select(AlbumArtist.album_id).where(AlbumArtist.album_id == Album.id).exists()
    for a in (await s.execute(select(Album).where(~said, Album.album_artist != ""))).scalars().all():
        # an album is by whom its tracks say, where they name the same artist
        own = (await s.execute(
            select(Artist).join(TrackArtist, TrackArtist.artist_id == Artist.id).join(Track, Track.id == TrackArtist.track_id)
            .where(Track.album_id == a.id))).scalars().all()
        by = {key(x.name): x for x in own}
        parts = split_artists(a.album_artist)
        theirs = [by.get(key(p)) or await who(s, p) for p in parts]
        await credit_album(s, a, [x for x in theirs if x is not None])
        n += 1
    return n


# ---------------------------------------------------------------- an artist's card


async def linked_ids(s: AsyncSession, artist_id: int) -> set[int]:
    """The other projects of who the artist is: everyone linked to them, straight or through another project —
    the projects of one person are one group, whichever two of them were named together."""
    near: dict[int, set[int]] = {}
    for low, high in (await s.execute(select(ArtistLink.low_id, ArtistLink.high_id))).all():
        near.setdefault(low, set()).add(high)
        near.setdefault(high, set()).add(low)
    seen, todo = {artist_id}, [artist_id]
    while todo:
        for i in near.get(todo.pop(), ()):
            if i not in seen:
                seen.add(i)
                todo.append(i)
    return seen - {artist_id}


async def _apart(s: AsyncSession, artist_id: int) -> set[int]:
    rows = (await s.execute(select(ArtistApart.low_id, ArtistApart.high_id).where(or_(ArtistApart.low_id == artist_id, ArtistApart.high_id == artist_id)))).all()
    return {x for r in rows for x in r if x != artist_id}


async def suggestions(s: AsyncSession, artist: Artist) -> list[Artist]:
    """Artists that look like this one: a name of theirs reads the same in Latin letters. Not the ones linked as
    projects, nor those a listener said are somebody else."""
    mine_rows = (await s.scalars(select(ArtistName.folded).where(ArtistName.artist_id == artist.id))).all()
    mine = {f for f in (*mine_rows, artist.folded or fold(artist.name)) if f}
    if not mine:
        return []
    skip = {artist.id} | await linked_ids(s, artist.id) | await _apart(s, artist.id)
    by_name = (await s.scalars(select(ArtistName.artist_id).where(ArtistName.folded.in_(mine)))).all()
    by_artist = (await s.scalars(select(Artist.id).where(Artist.merged_into_id.is_(None), Artist.folded.in_(mine)))).all()
    ids = ({*by_name, *by_artist}) - skip
    return list((await s.execute(select(Artist).where(Artist.id.in_(ids)).order_by(Artist.name))).scalars()) if ids else []


async def find(s: AsyncSession, q: str, limit: int = 12) -> list[dict[str, Any]]:
    """Artists by any spelling, read in Latin letters too."""
    want = fold(q)
    if not want:
        return []
    by_name = (await s.execute(
        select(ArtistName.artist_id, ArtistName.name, Artist.name, ArtistName.folded)
        .join(Artist, Artist.id == ArtistName.artist_id)
        .where(ArtistName.folded.contains(want, autoescape=True))
    )).all()
    by_artist = (await s.execute(
        select(Artist.id, Artist.name, Artist.name, Artist.folded)
        .where(Artist.merged_into_id.is_(None), Artist.folded.contains(want, autoescape=True))
    )).all()
    rows = [*by_name, *by_artist]
    out: dict[int, dict[str, Any]] = {}
    for i, _name, main, _folded in sorted(rows, key=lambda r: (not r[3].startswith(want), len(r[1]))):
        if i not in out:
            out[i] = {"id": i, "name": main}
            if len(out) >= limit:
                break
    return list(out.values())


# ---------------------------------------------------------------- what a listener changes


def _journal(s: AsyncSession, user_id: int | None, artist_id: int, changes: dict[str, list[Any]]) -> None:
    audit.record_edit(s, "artist", artist_id, changes, user_id=user_id)


async def add_name(s: AsyncSession, user_id: int | None, artist: Artist, name: str) -> ArtistName:
    """One more spelling of the artist. `Taken`: it is somebody else's here — the two may be joined."""
    name = " ".join(name.split())
    if not name:
        raise ValueError("Пустое написание")
    row = (await s.execute(select(ArtistName).where(ArtistName.key == key(name)))).scalar_one_or_none()
    if row is not None:
        if row.artist_id == artist.id:
            if row.name != name:
                old_name = row.name
                row.name = name
                _journal(s, user_id, artist.id, {"name": [old_name, name]})
                if row.key == key(artist.name) and artist.name != name:
                    _journal(s, user_id, artist.id, {"main": [artist.name, name]})
                    artist.name = name
                    await drop_artist_pages(s, artist.id)
                await s.flush()
            return row
        other = await s.get(Artist, row.artist_id)
        raise Taken(row.artist_id, other.name if other else name)
    row = ArtistName(artist_id=artist.id, name=name, key=key(name), source="manual")
    s.add(row)
    _journal(s, user_id, artist.id, {"name": [None, name]})
    await s.flush()
    return row


async def set_main(s: AsyncSession, user_id: int | None, artist: Artist, name_id: int) -> bool:
    """A spelling becomes the artist's name; their music is then rewritten in it (the caller queues `rewrite`)."""
    row = await s.get(ArtistName, name_id)
    if row is None or row.artist_id != artist.id:
        raise ValueError("У исполнителя нет такого написания")
    if row.name == artist.name:
        return False
    _journal(s, user_id, artist.id, {"main": [artist.name, row.name]})
    artist.name = row.name
    await drop_artist_pages(s, artist.id)
    await s.flush()
    return True


async def drop_name(s: AsyncSession, user_id: int | None, artist: Artist, name_id: int) -> Artist | None:
    """A spelling leaves the artist. One a listener wrote in is forgotten; one that came with music becomes an
    artist of its own again (returned) — what comes under it from now on is theirs; the music already the
    artist's stays so. The artist's own name stays."""
    row = await s.get(ArtistName, name_id)
    if row is None or row.artist_id != artist.id:
        raise ValueError("У исполнителя нет такого написания")
    if row.key == key(artist.name):
        raise ValueError("Это основное имя: сначала сделайте основным другое")
    _journal(s, user_id, artist.id, {"name": [row.name, None]})
    if row.source == "manual":
        await s.delete(row)
        await s.flush()
        return None
    own = Artist(name=row.name)
    s.add(own)
    await s.flush()
    row.artist_id = own.id
    s.add(ArtistApart(low_id=_pair(artist.id, own.id)[0], high_id=_pair(artist.id, own.id)[1]))
    await s.flush()
    return own


async def _hand_over(s: AsyncSession, table: Any, column: Any, into: int, other: int) -> None:
    """The music `other` is credited for is `into`'s — once, where it names them both."""
    both = select(column).where(table.artist_id == into)
    await s.execute(delete(table).where(table.artist_id == other, column.in_(both)))
    await s.execute(update(table).where(table.artist_id == other).values(artist_id=into))


async def merge(s: AsyncSession, user_id: int | None, into: Artist, other: Artist) -> dict[str, Any]:
    """Two artists are one: `other`'s spellings, catalog records, music and projects are `into`'s (the caller
    queues `rewrite`, which writes that music in the name). Returns what `unmerge` needs to part them again."""
    if into.id == other.id:
        return {}
    touching = or_(ArtistLink.low_id == other.id, ArtistLink.high_id == other.id)
    apart_ = or_(ArtistApart.low_id == other.id, ArtistApart.high_id == other.id)
    was: dict[str, Any] = {
        "names": list((await s.execute(select(ArtistName.id).where(ArtistName.artist_id == other.id))).scalars()),
        "refs": list((await s.execute(select(ArtistRef.ref).where(ArtistRef.artist_id == other.id))).scalars()),
        "tracks": [list(r) for r in (await s.execute(select(TrackArtist.track_id, TrackArtist.position).where(TrackArtist.artist_id == other.id))).all()],
        "albums": [list(r) for r in (await s.execute(select(AlbumArtist.album_id, AlbumArtist.position).where(AlbumArtist.artist_id == other.id))).all()],
        "links": [list(r) for r in (await s.execute(select(ArtistLink.low_id, ArtistLink.high_id).where(touching))).all()],
        "apart": [list(r) for r in (await s.execute(select(ArtistApart.low_id, ArtistApart.high_id).where(apart_))).all()],
        "merged_in": list((await s.execute(select(Artist.id).where(Artist.merged_into_id == other.id))).scalars()),
        "added_name": None, "added_links": [],
    }
    await s.execute(update(ArtistName).where(ArtistName.artist_id == other.id).values(artist_id=into.id))
    if await holder(s, other.name) is None:  # a namesake held no spelling: now its name is one of the artist's
        added = ArtistName(artist_id=into.id, name=other.name, key=key(other.name), source="catalog")
        s.add(added)
        await s.flush()
        was["added_name"] = added.id
    await s.execute(update(ArtistRef).where(ArtistRef.artist_id == other.id).values(artist_id=into.id))
    await _hand_over(s, TrackArtist, TrackArtist.track_id, into.id, other.id)
    await _hand_over(s, AlbumArtist, AlbumArtist.album_id, into.id, other.id)
    theirs = (await linked_ids(s, other.id)) - {into.id}
    mine = await linked_ids(s, into.id)
    await s.execute(delete(ArtistLink).where(touching))
    await s.execute(delete(ArtistApart).where(apart_))
    for i in theirs - mine:
        s.add(ArtistLink(low_id=_pair(into.id, i)[0], high_id=_pair(into.id, i)[1]))
        was["added_links"].append(list(_pair(into.id, i)))
    was["events"] = await audit.transfer_on_merge(
        s,
        "artist",
        other.id,
        into.id,
        summary_diff={"merged": [other.name, into.name]},
        user_id=user_id,
    )
    await s.flush()
    await s.execute(update(Artist).where(Artist.merged_into_id == other.id).values(merged_into_id=into.id))
    other.merged_into_id = into.id
    into.editions_dirty = True
    await drop_artist_pages(s, into.id, other.id)
    await s.flush()
    return was


async def unmerge(s: AsyncSession, user_id: int | None, into: Artist, other: Artist, was: dict[str, Any]) -> None:
    """Part two artists joined by `merge` (`was`: what it returned): `other` has their spellings, records, music
    and projects back. What came to `into` since stays theirs. The caller queues `rewrite` of both."""
    if other.merged_into_id != into.id:
        raise ValueError("Исполнители уже не объединены")
    other.merged_into_id = None
    into.editions_dirty = other.editions_dirty = True
    if was.get("merged_in"):
        await s.execute(update(Artist).where(Artist.id.in_(was["merged_in"]), Artist.merged_into_id == into.id)
                        .values(merged_into_id=other.id))
    if was.get("added_name"):
        await s.execute(delete(ArtistName).where(ArtistName.id == was["added_name"], ArtistName.artist_id == into.id))
    if was.get("names"):
        await s.execute(update(ArtistName).where(ArtistName.id.in_(was["names"]), ArtistName.artist_id == into.id)
                        .values(artist_id=other.id))
    if was.get("refs"):
        await s.execute(update(ArtistRef).where(ArtistRef.ref.in_(was["refs"]), ArtistRef.artist_id == into.id)
                        .values(artist_id=other.id))
    for table, column, rows in ((TrackArtist, TrackArtist.track_id, was.get("tracks") or []),
                                (AlbumArtist, AlbumArtist.album_id, was.get("albums") or [])):
        for owner, position in rows:
            row = (await s.execute(select(table).where(column == owner, table.position == position))).scalar_one_or_none()
            if row is None:  # it named them both: the merge left one
                await s.execute(insert(table).values({column.key: owner, "position": position, "artist_id": other.id})
                                .on_conflict_do_nothing())
            elif row.artist_id == into.id:
                row.artist_id = other.id
    for low, high in was.get("added_links") or []:
        await s.execute(delete(ArtistLink).where(ArtistLink.low_id == low, ArtistLink.high_id == high))
    for table, rows in ((ArtistLink, was.get("links") or []), (ArtistApart, was.get("apart") or [])):
        for low, high in rows:
            await s.execute(insert(table).values(low_id=low, high_id=high).on_conflict_do_nothing())
    await audit.revert_transfer(s, "artist", into.id, other.id, list(was.get("events") or []))
    _journal(s, user_id, into.id, {"unmerged": [into.name, other.name]})
    await drop_artist_pages(s, into.id, other.id)
    await s.flush()


async def link(s: AsyncSession, user_id: int | None, a: Artist, b: Artist, on: bool = True) -> None:
    """`b` is another project of who `a` is — and so of every project of theirs. Or is not any more: `b` leaves
    the group, and the others stay each other's."""
    if a.id == b.id:
        raise ValueError("Это тот же исполнитель")
    group = await linked_ids(s, a.id)
    if on and b.id not in group:
        low, high = _pair(a.id, b.id)
        s.add(ArtistLink(low_id=low, high_id=high))
        _journal(s, user_id, a.id, {"project": [None, b.name]})
    elif not on and b.id in group:
        await s.execute(delete(ArtistLink).where(or_(ArtistLink.low_id == b.id, ArtistLink.high_id == b.id)))
        await s.flush()
        rest = sorted(group - {b.id})  # they were perhaps linked only through the one that left
        still = await linked_ids(s, a.id)
        for i in rest:
            if i not in still:
                low, high = _pair(a.id, i)
                s.add(ArtistLink(low_id=low, high_id=high))
        _journal(s, user_id, a.id, {"project": [b.name, None]})
    await s.flush()


async def apart(s: AsyncSession, a: Artist, b: Artist) -> None:
    """«Это другой»: the two are not offered to be joined again."""
    low, high = _pair(a.id, b.id)
    if a.id != b.id and (await s.execute(select(ArtistApart).where(ArtistApart.low_id == low, ArtistApart.high_id == high))).scalar_one_or_none() is None:
        s.add(ArtistApart(low_id=low, high_id=high))
        await s.flush()


async def detach_profile(s: AsyncSession, user_id: int, artist: Artist, ref: str, name: str) -> bool:
    """Give the catalog record its own identity and remember that the two artists are separate."""
    detached = await _new(s, name, "catalog", spelling=False)
    moved = await s.execute(update(ArtistRef).where(
        ArtistRef.ref == ref, ArtistRef.artist_id == artist.id,
    ).values(artist_id=detached.id, tied_at=utcnow()).returning(ArtistRef.ref))
    if moved.scalar_one_or_none() is None:
        return False  # the caller rolls back the provisional artist
    await s.execute(insert(ArtistName).values(
        artist_id=detached.id, name=detached.name, key=key(detached.name), folded=fold(detached.name), source="catalog",
    ).on_conflict_do_nothing(index_elements=[ArtistName.key]))
    await apart(s, artist, detached)
    await drop_artist_pages(s, artist.id)
    _journal(s, user_id, artist.id, {"profile": [ref, None], "detached_artist": [None, detached.id]})
    return True
