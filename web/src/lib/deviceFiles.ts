import { useEffect, useSyncExternalStore } from 'react';
import { isNativeIos } from './nativeIos';
import {
  iosFileRemove,
  iosFileStat,
  iosFileWrite,
  iosFolderRemove,
  iosOfflineFileUrl,
} from './nativeIosFs';
import { useHubReachable } from './reach';

/** Files kept on the device: the site's own file system (OPFS, `navigator.storage.getDirectory()`), a folder for each
 * kind — the audio of the tracks kept for offline, their covers. Files, not a cache of answers: iOS's cache of a site
 * (`caches`) held thousands of tracks badly — listing it failed («TypeError: Internal error»), entries it had let go
 * of failed as they were read — and a track was played through the service worker, which cut the parts the player
 * asked for out of it. A file is read as it is (`URL.createObjectURL`), and whether it is there is asked of it alone.
 *
 * Written in a worker (`public/file-writer.js`): the one way of writing a file every browser this app runs in has. */

export type Folder = 'audio' | 'heard' | 'wave' | 'covers';

export const filesSupported = (): boolean =>
  isNativeIos() || (typeof navigator !== 'undefined' && !!navigator.storage?.getDirectory && typeof Worker !== 'undefined');

const fileName = (key: string) => encodeURIComponent(key);
const isNotFound = (e: unknown): boolean => e instanceof DOMException && e.name === 'NotFoundError';

let root: Promise<FileSystemDirectoryHandle> | null = null;
const folders = new Map<Folder, Promise<FileSystemDirectoryHandle>>();

/** Drop cached OPFS directory handles (needed on iOS WebKit after `UnknownError: Connection is lost`). */
export function resetHandles() {
  root = null;
  folders.clear();
}

function folder(name: Folder): Promise<FileSystemDirectoryHandle> {
  root ??= navigator.storage.getDirectory();
  let dir = folders.get(name);
  if (!dir) {
    dir = root.then((r) => r.getDirectoryHandle(name, { create: true }));
    folders.set(name, dir);
  }
  return dir;
}

async function withFolder<T>(name: Folder, run: (dir: FileSystemDirectoryHandle) => Promise<T>): Promise<T> {
  try {
    return await run(await folder(name));
  } catch (e) {
    if (isNotFound(e)) throw e;
    // WebKit's StorageManager can restart under memory pressure, invalidating cached handles.
    resetHandles();
    return await run(await folder(name));
  }
}

let writer: Worker | null = null;
let asked = 0;
const answers = new Map<number, { resolve: () => void; reject: (e: Error) => void }>();

function resetWorker(err: Error) {
  const dead = writer;
  writer = null;
  dead?.terminate();
  for (const answer of answers.values()) answer.reject(err);
  answers.clear();
}

function worker(): Worker {
  if (writer) return writer;
  writer = new Worker('/file-writer.js');
  writer.onmessage = (e: MessageEvent<{ id: number; error?: { name: string; message: string } }>) => {
    const answer = answers.get(e.data.id);
    if (!answer) return;
    answers.delete(e.data.id);
    if (!e.data.error) return answer.resolve();
    // told by its name, as the browser said it: `QuotaExceededError` is «no more room» to the one who asked
    answer.reject(new DOMException(e.data.error.message, e.data.error.name));
  };
  writer.onerror = (e) => resetWorker(new DOMException(e.message || 'file writer crashed', 'UnknownError'));
  writer.onmessageerror = () => resetWorker(new DOMException('file writer message error', 'UnknownError'));
  return writer;
}

/** The browser said there is no more room for the site (`QuotaExceededError`). */
export const roomRanOut = (e: unknown): boolean =>
  e instanceof DOMException && (e.name === 'QuotaExceededError' || e.code === 22);

function writeOnce(dir: Folder, key: string, blob: Blob): Promise<void> {
  const id = ++asked;
  return new Promise<void>((resolve, reject) => {
    answers.set(id, { resolve, reject });
    worker().postMessage({ id, dir, name: fileName(key), blob });
  });
}

