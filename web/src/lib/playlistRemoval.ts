import type { PlaylistPageOut } from '../api/types';

// Apply to the latest data. A server push may already have removed the track.
export function withoutTracks(page: PlaylistPageOut, removed: ReadonlySet<number>): PlaylistPageOut {
  if (!removed.size) return page;
  let { song_count, pending_count, duration_s } = page;
  const tracks = page.tracks.filter((track) => {
    if (track.library_track_id == null || !removed.has(track.library_track_id)) return true;
    if (track.owned) song_count--;
    else pending_count--;
    duration_s -= track.duration_s ?? 0;
    return false;
  });
  return tracks.length === page.tracks.length ? page : {
    ...page, tracks, song_count: Math.max(0, song_count), pending_count: Math.max(0, pending_count),
    duration_s: Math.max(0, duration_s),
  };
}
