import { useSyncExternalStore } from 'react';
import { hubReachable } from './reach';

/** Files kept on the device: the site's own file system (OPFS, `navigator.storage.getDirectory()`), a folder for each
 * kind — the audio of the tracks kept for offline, their covers. Files, not a cache of answers: iOS's cache of a site
 * (`caches`) held thousands of tracks badly — listing it failed («TypeError: Internal error»), entries it had let go
 * of failed as they were read — and a track was played through the service worker, which cut the parts the player
 * asked for out of it. A file is read as it is (`URL.createObjectURL`), and whether it is there is asked of it alone.
 *
 * Written in a worker (`public/file-writer.js`): the one way of writing a file every browser this app runs in has. */

export type Folder = 'audio' | 'covers';

export const filesSupported = (): boolean =>
  typeof navigator !== 'undefined' && !!navigator.storage?.getDirectory && typeof Worker !== 'undefined';

const fileName = (key: string) => encodeURIComponent(key);

let root: Promise<FileSystemDirectoryHandle> | null = null;
const folders = new Map<Folder, Promise<FileSystemDirectoryHandle>>();
function folder(name: Folder): Promise<FileSystemDirectoryHandle> {
  root ??= navigator.storage.getDirectory();
  let dir = folders.get(name);
  if (!dir) {
    dir = root.then((r) => r.getDirectoryHandle(name, { create: true }));
    folders.set(name, dir);
  }
  return dir;
}

let writer: Worker | null = null;
let asked = 0;
const answers = new Map<number, { resolve: () => void; reject: (e: Error) => void }>();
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
  return writer;
}

/** The browser said there is no more room for the site (`QuotaExceededError`). */
export const roomRanOut = (e: unknown): boolean =>
  e instanceof DOMException && (e.name === 'QuotaExceededError' || e.code === 22);

/** The blob written as the file of this key in this folder (a file there before is written over). */
export function writeFile(dir: Folder, key: string, blob: Blob): Promise<void> {
  const id = ++asked;
  return new Promise<void>((resolve, reject) => {
    answers.set(id, { resolve, reject });
    worker().postMessage({ id, dir, name: fileName(key), blob });
  });
}

/** The file of this key, or null when there is none. */
export async function readFile(dir: Folder, key: string): Promise<File | null> {
  try {
    return await (await (await folder(dir)).getFileHandle(fileName(key))).getFile();
  } catch (e) {
    if (e instanceof DOMException && e.name === 'NotFoundError') return null;
    throw e;
  }
}

export async function removeFile(dir: Folder, key: string): Promise<void> {
  try {
    await (await folder(dir)).removeEntry(fileName(key));
  } catch (e) {
    if (!(e instanceof DOMException && e.name === 'NotFoundError')) throw e;
  }
}

/** A whole folder gone (the account leaves the device). */
export async function removeFolder(dir: Folder): Promise<void> {
  root ??= navigator.storage.getDirectory();
  folders.delete(dir);
  try {
    await (await root).removeEntry(dir, { recursive: true });
  } catch (e) {
    if (!(e instanceof DOMException && e.name === 'NotFoundError')) throw e;
  }
}

// --- covers kept: what an <img> shows from the device -------------------------------------------------------

const images = new Map<string, string>(); // an image's address -> its kept file (an object URL)
const standIns = new Map<string, string>(); // a larger image of the same cover -> the kept smaller one
let imagesVersion = 0;
const imageSubs = new Set<() => void>();

/** A cover kept on the device, shown for its address (`stands` — larger ones of the same cover: shown for them too
 * when the Hub cannot be reached, a smaller cover better than none). */
export function holdImage(url: string, file: Blob, stands: readonly (string | null | undefined)[] = []) {
  const old = images.get(url);
  if (old) URL.revokeObjectURL(old);
  const local = URL.createObjectURL(file);
  images.set(url, local);
  for (const s of stands) if (s && s !== url) standIns.set(s, local);
  imagesVersion++;
  imageSubs.forEach((f) => f());
}

/** The address an <img> shows: the kept file of it, if the device has one. */
export function useKeptImage(src: string | null | undefined): string | null | undefined {
  useSyncExternalStore((cb) => {
    imageSubs.add(cb);
    return () => void imageSubs.delete(cb);
  }, () => imagesVersion, () => 0);
  if (!src) return src;
  return images.get(src) ?? (hubReachable() ? undefined : standIns.get(src)) ?? src;
}