/** The blob written as the file of this key in this folder (a file there before is written over). */
export async function writeFile(dir: Folder, key: string, blob: Blob): Promise<void> {
  if (isNativeIos()) {
    await iosFileWrite(dir, key, blob);
    return;
  }
  try {
    await writeOnce(dir, key, blob);
  } catch (e) {
    if (roomRanOut(e)) throw e;
    resetHandles();
    resetWorker(e instanceof Error ? e : new Error(String(e)));
    await writeOnce(dir, key, blob);
  }
}

/** The file of this key, or null when there is none. */
export async function readFile(dir: Folder, key: string): Promise<File | null> {
  if (isNativeIos()) {
    const st = await iosFileStat(dir, key);
    if (!st) return null;
    const res = await fetch(iosOfflineFileUrl(dir, key));
    if (!res.ok) return null;
    const b = await res.blob();
    return new File([b], fileName(key), { type: b.type || 'application/octet-stream' });
  }
  try {
    return await withFolder(dir, async (d) => (await d.getFileHandle(fileName(key))).getFile());
  } catch (e) {
    if (isNotFound(e)) return null;
    throw e;
  }
}

export async function removeFile(dir: Folder, key: string): Promise<void> {
  if (isNativeIos()) {
    await iosFileRemove(dir, key);
    return;
  }
  try {
    await withFolder(dir, (d) => d.removeEntry(fileName(key)));
  } catch (e) {
    if (!isNotFound(e)) throw e;
  }
}

/** A whole folder gone (the account leaves the device). */
export async function removeFolder(dir: Folder): Promise<void> {
  if (isNativeIos()) {
    await iosFolderRemove(dir);
    return;
  }
  const drop = async () => {
    root ??= navigator.storage.getDirectory();
    folders.delete(dir);
    await (await root).removeEntry(dir, { recursive: true });
  };
  try {
    await drop();
  } catch (e) {
    if (isNotFound(e)) return;
    resetHandles();
    try {
      await drop();
    } catch (retryErr) {
      if (!isNotFound(retryErr)) throw retryErr;
    }
  }
}

// --- covers kept: what an <img> shows from the device -------------------------------------------------------

const MAX_KEPT_IMAGES = 300;
const images = new Map<string, string>(); // an image's address -> its kept file (an object URL, LRU order)
const standIns = new Map<string, string>(); // a larger image of the same cover -> the kept smaller one
const coverAliases = new Map<string, string>(); // a larger cover URL -> the smaller OPFS key
const missingCovers = new Set<string>(); // OPFS keys confirmed absent (cleared when holdImage writes them)
const loadingCovers = new Set<string>(); // OPFS keys currently being read
let imagesVersion = 0;
let notifyScheduled = false;
const imageSubs = new Set<() => void>();

function notifyImages() {
  notifyScheduled = false;
  imagesVersion++;
  imageSubs.forEach((f) => f());
}

function scheduleNotifyImages() {
  if (notifyScheduled) return;
  notifyScheduled = true;
  queueMicrotask(() => {
    if (!notifyScheduled) return;
    notifyImages();
  });
}

/** Remember that `largeUrl` can fall back offline to the kept `smallUrl` cover in OPFS (strings only, no blob URLs). */
export function registerCoverAlias(largeUrl: string | null | undefined, smallUrl: string | null | undefined) {
  if (largeUrl && smallUrl && largeUrl !== smallUrl) {
    coverAliases.set(largeUrl, smallUrl);
    missingCovers.delete(largeUrl);
  }
}

const revokeImageUrl = (u: string) => {
  if (u.startsWith('blob:')) URL.revokeObjectURL(u);
};

function evictOverflowImages() {
  while (images.size > MAX_KEPT_IMAGES) {
    const oldest = images.entries().next().value as [string, string] | undefined;
    if (!oldest) break;
    const [url, local] = oldest;
    images.delete(url);
    for (const [k, v] of standIns) if (v === local) standIns.delete(k);
    revokeImageUrl(local);
  }
}

