import { api } from '../api/client';
import { withAlbumCover } from './albumTracks';
import { needsTrackFile } from './findFile';
import { playAll } from './playList';
import { albumListId, ndAlbumListId } from './playbackModes';
import { queryClient } from './queryClient';
import { qk } from './queryKeys';
import { albumPath, enc } from './router';
import { attempt, toast } from './ui';

/** Load a catalog album (reusing TanStack Query cache when warm) and start playing its playable tracks. */
export async function playCatalogAlbum(ref: string, page?: string): Promise<boolean> {
  const album = await attempt(() =>
    queryClient.ensureQueryData({
      queryKey: qk.source('album:' + ref, 0),
      queryFn: ({ signal }) => api.album(ref, signal),
      revalidateIfStale: true,
    }),
  );
  if (!album) return false;
  const all = withAlbumCover(album.tracks, album.cover_url);
  const main = all.filter((t) => !t.album_bonus);
  const playableMain = main.filter((t) => !needsTrackFile(t));
  const tracks = playableMain.length ? playableMain : all.filter((t) => !needsTrackFile(t));
  if (!tracks.length) {
    toast('В этом альбоме нет доступных треков', 'info');
    return false;
  }
  playAll(tracks, {
    context: 'album',
    listId: albumListId(album.ref, album.release_id),
    page: page ?? albumPath(album),
  });
  return true;
}

/** Load a library (Navidrome) album and start playing its tracks. */
export async function playNdAlbum(id: string, page?: string): Promise<boolean> {
  const album = await attempt(() =>
    queryClient.ensureQueryData({
      queryKey: qk.library.ndAlbum(id),
      queryFn: ({ signal }) => api.ndAlbum(id, signal),
      revalidateIfStale: true,
    }),
  );
  if (!album) return false;
  const tracks = withAlbumCover(album.tracks, album.cover_url);
  if (!tracks.length) {
    toast('В этом альбоме нет доступных треков', 'info');
    return false;
  }
  playAll(tracks, {
    context: 'album',
    listId: album.release_id ? albumListId(String(album.release_id), album.release_id) : ndAlbumListId(id),
    page: page ?? `/lib/album/${enc(id)}`,
  });
  return true;
}

/** Load a Spotify playlist (reusing TanStack Query cache when warm) and start playing its tracks. */
export async function playSpotifyPlaylist(id: string, page?: string): Promise<boolean> {
  const data = await attempt(() =>
    queryClient.ensureQueryData({
      queryKey: qk.catalog.spotifyPlaylist(id),
      queryFn: ({ signal }) => api.spotifyPlaylist(id, signal),
      revalidateIfStale: true,
    }),
  );
  if (!data) return false;
  if (!data.tracks.length) {
    toast('В этом плейлисте нет доступных треков', 'info');
    return false;
  }
  playAll(data.tracks, {
    context: 'playlist',
    page: page ?? `/spotify/playlist/${enc(id)}`,
  });
  return true;
}
