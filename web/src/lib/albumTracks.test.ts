import { expect, it } from 'vitest';
import { withAlbumCover } from './albumTracks';

it('fills only missing track artwork and leaves the cached release unchanged', () => {
  const tracks = [{ cover_url: 'single' }, { cover_small_url: 'thumbnail' }, { cover_url: null }];
  const rows = withAlbumCover(tracks, 'release');
  expect(rows[0]).toBe(tracks[0]);
  expect(rows[1]).toBe(tracks[1]);
  expect(rows[2]?.cover_url).toBe('release');
  expect(tracks[2]?.cover_url).toBeNull();
  expect(withAlbumCover(tracks, null)).toBe(tracks);
  expect(withAlbumCover(undefined, 'release')).toEqual([]);
});
