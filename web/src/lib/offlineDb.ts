import type { ListenOut, TrackOut } from '../api/types';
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

const DB = 'homemusic-offline';

/** The key a track is kept under: the Hub's track (`lib:<id>`) — it stays when the list's `ref` of it changes — else
 * its ref (a catalog's record, an upload, a file of the device). The Hub plays `lib:<id>` as its main file. */
export function keptKey(t: { ref: string; library_track_id?: number | null }): string {
  return t.library_track_id && !t.ref.startsWith('file:') && !t.ref.startsWith('up:') ? `lib:${t.library_track_id}` : t.ref;
}

function open(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const r = indexedDB.open(DB, 1);
    r.onupgradeneeded = () => {
      r.result.createObjectStore('tracks', { keyPath: 'ref' });
      r.result.createObjectStore('lists', { keyPath: 'key' });
    };
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => reject(r.error);
  });
}

export async function tx<T>(store: 'tracks' | 'lists', mode: IDBTransactionMode, run: (s: IDBObjectStore) => IDBRequest<T> | void): Promise<T | undefined> {
  const db = await open();
  try {
    return await new Promise<T | undefined>((resolve, reject) => {
      const t = db.transaction(store, mode);
      const req = run(t.objectStore(store));
      t.oncomplete = () => resolve(req ? req.result : undefined);
      t.onerror = () => reject(t.error);
      t.onabort = () => reject(t.error);
    });
  } finally {
    db.close();
  }
}
