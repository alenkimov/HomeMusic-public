import { useSyncExternalStore } from 'react';
import type { MusicVideoOut } from '../api/types';
import { postIosCommand } from './nativeIos';

export interface MusicVideoTarget {
  track_id?: number | null;
  nd_song_id?: string | null;
  ref?: string | null;
  title: string;
  artist: string;
  duration_s?: number | null;
  preloaded?: MusicVideoOut | null;
}

export function isSafeHttpUrl(url: string | null | undefined): boolean {
  if (!url) return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:';
  } catch {
    return false;
  }
}

export function openExternalUrl(url: string): void {
  if (!isSafeHttpUrl(url)) return;
  if (!postIosCommand('openExternal', { url }) && typeof window !== 'undefined') {
    window.open(url, '_blank', 'noopener,noreferrer');
  }
}

let current: MusicVideoTarget | null = null;
const listeners = new Set<() => void>();

function emit() {
  for (const fn of listeners) fn();
}

export function openMusicVideo(target: MusicVideoTarget): void {
  current = target;
  emit();
}

export function closeMusicVideo(): void {
  if (!current) return;
  current = null;
  emit();
}

export function useMusicVideoTarget(): MusicVideoTarget | null {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => current,
    () => current,
  );
}
