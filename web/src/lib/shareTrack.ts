import { useEffect, useSyncExternalStore } from 'react';
import { api } from '../api/client';
import { useListen } from './listenState';
import { isUpload } from './listenTrack';
import { queryClient } from './queryClient';
import { qk } from './queryKeys';
import type { ShareTrack } from './telegram';

/** «Поделиться» (components/ShareSheet.tsx): the one window every share button opens — the chats of the user's
 * Telegram bot and, for a single track, its links on music services. */

export const LINKS_STALE_MS = 10 * 60_000;

let tracks: readonly ShareTrack[] = [];
const subs = new Set<() => void>();
const set = (next: readonly ShareTrack[]) => {
  tracks = next;
  subs.forEach((f) => f());
};
const subscribe = (cb: () => void) => {
  subs.add(cb);
  return () => void subs.delete(cb);
};

export const useShare = (): readonly ShareTrack[] => useSyncExternalStore(subscribe, () => tracks, () => tracks);
export const openShare = (list: ShareTrack | readonly ShareTrack[]) =>
  set((Array.isArray(list) ? list : [list as ShareTrack]).filter((t) => t.nd_song_id || t.ref));
export const closeShare = () => set([]);

export function trackLinksKey(track: { nd_song_id?: string | null; ref?: string | null }): string | null {
  const id = track.nd_song_id || track.ref;
  return id ? `${track.nd_song_id ?? ''}|${track.ref ?? ''}` : null;
}

/** Warms the TanStack Query cache for a track's music-service links so «Поделиться» opens with colored icons at once. */
export function prefetchTrackLinks(track: { nd_song_id?: string | null; ref?: string | null } | null | undefined) {
  if (!track) return;
  const key = trackLinksKey(track);
  if (!key) return;
  void queryClient.prefetchQuery({
    queryKey: qk.system.links(key),
    queryFn: ({ signal }) => api.links({ nd_song_id: track.nd_song_id, ref: track.ref }, signal),
    staleTime: LINKS_STALE_MS,
  });
}

/** Prefetches links for the currently playing track once it plays for 1.5 s so sharing from the player is instant. */
export function usePrefetchPlayingLinks() {
  const track = useListen((s) => s.track);
  const infoSongId = useListen((s) => s.info?.nd_song_id ?? null);
  const ndSongId = infoSongId ?? track?.nd_song_id ?? null;
  const ref = track && !isUpload(track) ? track.ref : null;

  useEffect(() => {
    if (!ndSongId && !ref) return;
    const timer = window.setTimeout(() => {
      prefetchTrackLinks({ nd_song_id: ndSongId, ref });
    }, 1500);
    return () => window.clearTimeout(timer);
  }, [ndSongId, ref]);
}
