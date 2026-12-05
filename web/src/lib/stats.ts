import { useEffect, useSyncExternalStore } from 'react';
import { api, apiSessionSignal } from '../api/client';
import type { Schemas } from '../api/types';

/** «Статистика» (hub `app/stats.py`): what the user listened to. The page (`pages/Stats.tsx`) asks for a period;
 * the numbers of the «Прослушивания» column — every library song's listens in all the time — are kept here. */

export type StatsPeriod = 'week' | 'month' | 'halfyear' | 'year' | 'all';
export type StatsBy = 'plays' | 'time';

export type StatsItem = Schemas['StatsItem'];

/** One song's listens (the window of the «Прослушивания» column). */
export type StatsTrackOut = Schemas['StatsTrackOut'];

/** The lists of «Для вас» the Hub makes by a rule every time they are opened. */
export const AUTO_PLAYLISTS = [
  { kind: 'top-month', title: 'Топ месяца', column: 'За месяц', icon: 'chart' },
  { kind: 'top-year', title: 'Топ года', column: 'За год', icon: 'chart' },
  { kind: 'top-all', title: 'Топ за всё время', column: 'Прослушивания', icon: 'chart' },
  { kind: 'forgotten', title: 'Давно не слушал', column: 'Прослушивания', icon: 'history' },
] as const;

export type StatsTop = Schemas['StatsTop'];

export type StatsKind = 'tracks' | 'artists' | 'genres' | 'albums';

export type StatsOut = Schemas['StatsOut'];

export type StatsImportOut = Schemas['StatsImportOut'];

export const timeZone = (): string => {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
};

// --- the «Прослушивания» column ----------------------------------------------------------------------------

let counts: Record<string, number> = {};
let loaded = false;
let loading: Promise<void> | null = null;
let at = 0;
const subs = new Set<() => void>();
const FRESH_MS = 60_000;

export function refreshPlayCounts(): Promise<void> {
  const session = apiSessionSignal();
  loading ??= api
    .statsCounts()
    .then(
      (data) => {
        if (session.aborted) return;
        counts = data;
        loaded = true;
        at = Date.now();
        subs.forEach((f) => f());
      },
      () => undefined,
    )
    .finally(() => {
      if (!session.aborted) loading = null;
    });
  return loading;
}

export function resetPlayCounts() {
  counts = {};
  loaded = false;
  loading = null;
  subs.forEach((f) => f());
}

/** Navidrome song id -> listens; asked again when a list is opened a minute or more after the last time. */
export function usePlayCounts(enabled = true): Record<string, number> {
  useEffect(() => {
    if (enabled && (!loaded || Date.now() - at > FRESH_MS)) void refreshPlayCounts();
  }, [enabled]);
  return useSyncExternalStore(
    (cb) => {
      subs.add(cb);
      return () => void subs.delete(cb);
    },
    () => counts,
    () => counts,
  );
}

export const playCount = (ndSongId?: string | null): number => (ndSongId ? (counts[ndSongId] ?? 0) : 0);
