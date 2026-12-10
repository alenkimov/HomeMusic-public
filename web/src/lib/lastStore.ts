import type { DBSchema } from 'idb';
import { createCachedDb } from './idb';

/** What pages showed the last time (`useHubQuery`'s `keep`), kept on the device: the next start of the app shows a page
 * at once from it while the fresh answer is on its way. In IndexedDB: an answer is written as it is (no JSON on the
 * main thread) and «Любимое» of thousands of tracks is megabytes — past what localStorage holds. The answers read
 * longest ago leave first once there are more than `KEEP`.
 *
 * An answer is of the build of the app that kept it (`build`): another build's answer is not shown and is dropped. */

const KEEP = 80;
const STICKY = 'sticky:';
const BUILD: string = __HM_BUILD__;

interface Kept { value: unknown; at: number; build?: string }

interface LastSchema extends DBSchema {
  answers: { key: string; value: Kept; indexes: { at: number } };
}

const lastDb = createCachedDb<LastSchema>('homemusic-last', 1, (db) => {
  db.createObjectStore('answers').createIndex('at', 'at');
});

export async function readLast(key: string): Promise<unknown> {
  try {
    const kept = await lastDb.run((db) => db.get('answers', key));
    if (kept && !key.startsWith(STICKY) && kept.build !== BUILD) {
      void dropLast(key);
      return undefined;
    }
    return kept?.value;
  } catch {
    return undefined;
  }
}

let writes = 0;

export async function writeLast(key: string, value: unknown): Promise<void> {
  try {
    await lastDb.run((db) => db.put('answers', { value, at: Date.now(), build: BUILD }, key));
    if (++writes % 20 === 1) await prune();
  } catch {
    /* not kept: the page waits for the Hub next time */
  }
}

/** Past `KEEP` answers, the ones written longest ago go (sticky entries like stars/playlists are never pruned). */
async function prune() {
  await lastDb.run(async (db) => {
    const tx = db.transaction('answers', 'readwrite');
    const evictable: string[] = [];
    let cursor = await tx.store.index('at').openKeyCursor();
    while (cursor) {
      if (!cursor.primaryKey.startsWith(STICKY)) evictable.push(cursor.primaryKey);
      cursor = await cursor.continue();
    }
    for (const key of evictable.slice(0, Math.max(0, evictable.length - KEEP))) {
      await tx.store.delete(key);
    }
    await tx.done;
  });
}

export async function dropLast(key: string): Promise<void> {
  try {
    await lastDb.run((db) => db.delete('answers', key));
  } catch {
    /* gone already */
  }
}

export async function clearLast(): Promise<void> {
  try {
    await lastDb.run((db) => db.clear('answers'));
  } catch {
    /* nothing to clear */
  }
}
