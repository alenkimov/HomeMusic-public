import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { PlaylistPageOut } from '../api/types';
import { api } from '../api/client';
import { warmRoute } from '../lib/prefetch';
import { getSnapshot, queryClient, resetQueryCache } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { createIndexedPlaylist, loadPlaylists, trackPlaylists } from '../lib/playlistQueries';
import { withoutTracks } from '../lib/playlistRemoval';

vi.mock('../api/client', () => ({ api: {
  ndAlbum: vi.fn(async (id) => ({ id })), ndArtist: vi.fn(async (id) => ({ id })),
  createPlaylist: vi.fn(async (name) => ({ id: 'new', name })),
  playlists: vi.fn(async () => []), playlistsOfTrack: vi.fn(async () => []),
} }));

beforeEach(() => {
  vi.stubGlobal('navigator', { onLine: true });
});

afterEach(() => {
  resetQueryCache();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it('shares simultaneous prefetch and picker reads, including a warm revisit', async () => {
  await Promise.all([warmRoute('/playlists'), loadPlaylists(), loadPlaylists()]);
  await loadPlaylists();
  expect(api.playlists).toHaveBeenCalledTimes(1);
  expect(getSnapshot('playlists')).toEqual([]);
});

it('shares only in-flight membership reads, then checks again after editing', async () => {
  await Promise.all([trackPlaylists('5'), trackPlaylists('5')]);
  expect(api.playlistsOfTrack).toHaveBeenCalledTimes(1);
  await trackPlaylists('5');
  expect(api.playlistsOfTrack).toHaveBeenCalledTimes(2);
});

it('warms the exact library page keys and persists the matching snapshots', async () => {
  await warmRoute('/lib/album/a%3Ab');
  await warmRoute('/lib/artist/123');
  await warmRoute('/lib/album/a%3Ab');
  expect(api.ndAlbum).toHaveBeenCalledTimes(1);
  expect(queryClient.getQueryData(qk.library.ndAlbum('a:b'))).toEqual({ id: 'a:b' });
  expect(queryClient.getQueryData(qk.library.ndArtist('123'))).toEqual({ id: '123' });
  expect(getSnapshot('nd-artist:123')).toEqual({ id: '123' });
  expect(getSnapshot('nd-album:a:b')).toEqual({ id: 'a:b' });
});

it('skips speculative calls offline, on restricted data and for invalid ids', async () => {
  for (const state of [{ onLine: false }, { onLine: true, connection: { saveData: true } },
    { onLine: true, connection: { effectiveType: 'slow-2g' } }]) {
    vi.stubGlobal('navigator', state);
    await warmRoute('/lib/album/1');
  }
  vi.stubGlobal('navigator', { onLine: true });
  await warmRoute('/lib/album/%E0');
  expect(api.ndAlbum).not.toHaveBeenCalled();
});

it('rolls back just the failed removal, preserves new data, and tolerates a repeated push', () => {
  const page = { song_count: 2, pending_count: 1, duration_s: 30, tracks: [
    { library_track_id: 1, owned: true, duration_s: 10 },
    { library_track_id: 2, owned: false },
    { library_track_id: 3, owned: true, duration_s: 20 },
  ] } as PlaylistPageOut;
  expect(withoutTracks(page, new Set([1, 2]))).toMatchObject({ song_count: 1, pending_count: 0, duration_s: 20 });
  const latest = withoutTracks({ ...page, name: 'Updated' }, new Set([1]));
  expect(withoutTracks(latest, new Set([1]))).toBe(latest);
  const restored = withoutTracks(latest, new Set());
  expect(restored.name).toBe('Updated');
  expect(restored.tracks.map((t) => t.library_track_id)).toEqual([2, 3]);
  expect(restored.pending_count).toBe(1);
  expect(page.tracks).toHaveLength(3);
});

it('exposes a newly created playlist immediately without waiting for the server event', async () => {
  await loadPlaylists();
  const created = await createIndexedPlaylist('New');
  expect(await loadPlaylists()).toEqual([created]);
  expect(api.playlists).toHaveBeenCalledTimes(1);
});
