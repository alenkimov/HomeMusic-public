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

/** How the player asks for a translation: of this text, into this language, without these sources. */
export const translationKey = (trackId: number, lang: string, skip: readonly string[], variantId?: number | null) =>
  `${trackId}|${lang}|${skip.toSorted().join(',')}|${variantId ?? ''}`;

/** The file a kept track was fetched with is not the track's file now. */
export function isTrackOutdated(
  kept: KeptTrack,
  track: { file?: { uid?: string | null } | null; verified_audio_ref?: string | null },
): boolean {
  if (track.file?.uid) return kept.info.file_uid !== track.file.uid;
  return !!track.verified_audio_ref && kept.info.audio_ref !== track.verified_audio_ref;
}

/** Estimate bytes needed for tracks not yet kept (`q=mobile`: ~160 kbps when heavier). */
export function estimateTracksBytes(items: readonly TrackOut[], hasKept: (key: string) => boolean): number {
  return items.reduce((n, t) => {
    if (hasKept(keptKey(t))) return n;
    const own = t.file?.bitrate_kbps;
    const kbps = own && own <= 192 ? own : 160;
    return n + (t.duration_s || 210) * kbps * 125;
  }, 0);
}
