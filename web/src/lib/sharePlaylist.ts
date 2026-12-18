import { useSyncExternalStore } from 'react';
import type { NdSongOut } from '../api/types';

/** «Поделиться плейлистом» (`components/SharePlaylistSheet.tsx`): link copy, optional visibility toggle,
 * and one-message Telegram delivery with 0..5 selected tracks. */
export interface SharePlaylistTarget {
  id: string;
  name: string;
  is_public?: boolean;
  editable?: boolean;
  cover_url?: string | null;
  tracks?: readonly NdSongOut[];
  /** Pre-selected library track ids (e.g. when triggered from SelectionBar inside the playlist). */
  initialTrackIds?: readonly number[];
}

export const MAX_PLAYLIST_SHARE_TRACKS = 5;

let current: SharePlaylistTarget | null = null;
const subs = new Set<() => void>();
const set = (next: SharePlaylistTarget | null) => {
  current = next;
  subs.forEach((f) => f());
};
const subscribe = (cb: () => void) => {
  subs.add(cb);
  return () => void subs.delete(cb);
};

export const usePlaylistShare = (): SharePlaylistTarget | null =>
  useSyncExternalStore(subscribe, () => current, () => current);

export const openPlaylistShare = (target: SharePlaylistTarget) => set(target);
export const closePlaylistShare = () => set(null);
