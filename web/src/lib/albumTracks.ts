/** A release can carry its artwork only at album level. Keep any track-specific artwork. */
export function withAlbumCover<T extends { cover_url?: string | null; cover_small_url?: string | null }>(
  tracks: T[] | null | undefined, cover: string | null | undefined,
): T[] {
  if (!tracks || !cover) return tracks ?? [];
  return tracks.map((track) => track.cover_small_url || track.cover_url ? track : { ...track, cover_url: cover });
}