function holdLocalImageUrl(
  url: string,
  local: string,
  stands: readonly (string | null | undefined)[] = [],
  deferNotify = false,
) {
  const old = images.get(url);
  if (old) {
    images.delete(url);
    if (old !== local) revokeImageUrl(old);
  }
  images.set(url, local);
  missingCovers.delete(url);
  for (const s of stands) {
    if (s && s !== url) {
      standIns.set(s, local);
      coverAliases.set(s, url);
      missingCovers.delete(s);
    }
  }
  evictOverflowImages();
  if (deferNotify) scheduleNotifyImages();
  else notifyImages();
}

/** A cover kept on the device, shown for its address (`stands` — larger ones of the same cover: shown for them too
 * when the Hub cannot be reached, a smaller cover better than none). */
export function holdImage(url: string, file: Blob, stands: readonly (string | null | undefined)[] = []) {
  holdLocalImageUrl(url, URL.createObjectURL(file), stands);
}

/** Mark a newly saved OPFS cover as available so any mounted `<Cover>` loads it lazily without allocating
 * thousands of unused `blob:` URLs during background list downloads. */
export function noteCoverKept(url: string, stands: readonly (string | null | undefined)[] = []) {
  const hadMissing = missingCovers.delete(url);
  let aliasAdded = false;
  for (const s of stands) {
    if (s && s !== url) {
      if (coverAliases.get(s) !== url) aliasAdded = true;
      coverAliases.set(s, url);
      if (missingCovers.delete(s)) aliasAdded = true;
    }
  }
  if (hadMissing || aliasAdded) notifyImages();
}

/** Revoke all kept cover object URLs (called when offline storage is cleared). */
export function clearKeptImages() {
  for (const local of images.values()) revokeImageUrl(local);
  images.clear();
  standIns.clear();
  coverAliases.clear();
  missingCovers.clear();
  loadingCovers.clear();
  notifyImages();
}

export function ensureKeptImage(src: string) {
  if (!filesSupported()) return;
  if (images.has(src)) return;
  const alias = coverAliases.get(src);
  if (alias && images.has(alias)) {
    const local = images.get(alias) as string;
    if (standIns.get(src) !== local) {
      standIns.set(src, local);
      notifyImages();
    }
    return;
  }
  const key = missingCovers.has(src) ? alias : src;
  if (!key || missingCovers.has(key) || loadingCovers.has(key)) return;
  loadingCovers.add(key);
  if (isNativeIos()) {
    void iosFileStat('covers', key)
      .then((st) => {
        if (st) {
          holdLocalImageUrl(key, iosOfflineFileUrl('covers', key), key !== src ? [src] : [], true);
          return;
        }
        missingCovers.add(key);
        if (key === src && alias && !missingCovers.has(alias)) ensureKeptImage(src);
      })
      .catch((e) => console.debug('offline ios cover stat failed', key, e))
      .finally(() => {
        loadingCovers.delete(key);
      });
    return;
  }
  void readFile('covers', key)
    .then((file) => {
      if (file) {
        holdLocalImageUrl(key, URL.createObjectURL(file), key !== src ? [src] : [], true);
        return;
      }
      missingCovers.add(key);
      if (key === src && alias && !missingCovers.has(alias)) ensureKeptImage(src);
    })
    .catch((e) => console.debug('offline cover read failed', key, e))
    .finally(() => {
      loadingCovers.delete(key);
    });
}

/** The address an <img> shows: the kept file of it, if the device has one. */
export function useKeptImage(src: string | null | undefined, deferLookup = false): string | null | undefined {
  const online = useHubReachable();
  const ver = useSyncExternalStore((cb) => {
    imageSubs.add(cb);
    return () => void imageSubs.delete(cb);
  }, () => imagesVersion, () => 0);
  useEffect(() => {
    if (deferLookup || !src || images.has(src) || standIns.has(src)) return;
    if (!missingCovers.has(src) || coverAliases.has(src)) ensureKeptImage(src);
  }, [src, online, ver, deferLookup]);
  if (!src) return src;
  return images.get(src) ?? (online ? undefined : standIns.get(src)) ?? src;
}

/** Test-only helper to inspect image store version. */
export const _keptImagesVersion = () => imagesVersion;
