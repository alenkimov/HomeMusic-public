import { api, errorMessage } from '../api/client';
import type { ListenTrack } from './listenTrack';
import { loadManualQueue, saveManualQueue } from './listenStore';
import { flushOutbox, keep, onChange, onSettled, queueSourceKey, waiting } from './outbox';
import { newEventId } from './plays';
import { hubReachable } from './reach';
import { toast } from './ui';

export interface RemoteQueueEntry {
  id: number;
  track: ListenTrack;
  source_key?: string;
}

export interface ManualQueueEntry {
  key: string;
  track: ListenTrack;
  id?: number;
}

let account: number | null = null;
let remote: RemoteQueueEntry[] = [];
let revision = 0;
let received = false;
let view: readonly ManualQueueEntry[] = [];
const subscribers = new Set<() => void>();

function publish() {
  const pending = account === null ? [] : waiting();
  const removed = new Set(pending.flatMap((change) => change.kind === 'queue-remove'
    ? [...change.ids.map(String), ...change.sourceKeys] : []));
  let list: ManualQueueEntry[] = remote.map((entry) => ({ ...entry, key: entry.source_key ?? String(entry.id) }));
  const synced = new Set(list.map((entry) => entry.key));
  for (const change of pending) {
    if (change.kind !== 'queue-add') continue;
    const batch = change.tracks
      .map((track, index) => ({ key: queueSourceKey(change.key, index), track }))
      .filter((entry) => !synced.has(entry.key));
    if (!batch.length) continue;
    list = change.front ? [...batch, ...list] : [...list, ...batch];
  }
  view = list.filter((entry) => !removed.has(entry.key));
  subscribers.forEach((notify) => notify());
}

export const pendingManualQueue = () => view;
export function onManualQueueChange(notify: () => void) {
  subscribers.add(notify);
}

function accept(account: number, entries: RemoteQueueEntry[]) {
  received = true;
  remote = entries;
  publish();
  void saveManualQueue(account, entries).catch((e) => console.debug('manual queue save failed', e));
}

export async function restoreManualQueue(user: number | null) {
  revision++;
  account = user;
  received = false;
  remote = [];
  publish();
  if (user === null) return;
  const cached = await loadManualQueue(user).catch((e) => {
    console.debug('manual queue load failed', e);
    return undefined;
  });
  if (cached && user === account && !received) {
    remote = cached;
    publish();
  }
}

export async function refreshManualQueue() {
  const user = account;
  if (user === null || !hubReachable()) return;
  const read = ++revision;
  try {
    const entries = await api.manualQueue(AbortSignal.timeout(10_000));
    if (read === revision) accept(user, entries);
  } catch { /* Keep the last server snapshot on this device. */ }
}

onChange(publish);
onSettled((change, result, user) => {
  if (user !== account || (change.kind !== 'queue-add' && change.kind !== 'queue-remove')) return;
  revision++;
  accept(user, result as RemoteQueueEntry[]);
});

function canWriteDirectly() {
  return hubReachable() && !waiting().some((change) => change.kind === 'queue-add' || change.kind === 'queue-remove');
}

async function enqueueTracks(
  tracks: readonly ListenTrack[],
  options?: { front?: boolean },
): Promise<{ count: number; firstEntryKey: string | null }> {
  const user = account;
  if (!tracks.length || user === null) return { count: 0, firstEntryKey: null };
  const front = Boolean(options?.front);
  let count = 0;
  let firstEntryKey: string | null = null;
  try {
    for (let i = 0; i < tracks.length && user === account; i += 400) {
      const batch = tracks.slice(i, i + 400);
      const key = newEventId();
      if (keep({ kind: 'queue-add', key, tracks: batch, ...(front ? { front: true } : {}) })) {
        count += batch.length;
        firstEntryKey ??= queueSourceKey(key, 0);
      } else if (canWriteDirectly()) {
        const added = (await api.appendManualQueue(batch, user, key, [], front)).count;
        count += added;
        if (added > 0) firstEntryKey ??= queueSourceKey(key, 0);
        await refreshManualQueue();
      } else {
        throw new Error('Не удалось сохранить очередь на устройстве');
      }
    }
  } catch (e) {
    toast(errorMessage(e), 'error');
  } finally {
    if (user === account && hubReachable()) void flushOutbox();
  }
  return { count, firstEntryKey: count > 0 ? firstEntryKey : null };
}

/** Queue the same ordered request online and offline. The local entries use the server's idempotency keys. */
export async function addToQueue(tracks: readonly ListenTrack[], options?: { front?: boolean }): Promise<number> {
  return (await enqueueTracks(tracks, options)).count;
}

/** Queue a single track and return its exact `web:<key>:0` entry key when enqueued, or `null` otherwise. */
export async function addOneToQueue(track: ListenTrack, options?: { front?: boolean }): Promise<string | null> {
  return (await enqueueTracks([track], options)).firstEntryKey;
}

/** Insert tracks at the very front of the manual queue so they play immediately after the current track. */
export const addToQueueNext = (tracks: readonly ListenTrack[]): Promise<number> => addToQueue(tracks, { front: true });

/** Remove by the stable key, including an entry whose upload may be in flight. */
export async function removeManualQueue(keys: readonly string[]): Promise<number> {
  const user = account;
  if (!keys.length || user === null) return 0;
  let count = 0;
  try {
    for (let i = 0; i < keys.length && user === account; i += 400) {
      const batch = keys.slice(i, i + 400);
      const ids = batch.filter((key) => !key.startsWith('web:')).map(Number);
      const sourceKeys = batch.filter((key) => key.startsWith('web:'));
      if (keep({ kind: 'queue-remove', key: newEventId(), ids, sourceKeys })) count += batch.length;
      else if (canWriteDirectly()) {
        count += (await api.removeManualQueue(ids, sourceKeys, user)).count;
        await refreshManualQueue();
      } else throw new Error('Не удалось сохранить очередь на устройстве');
    }
  } catch (e) {
    toast(errorMessage(e), 'error');
  } finally {
    if (user === account && hubReachable()) void flushOutbox();
  }
  return count;
}
