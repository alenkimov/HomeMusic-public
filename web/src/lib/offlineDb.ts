import type { DBSchema } from 'idb';
import type { ListenOut, TrackOut } from '../api/types';
import { createCachedDb } from './idb';
import type { LyricsOut, LyricsTranslation } from './lyrics';

export interface KeptTrack {
  /** the key it is kept under (`keptKey`): `lib:<id>` of a library track, else its ref */
  ref: string;
  info: ListenOut;
  track: TrackOut;
  size: number;
  at: number;
  /** the copy's `Content-Type` */
  type?: string;
  /** its cover is kept as well (`keepCover`) */
  covered?: boolean;
  /** its text was asked for (`keepText`) */
  texted?: boolean;
  /** the text itself, kept with the track: shown at once, the Hub asked only to bring it up to date
   * (`lib/trackLyrics.ts`). null — the track has none */
  text?: LyricsOut | null;
  /** its translation as the player asks for it (`translationKey`) */
  translation?: { key: string; value: LyricsTranslation } | null;
}

export interface KeptList {
  key: string; // "playlist:12", "liked", "foryou:mix"
  title: string;
  to: string; // its page
  refs: string[]; // its tracks' keys (`keptKey`)
  at: number;
}

interface OfflineSchema extends DBSchema {
  tracks: { key: string; value: KeptTrack };
  lists: { key: string; value: KeptList };
}

/** The key a track is kept under: the Hub's track (`lib:<id>`) — it stays when the list's `ref` of it changes — else
 * its ref (a catalog's record, an upload, a file of the device). The Hub plays `lib:<id>` as its main file. */
export function keptKey(t: { ref: string; library_track_id?: number | null }): string {
  return t.library_track_id && !t.ref.startsWith('file:') && !t.ref.startsWith('up:') ? `lib:${t.library_track_id}` : t.ref;
}

const offlineDb = createCachedDb<OfflineSchema>('homemusic-offline', 1, (db) => {
  db.createObjectStore('tracks', { keyPath: 'ref' });
  db.createObjectStore('lists', { keyPath: 'key' });
});

export const getAllTracks = (): Promise<KeptTrack[]> => offlineDb.run((db) => db.getAll('tracks'));
export const putTrack = (track: KeptTrack): Promise<string> => offlineDb.run((db) => db.put('tracks', track));
export const deleteTrack = (ref: string): Promise<void> => offlineDb.run((db) => db.delete('tracks', ref));
export const clearTracks = (): Promise<void> => offlineDb.run((db) => db.clear('tracks'));

export const getAllLists = (): Promise<KeptList[]> => offlineDb.run((db) => db.getAll('lists'));
export const putList = (list: KeptList): Promise<string> => offlineDb.run((db) => db.put('lists', list));
export const deleteList = (key: string): Promise<void> => offlineDb.run((db) => db.delete('lists', key));
export const clearLists = (): Promise<void> => offlineDb.run((db) => db.clear('lists'));
