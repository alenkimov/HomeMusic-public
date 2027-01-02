import { useEffect, useMemo } from 'react';
import { api } from '../api/client';
import { AlbumHero } from '../components/Album';
import { LibraryAlbumMenu } from '../components/AlbumEdit';
import { TrackRow, TrackTableHeader } from '../components/catalog';
import { menuPressProps, useContextMenu } from '../components/ContextMenu';
import { NdAlbumMenu } from '../components/EntityMenus';
import { PinButton } from '../components/LibraryMarks';
import { LikeButton } from '../components/LikeButton';
import { ListBar } from '../components/ListBar';
import { useListSearch } from '../components/ListSearch';
import { TrackTable } from '../components/TrackTable';
import { Empty, ErrorState, HeroSkeleton, IconButton, PageHeader, SkeletonRows } from '../components/ui';
import { cascadeProps, useCascadeOnce } from '../components/Skeletons';
import { findCachedAlbum } from '../lib/cachedPreview';
import { withCoverSize } from '../lib/img';
import { withAlbumCover } from '../lib/albumTracks';
import { openAlbumArtwork } from '../lib/coverPicker';
import { fmtLength, tracksWord } from '../lib/format';
import { ndAlbumListId } from '../lib/playbackModes';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { enc, useCanonicalPath } from '../lib/router';
import { openAlbumShare } from '../lib/sharePlaylist';
import { linkAlbumAlias } from '../lib/stars';

export function NdAlbumPage({ id }: { id: string }) {
  const menu = useContextMenu();
  const res = useHubQuery({
    queryKey: qk.library.ndAlbum(id),
    queryFn: (s) => api.ndAlbum(id, s),
    keep: `nd-album:${id}`,
  });
  const tracks = useMemo(() => withAlbumCover(res.data?.tracks, res.data?.cover_url), [res.data]);
  const ls = useListSearch(tracks);
  const matchedTracks = useMemo(
    () => (ls.found ? ls.found.map((f) => tracks[f.index]).filter((t): t is (typeof tracks)[number] => Boolean(t)) : null),
    [ls.found, tracks],
  );
  const displayedTracks = matchedTracks ?? tracks;
  const releaseId = res.data?.release_id;
  const libraryAlbumId = res.data?.library_album_id;
  useEffect(() => {
    if (releaseId) linkAlbumAlias(id, releaseId);
  }, [id, releaseId]);
  const canonicalPath = releaseId
    ? `/album/${releaseId}`
    : libraryAlbumId != null
      ? `/album/${enc(`lib:${libraryAlbumId}`)}`
      : undefined;
  useCanonicalPath(`/lib/album/${enc(id)}`, canonicalPath);
  const cached = useMemo(() => findCachedAlbum(id, 'nd'), [id]);
  const cascade = useCascadeOnce(tracks.length > 0, id);
  if (res.loading && !res.data) {
    return cached ? (
      <div>
        <ListBar title={cached.title} kind="Альбом" back="/lib/albums" />
        <AlbumHero
          album={{ title: cached.title, cover: withCoverSize(cached.cover_url, 600) }}
          artists={cached.artist ? [{ name: cached.artist }] : []}
          facts={[cached.year]}
        />
        <SkeletonRows n={8} />
      </div>
    ) : (
      <>
        <PageHeader hero title="Альбом" back="/lib/albums" />
        <HeroSkeleton />
      </>
    );
  }
  if (!res.data) return (<><PageHeader hero title="Альбом" back="/lib/albums" /><ErrorState text={res.error ?? 'Альбом не найден'} onRetry={() => res.reload()} /></>);
  const a = res.data;
  const artwork = {
    albumId: a.library_album_id,
    title: a.title,
    artist: a.artist,
    src: withCoverSize(a.cover_url, 1000),
    tracks,
  };
  const albumRoutePath = a.release_id ? '/album/' + a.release_id : '/lib/album/' + enc(id);
  const shareAlbumRef = a.release_id ? String(a.release_id) : a.library_album_id != null ? `lib:${a.library_album_id}` : undefined;
  const openTelegramShare = () =>
    openAlbumShare({
      id: shareAlbumRef ?? id,
      name: a.title,
      artist: a.artist,
      albumRef: shareAlbumRef,
      ndAlbumId: id,
      cover_url: a.cover_url,
      tracks,
    });
  return (
    <div>
      <ListBar
        title={a.title}
        kind="Альбом"
        back="/lib/albums"
        tracks={displayedTracks}
        context="album"
        listId={ndAlbumListId(id)}
        search={ls}
        menu={
          <div className="flex items-center">
            <IconButton icon="share" label="Поделиться альбомом" onClick={openTelegramShare} className="text-muted hover:text-fg" />
            {artwork.albumId != null ? (
              <LibraryAlbumMenu
                shared={menu}
                cover={a.cover_url}
                id={artwork.albumId}
                title={a.title}
                onCover={() => openAlbumArtwork(artwork, 'edit')}
                onSaved={(saved) => res.setData((prev) => prev && { ...prev, title: saved.title, artist: saved.album_artist })}
              />
            ) : (
              <IconButton icon="more" label="Ещё" onClick={menu.fromButton} className="text-muted hover:text-fg" />
            )}
          </div>
        }
        pin={
          <PinButton target={{ kind: 'album', path: albumRoutePath, title: a.title, artist: a.artist, cover: a.cover_url }} />
        }
        offline={tracks.length ? { key: `nd-album:${id}`, to: albumRoutePath, tracks } : undefined}
        like={
          <LikeButton
            targetType="album"
            ndId={id}
            refId={a.release_id ? String(a.release_id) : undefined}
            title={a.title}
            data={{ title: a.title, artist: a.artist, cover_url: a.cover_url }}
          />
        }
      />
      {!ls.alone && (
        <div {...menuPressProps(menu.openAt)}>
          <AlbumHero
            album={{ title: a.title, cover: withCoverSize(a.cover_url, 600) }}
            mark={a.library_album_id ? { album: a.library_album_id } : null}
            artists={[{ name: a.artist, to: a.artist_id ? `/lib/artist/${enc(a.artist_id)}` : null }]}
            facts={[a.year, tracksWord(a.song_count), a.duration_s ? fmtLength(a.duration_s) : null]}
            onCover={() => openAlbumArtwork(artwork)}
            tracks={tracks}
            listId={ndAlbumListId(id)}
          />
        </div>
      )}
      {menu.shown && artwork.albumId == null && <NdAlbumMenu album={a} at={menu.at} onClose={menu.close} />}
      {matchedTracks && !displayedTracks.length ? (
        <Empty icon="search" title="Ничего не нашлось" />
      ) : (
        <TrackTable tracks={displayedTracks} numbered kind="album">
          <ul>
            {displayedTracks.length > 0 && <li><TrackTableHeader numbered /></li>}
            {displayedTracks.map((t, i) => {
              const cp = cascadeProps(i, cascade);
              return (
                <li key={`${t.nd_song_id}:${i}`} className={cp.className} style={cp.style}>
                  <TrackRow track={t} number={t.track_no ?? i + 1} queue={displayedTracks} />
                </li>
              );
            })}
          </ul>
        </TrackTable>
      )}
    </div>
  );
}
