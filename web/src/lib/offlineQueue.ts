import type { TrackOut } from '../api/types';

export interface ListState {
  kept: boolean;
  total: number;
  done: number;
  failed: number;
  busy: boolean;
}

export interface FailedTrackItem {
  ref: string;
  track: TrackOut | null;
  reason: string;
}

export interface ListProgressDetails extends ListState {
  bytes: number;
  queued: number;
  activeTracks: TrackOut[];
  failedTracks: FailedTrackItem[];
}

export const PARALLEL_LOCAL = 4;
export const PARALLEL_CATALOG = 1;
export const LISTEN_TIMEOUT_MS = 20_000;
export const CATALOG_STREAM_TIMEOUT_MS = 25_000;
export const LOCAL_STREAM_TIMEOUT_MS = 90_000;

/** 0 = already on Hub disk (instant X-Accel-Redirect), 1 = Hub library track id, 2 = unowned external catalog ref. */
export type DownloadTier = 0 | 1 | 2;

export function trackDownloadTier(
  ref: string,
  track?: Pick<TrackOut, 'file' | 'nd_song_id' | 'library_track_id'>,
): DownloadTier {
  if (track?.file != null || Boolean(track?.nd_song_id) || ref.startsWith('nd:') || ref.startsWith('up:')) {
    return 0;
  }
  if (ref.startsWith('lib:') || track?.library_track_id != null) {
    return 1;
  }
  return 2;
}

/** Picks the highest-priority waiting track index so owned library files never stall behind slow external searches. */
export function pickNextDownloadIndex(
  waiting: readonly string[],
  getTrack: (ref: string) => TrackOut | undefined,
  busyRefs: ReadonlySet<string>,
): number {
  if (busyRefs.size >= PARALLEL_LOCAL || waiting.length === 0) return -1;

  let firstTier1 = -1;
  let firstTier2 = -1;
  for (let i = 0; i < waiting.length; i++) {
    const tier = trackDownloadTier(waiting[i], getTrack(waiting[i]));
    if (tier === 0) return i;
    if (tier === 1 && firstTier1 === -1) firstTier1 = i;
    else if (tier === 2 && firstTier2 === -1) firstTier2 = i;
  }
  if (firstTier1 !== -1) return firstTier1;
  if (firstTier2 === -1) return -1;

  let busyCatalog = 0;
  for (const r of busyRefs) {
    if (trackDownloadTier(r, getTrack(r)) === 2) busyCatalog += 1;
  }
  return busyCatalog < PARALLEL_CATALOG ? firstTier2 : -1;
}

export function humanizeDownloadError(err: unknown): string {
  if (err instanceof Error) {
    if (
      err.name === 'TimeoutError'
      || err.name === 'AbortError'
      || /timed out|timeout|aborted|время ожидания/i.test(err.message)
    ) {
      return 'Источник не ответил вовремя';
    }
    return err.message || 'Не удалось скачать';
  }
  return 'Не удалось скачать';
}
