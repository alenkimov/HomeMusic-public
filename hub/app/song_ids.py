"""A song named two ways: by the Hub's address (`ref`) and by its song id in Navidrome — each filled in from the
other, a batch at a time."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.downloads import DownloadItem
from app.models.imports import ImportItem
from app.models.library import Track


async def _song_of_ref(s: AsyncSession, ref: str) -> str | None:
    """The Navidrome song of a catalog track the library has."""
    nd = (await s.execute(select(Track.nd_song_id).where(Track.ref == ref))).scalar_one_or_none()
    if nd:
        return nd
    # the download (any ref: hitmoz, a provider's file) or the import row that brought the file in
    by_download = (select(Track.nd_song_id).join(DownloadItem, DownloadItem.track_id == Track.id)
                   .where(DownloadItem.query_json["meta"]["track_ref"].as_string() == ref,
                          Track.nd_song_id.is_not(None)).order_by(DownloadItem.id.desc()).limit(1))
    nd = (await s.execute(by_download)).scalar_one_or_none()
    if nd:
        return nd
    by_import = (select(Track.nd_song_id).join(ImportItem, ImportItem.track_id == Track.id)
                 .where(ImportItem.ref == ref, Track.nd_song_id.is_not(None)).order_by(ImportItem.id.desc()).limit(1))
    return (await s.execute(by_import)).scalar_one_or_none()


async def _ref_of_song(s: AsyncSession, nd_song_id: str) -> str | None:
    """The catalog track of a library song."""
    t = (await s.execute(select(Track).where(Track.nd_song_id == nd_song_id).order_by(Track.id.desc()).limit(1))
         ).scalar_one_or_none()
    if t is None:
        return None
    if t.ref:
        return t.ref
    ref = (await s.execute(
        select(DownloadItem.query_json["meta"]["track_ref"].as_string())
        .where(DownloadItem.track_id == t.id,
               DownloadItem.query_json["meta"]["track_ref"].as_string().is_not(None))
        .order_by(DownloadItem.id.desc()).limit(1))).scalar_one_or_none()
    if ref:
        return str(ref)
    return (await s.execute(select(ImportItem.ref).where(ImportItem.track_id == t.id, ImportItem.ref.is_not(None))
                            .order_by(ImportItem.id.desc()).limit(1))).scalar_one_or_none()


@dataclass
class Ids:
    """Fills in `ref` ↔ `nd_song_id` (cached for one batch)."""

    s: AsyncSession
    _songs: dict[str, str | None] = field(default_factory=dict)
    _refs: dict[str, str | None] = field(default_factory=dict)

    async def prime(self, pairs: Iterable[tuple[str | None, str | None]]) -> None:
        """Complete old partial events in batches, never one SQL query per historical event."""
        pairs = list(pairs)
        refs = {r for r, nd in pairs if r and not nd}
        songs = {nd for r, nd in pairs if nd and not r}
        self._songs.update({r: None for r in refs})
        self._refs.update({nd: None for nd in songs})
        # Prefer the newest local row, just like the single-target path.
        for tr in (await self.s.execute(select(Track).where(
            or_(Track.nd_song_id.in_(songs), Track.ref.in_(refs))).order_by(Track.id.desc()))).scalars():
            ref = tr.ref
            if ref in refs and tr.nd_song_id and not self._songs[ref]:
                self._songs[ref] = tr.nd_song_id
            if tr.nd_song_id in songs and ref and not self._refs[tr.nd_song_id]:
                self._refs[tr.nd_song_id] = ref
        for model, column in ((DownloadItem, DownloadItem.query_json["meta"]["track_ref"].as_string()),
                              (ImportItem, ImportItem.ref)):
            rows = (await self.s.execute(select(column, Track.nd_song_id).join(Track, model.track_id == Track.id)
                .where(or_(column.in_(refs), Track.nd_song_id.in_(songs)), Track.nd_song_id.is_not(None))
                .order_by(model.id.desc()))).all()
            for ref, nd in rows:
                if ref in refs and not self._songs[ref]:
                    self._songs[ref] = nd
                if nd in songs and ref and not self._refs[nd]:
                    self._refs[nd] = ref

    async def complete(self, ref: str | None, nd_song_id: str | None) -> tuple[str | None, str | None]:
        if ref and not nd_song_id:
            if ref not in self._songs:
                self._songs[ref] = await _song_of_ref(self.s, ref)
            nd_song_id = self._songs[ref]
        elif nd_song_id and not ref:
            if nd_song_id not in self._refs:
                self._refs[nd_song_id] = await _ref_of_song(self.s, nd_song_id)
            ref = self._refs[nd_song_id]
        return ref, nd_song_id
