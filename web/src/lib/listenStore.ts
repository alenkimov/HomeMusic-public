import type { DBSchema } from 'idb';
import { createCachedDb } from './idb';
import type { ListenTrack } from './listenTrack';
import type { RemoteQueueEntry } from './manualQueue';

/** The page player's queue kept on the device for the next start (`lib/listen.ts`, `persistListening`). In
 * IndexedDB, not localStorage: a queue of «Любимое» is thousands of tracks — megabytes of JSON written on the main
 * thread, and past localStorage's few megabytes it was not kept at all. */

interface SavedQueue {
  /** the session record says which queue it was saved with: a queue whose writing did not finish is not used */
  id: string;
  queue: ListenTrack[];
  /** the order before shuffle, as places in `queue` */
  originalOrder: number[] | null;
}

interface ListenStoreSchema extends DBSchema {
  queues: { key: number | string; value: SavedQueue | RemoteQueueEntry[] };
}

const listenDb = createCachedDb<ListenStoreSchema>('homemusic-listen', 1, (db) => {
  db.createObjectStore('queues');
});

export const saveQueue = (account: number, saved: SavedQueue): Promise<unknown> =>
  listenDb.run((db) => db.put('queues', saved, account));
export const loadQueue = (account: number): Promise<SavedQueue | undefined> =>
  listenDb.run((db) => db.get('queues', account) as Promise<SavedQueue | undefined>);
export const dropQueue = (account: number): Promise<unknown> =>
  listenDb.run((db) => db.delete('queues', account));

export const saveManualQueue = (account: number, entries: RemoteQueueEntry[]): Promise<unknown> =>
  listenDb.run((db) => db.put('queues', entries, `manual:${account}`));
export const loadManualQueue = (account: number): Promise<RemoteQueueEntry[] | undefined> =>
  listenDb.run((db) => db.get('queues', `manual:${account}`) as Promise<RemoteQueueEntry[] | undefined>);
