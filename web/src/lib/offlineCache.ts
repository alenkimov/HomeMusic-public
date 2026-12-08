import { listenStreamUrl } from '../api/client';
import { readFile, roomRanOut, writeFile } from './deviceFiles';
import { AS_IT_IS } from './formats';

/** The browser's cache (`hm-audio-v1`) the tracks kept for offline were in before they were files (`lib/deviceFiles.ts`):
 * moved out once, as the app opens, and gone. */

const AUDIO = 'hm-audio-v1';
const MAX_CONSECUTIVE_ERRORS = 5;
// under the address without `cant`, as the service worker looked it up
const audioKey = (ref: string) => new URL(listenStreamUrl(ref, AS_IT_IS), window.location.origin).href;

/** Each kept track the cache still holds moved into its file, read one by one: an entry iOS let go of fails as it is
 * read, and that track alone is fetched again (`reconcile`). `resized`: a copy whose size was written down otherwise.
 * The cache goes; null — there was none. */
export async function moveFromCache(
  kept: readonly { ref: string; size: number }[], resized: (ref: string, size: number) => Promise<void>,
): Promise<{ moved: number; broken: number } | null> {
  if (typeof caches === 'undefined') return null;
  let has = false;
  try {
    has = await caches.has(AUDIO);
  } catch (e) {
    console.warn('offline: caches.has failed for legacy audio cache', e);
    return null;
  }
  if (!has) return null;
  let cache: Cache;
  try {
    cache = await caches.open(AUDIO);
  } catch (e) {
    console.warn('offline: legacy audio cache cannot be opened, deleting it', e);
    await caches.delete(AUDIO).catch((delErr) => console.debug('offline: deleting broken legacy cache failed', delErr));
    return { moved: 0, broken: kept.length };
  }
  let moved = 0;
  let broken = 0;
  let consecutiveErrors = 0;
  for (const k of kept) {
    try {
      if (await readFile('audio', k.ref)) {
        consecutiveErrors = 0;
        continue;
      }
      const hit = await cache.match(audioKey(k.ref));
      if (!hit) {
        consecutiveErrors = 0;
        continue;
      }
      const blob = await hit.blob();
      await writeFile('audio', k.ref, blob);
      if (blob.size !== k.size) await resized(k.ref, blob.size);
      moved += 1;
      consecutiveErrors = 0;
    } catch (e) {
      if (roomRanOut(e)) throw e; // no room for the files: what is left stays in the cache, and it is said
      broken += 1; // an entry iOS let go of: fetched again
      consecutiveErrors += 1;
      if (consecutiveErrors >= MAX_CONSECUTIVE_ERRORS) {
        console.warn('offline: legacy audio cache failed repeatedly, aborting migration and deleting it', e);
        break;
      }
    }
  }
  await caches.delete(AUDIO).catch((e) => console.debug('offline: deleting legacy audio cache failed', e));
  return { moved, broken };
}

/** The old cache gone with everything kept (the account leaves the device). */
export async function dropOldCache(): Promise<void> {
  if (typeof caches !== 'undefined') await caches.delete(AUDIO);
}
