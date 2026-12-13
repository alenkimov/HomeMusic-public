import { api } from '../api/client';
import type { PlaylistOut } from '../api/types';
import { useHubQuery } from './query';
import { coalesceInvalidate, queryClient, rememberSnapshot } from './queryClient';
import { qk } from './queryKeys';

const queryKey = qk.library.playlists();

export function usePlaylistIndex(enabled = true) {
  return useHubQuery({ queryKey, queryFn: api.playlists, keep: 'playlists', enabled });
}

export function cachedPlaylists() {
  return queryClient.getQueryData<PlaylistOut[]>(queryKey);
}

// Pickers edit a local draft. Read one snapshot instead of replacing their rows during a refresh.
export function loadPlaylists() {
  return queryClient.ensureQueryData({
    queryKey, revalidateIfStale: true,
    queryFn: async ({ signal }) => {
      const rows = await api.playlists(signal);
      if (!signal.aborted) rememberSnapshot('playlists', rows);
      return rows;
    },
  });
}

// Share concurrent reads between the sheet and the context menu. Membership can change on every click.
export function trackPlaylists(id: string) {
  return queryClient.fetchQuery({
    queryKey: qk.library.trackPlaylists(id), staleTime: 0, gcTime: 0,
    queryFn: ({ signal }) => api.playlistsOfTrack(id, signal),
  });
}

// A new playlist should be available to the next picker before the server event arrives.
export async function createIndexedPlaylist(name: string) {
  const index = queryClient.getQueryCache().find({ queryKey });
  const created = await api.createPlaylist(name);
  if (index && queryClient.getQueryCache().find({ queryKey }) === index) {
    queryClient.setQueryData<PlaylistOut[]>(queryKey, (rows) =>
      rows && !rows.some((row) => row.id === created.id) ? [...rows, created] : rows);
    coalesceInvalidate('library:playlists', queryKey);
  }
  return created;
}
