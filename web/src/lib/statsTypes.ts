import type { Schemas } from '../api/types';

export type StatsPeriod = 'week' | 'month' | 'halfyear' | 'year' | 'all';
export type StatsBy = 'plays' | 'time';
export type StatsItem = Schemas['StatsItem'];
/** One song's listens (the window of the «Прослушивания» column). */
export type StatsTrackOut = Schemas['StatsTrackOut'];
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
