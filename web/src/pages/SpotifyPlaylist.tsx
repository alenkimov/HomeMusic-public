import { mediaMenuProps } from '../lib/mediaMenu';
import { MarkButtons } from '../components/LibraryMarks';
import { useMemo, useState } from 'react';
import { api, withQuery } from '../api/client';
import { TrackRow, TrackTableHeader } from '../components/catalog';
import { TrackTable } from '../components/TrackTable';
import { ListBar } from '../components/ListBar';
import { useListSearch } from '../components/ListSearch';
import { PlaylistHero } from '../components/Playlist';
import { Empty, ErrorState, HeroSkeleton, IconButton, SkeletonRows } from '../components/ui';
import { findCachedSpotifyPlaylist } from '../lib/cachedPreview';
import { tracksWord } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { navigate } from '../lib/router';
import { attempt } from '../lib/ui';
import { VirtualRows } from '../components/VirtualRows';

export function SpotifyPlaylistPage({ id, query }: { id: string; query: string | null }) {
  const res = useHubQuery({
    queryKey: qk.catalog.spotifyPlaylist(id),
    queryFn: (signal) => api.spotifyPlaylist(id, signal),
  });
  const [busy, setBusy] = useState(false);
  const back = withQuery('/search', { q: query || undefined, tab: query ? 'playlists' : undefined });
  const data = res.data;
  const run = async () => {
    setBusy(true);
    const imp = await attempt(() => api.createImport({ source: 'spotify', method: 'link', url: `spotify:playlist:${id}` }));
    setBusy(false);
    if (imp) navigate(`/import/${imp.id}`);
  };
  const cached = useMemo(() => findCachedSpotifyPlaylist(id), [id]);
  const path = '/spotify/playlist/' + encodeURIComponent(id);
  const title = data?.playlist.title || cached?.title || 'Плейлист Spotify';
  const tracks = useMemo(() => data?.tracks ?? [], [data?.tracks]);
  const ls = useListSearch(tracks);
  const displayedTracks = useMemo(
    () => (ls.found ? ls.found.map((f) => tracks[f.index]).filter(Boolean) : tracks),
    [ls.found, tracks],
  );
  return (
    <div>
      <ListBar
        title={title}
        kind="Плейлист Spotify"
        back={back}
        tracks={data ? displayedTracks : undefined}
        context="playlist"
        search={data ? ls : undefined}
        extra={data ? <IconButton icon="transfer" label="Импортировать плейлист" busy={busy} onClick={() => void run()} className="text-muted hover:text-fg" /> : undefined}
        like={data ? <MarkButtons target={{ kind: 'playlist', path, title: data.playlist.title, cover: data.playlist.cover_url, artist: data.playlist.owner ?? 'Spotify' }} /> : undefined}
      />
      {res.error && <ErrorState text={res.error} onRetry={() => res.reload()} />}
      {!data && !res.error && (
        cached ? (
          <>
            <PlaylistHero
              playlist={{
                title: cached.title,
                kind: 'Плейлист Spotify',
                cover: cached.cover_url,
                owners: cached.owner ? [cached.owner] : ['Spotify'],
              }}
              facts={[cached.total_tracks != null ? tracksWord(cached.total_tracks) : null]}
            />
            <SkeletonRows n={8} />
          </>
        ) : (
          <HeroSkeleton />
        )
      )}
      {data && (
        <>
          {!ls.alone && (
            <div {...mediaMenuProps({ path, title: data.playlist.title, cover: data.playlist.cover_url, artist: data.playlist.owner })}><PlaylistHero
              playlist={{ title: data.playlist.title, kind: 'Плейлист Spotify', cover: data.playlist.cover_url, owners: data.playlist.owner ? [data.playlist.owner] : ['Spotify'] }}
              facts={[tracksWord(data.tracks.length + data.local_tracks)]}
              tracks={data.tracks}
            /></div>
          )}
          {data.local_tracks > 0 && <p className="px-4 pb-2 text-sm text-muted lg:px-6">Локальные треки войдут в перенос — {data.local_tracks}</p>}
          {data.skipped > 0 && <p className="px-4 pb-2 text-sm text-muted lg:px-6">Пропущено недоступных записей и подкастов — {data.skipped}</p>}
          {ls.found && !displayedTracks.length ? (
            <Empty icon="search" title="Ничего не нашлось" />
          ) : (
            <TrackTable tracks={displayedTracks} numbered album>
              {!!displayedTracks.length && <TrackTableHeader numbered album />}
              <VirtualRows className="pb-4" items={displayedTracks} rowKey={(track, i) => `${track.ref}:${i}`}
                render={(track, i) => <TrackRow track={track} index={i + 1} showAlbum />} />
            </TrackTable>
          )}
        </>
      )}
    </div>
  );
}
