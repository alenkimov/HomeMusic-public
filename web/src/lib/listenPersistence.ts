import {
  because,
  getListenState,
  listenBusy,
  placesOf,
  rt,
  setState,
  type PlaybackSnapshot,
  type RepeatMode,
} from './listenState';
import { dropQueue, loadQueue, saveQueue } from './listenStore';
import { isUpload, type ListenTrack } from './listenTrack';
import { restoreManualQueue } from './manualQueue';
import { OFFLINE_WAVE } from './offlineWave';
import { newEventId, newLaunch, routeListId, type Launch } from './plays';

const SESSION_KEY = 'hm-listen-session:';
const RELOAD_AUTOPLAY_KEY = 'hm-reload-autoplay';
const RELOAD_AUTOPLAY_TTL_MS = 25_000;
const RESTART_AUTOPLAY_KEY = 'hm-restart-autoplay';
const RESTART_AUTOPLAY_TTL_MS = 60_000;

export function markReloadAutoplay(): void {
  if (!listenBusy()) return;
  try {
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.setItem(RELOAD_AUTOPLAY_KEY, String(Date.now()));
    }
  } catch (e) {
    console.debug('reload autoplay write failed', e);
  }
}

export function markRestartAutoplay(force = false): void {
  if (!force && !listenBusy()) return;
  const stamp = String(Date.now());
  try {
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.setItem(RELOAD_AUTOPLAY_KEY, stamp);
    }
  } catch (e) {
    console.debug('restart sessionStorage write failed', e);
  }
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(RESTART_AUTOPLAY_KEY, stamp);
    }
  } catch (e) {
    console.debug('restart localStorage write failed', e);
  }
}

function consumeReloadAutoplay(): boolean {
  let ok = false;
  try {
    if (typeof sessionStorage !== 'undefined') {
      const raw = sessionStorage.getItem(RELOAD_AUTOPLAY_KEY);
      if (raw) {
        sessionStorage.removeItem(RELOAD_AUTOPLAY_KEY);
        const ts = Number(raw);
        if (Number.isFinite(ts) && Date.now() - ts < RELOAD_AUTOPLAY_TTL_MS) ok = true;
      }
    }
  } catch (e) {
    console.debug('reload autoplay read failed', e);
  }
  try {
    if (typeof localStorage !== 'undefined') {
      const raw = localStorage.getItem(RESTART_AUTOPLAY_KEY);
      if (raw) {
        localStorage.removeItem(RESTART_AUTOPLAY_KEY);
        const ts = Number(raw);
        if (Number.isFinite(ts) && Date.now() - ts < RESTART_AUTOPLAY_TTL_MS) ok = true;
      }
    }
  } catch (e) {
    console.debug('restart autoplay read failed', e);
  }
  return ok;
}

/** What a reload goes on from, small enough to write every second; the queue it plays is kept apart
 * (`lib/listenStore.ts`) and named by `queueId`. */
interface SavedSession {
  version: 3;
  queueId: string;
  index: number;
  context: string;
  listId?: string | null;
  page?: string;
  /** the list's launch: a reload goes on with the same one */
  launch?: Launch;
  position: number;
  autoplay: boolean;
  shuffle: boolean;
  repeat: RepeatMode;
  smart?: boolean;
}

export function snapshotForTransfer() {
  const s = getListenState();
  const { track, queue, index, context, listId, page, phase, shuffle, smart, repeat } = s;
  if (!track || rt.pendingPlayback || context === OFFLINE_WAVE || queue.some(isUpload) || !['playing', 'paused'].includes(phase)
    || (rt.activeManual && !rt.activeManual.started)) return null;
  const revision = rt.seekRevision;
  const autoplay = phase === 'playing';
  const snapshot: PlaybackSnapshot = {
    queue: [...queue], index, context, listId, page, autoplay, shuffle, smart, repeat,
    position: rt.pendingSeek || rt.audio?.currentTime || 0,
    originalOrder: placesOf(queue, rt.unshuffled),
  };
  const isCurrent = () => {
    const cur = getListenState();
    return !rt.pendingPlayback && cur.queue === queue && cur.index === index && cur.track === track
      && cur.shuffle === shuffle && cur.repeat === repeat && cur.smart === smart && rt.seekRevision === revision
      && (autoplay ? cur.phase === 'playing' || cur.phase === 'loading' : cur.phase === 'paused');
  };
  return { snapshot, isCurrent };
}

export function startTransferredPlayback(snapshot: PlaybackSnapshot, position: () => number) {
  rt.listRevision++;
  rt.failedManualEntries.clear();
  rt.smartHooks?.end();
  rt.unshuffled = snapshot.originalOrder?.map((i) => snapshot.queue[i]) ?? null;
  rt.listContext = snapshot.context;
  rt.listId = snapshot.listId ?? routeListId(snapshot.page);
  rt.listPage = snapshot.page;
  rt.listLaunch = newLaunch(rt.listContext);
  setState({ listId: rt.listId, shuffle: snapshot.shuffle, smart: snapshot.smart, repeat: snapshot.repeat });
  because('transfer');
  rt.start(snapshot.queue, snapshot.index, { position, autoplay: snapshot.autoplay, immediate: true });
  rt.smartHooks?.restored();
}

export function finishOutgoingPlayback() {
  rt.reportEnd(false, false, true);
  rt.stopListening();
}

export function persistListening(force = false) {
  if (rt.sessionAccount === null || (!force && Date.now() - rt.lastSaved < 1000)) return;
  const account = rt.sessionAccount;
  const s = getListenState();
  try {
    const key = SESSION_KEY + account;
    const unplayedManual = rt.activeManual != null && !rt.activeManual.started;
    const skip = unplayedManual ? s.index : null;
    rt.lastSaved = Date.now();
    if (!s.track || s.queue.length - (skip === null ? 0 : 1) <= 0) {
      localStorage.removeItem(key);
      rt.savedQueueOf = null;
      void dropQueue(account).catch((e) => console.debug('dropQueue failed', e));
      return;
    }
    if (!rt.savedQueueOf || rt.savedQueueOf.queue !== s.queue || rt.savedQueueOf.unshuffled !== rt.unshuffled || rt.savedQueueOf.skip !== skip) {
      const queue = skip === null ? [...s.queue] : s.queue.filter((_, i) => i !== skip);
      const originalOrder = placesOf(queue, rt.unshuffled);
      rt.savedQueueOf = { queue: s.queue, unshuffled: rt.unshuffled, skip };
      rt.savedQueueId = newEventId();
      void saveQueue(account, { id: rt.savedQueueId, queue, originalOrder }).catch((e) => console.debug('saveQueue failed', e));
    }
    const saved: SavedSession = {
      version: 3, queueId: rt.savedQueueId, index: unplayedManual ? Math.max(0, s.index - 1) : s.index,
      context: s.context, listId: s.listId, page: s.page, launch: rt.listLaunch,
      position: unplayedManual ? 0 : s.position, autoplay: !unplayedManual && listenBusy(),
      shuffle: s.shuffle, smart: s.smart, repeat: s.repeat,
    };
    localStorage.setItem(key, JSON.stringify(saved));
  } catch { /* Playback remains available when storage is full or disabled. */ }
}

/** Position the persisted session at `nextIndex` (`0:00`, `autoplay: true`) right before an app self-update restart
 * triggered at natural track end, so the relaunched app seamlessly continues the playlist on the next track. */
export function persistNextTrackForRestart(nextIndex: number): void {
  persistListening(true);
  if (rt.sessionAccount === null) return;
  const s = getListenState();
  if (nextIndex < 0 || nextIndex >= s.queue.length || !rt.savedQueueId) return;
  try {
    const key = SESSION_KEY + rt.sessionAccount;
    const saved: SavedSession = {
      version: 3,
      queueId: rt.savedQueueId,
      index: nextIndex,
      context: s.context,
      listId: s.listId,
      page: s.page,
      launch: rt.listLaunch,
      position: 0,
      autoplay: true,
      shuffle: s.shuffle,
      smart: s.smart,
      repeat: s.repeat,
    };
    localStorage.setItem(key, JSON.stringify(saved));
    markRestartAutoplay(true);
  } catch (e) {
    console.debug('persistNextTrackForRestart failed', e);
  }
}

/** Restore only after /me confirms the account. */
export function restoreListening(account: number | null) {
  if (rt.sessionAccount === account) return;
  if (rt.sessionAccount !== null) rt.stopListening();
  rt.queueConfirmations.clear();
  rt.failedManualEntries.clear();
  rt.sessionAccount = account;
  void restoreManualQueue(account);
  rt.savedQueueOf = null;
  if (account === null) return;
  void restoreSaved(account);
}

const restoredSubs = new Set<() => void>();
/** Called each time a saved session has been played on from (`restoreListening`): it comes a moment after the
 * page is up, the queue being read from IndexedDB — what goes with it («Моя волна») is picked up then. */
export function onListeningRestored(fn: () => void): () => void {
  restoredSubs.add(fn);
  return () => restoredSubs.delete(fn);
}

/** The session saved for `account` and the queue it names, played on from where it was — unless the user started
 * something meanwhile (the queue is read from IndexedDB, a moment after the page is up). */
async function restoreSaved(account: number) {
  try {
    const saved = JSON.parse(localStorage.getItem(SESSION_KEY + account) ?? 'null') as SavedSession | null;
    if (!saved || saved.version !== 3 || typeof saved.queueId !== 'string') return;
    const kept = await loadQueue(account);
    if (rt.sessionAccount !== account || getListenState().track || !kept || kept.id !== saved.queueId) return;
    const queue = kept.queue;
    const validTrack = (t: ListenTrack) => t && typeof t.ref === 'string' && !!t.ref && typeof t.title === 'string' && typeof t.artist === 'string';
    if (!Array.isArray(queue) || !queue.length || !queue.every(validTrack)
      || !Number.isInteger(saved.index) || saved.index < 0 || saved.index >= queue.length
      || typeof saved.context !== 'string' || !Number.isFinite(saved.position) || saved.position < 0) return;
    rt.unshuffled = Array.isArray(kept.originalOrder) && kept.originalOrder.every((i) => Number.isInteger(i) && i >= 0 && i < queue.length)
      ? kept.originalOrder.map((i) => queue[i]) : null;
    rt.listContext = saved.context;
    rt.listPage = typeof saved.page === 'string' ? saved.page : '';
    rt.listId = typeof saved.listId === 'string' ? saved.listId : routeListId(rt.listPage);
    rt.listLaunch = saved.launch && typeof saved.launch.id === 'string' && saved.launch.id
      ? { id: saved.launch.id, origin: typeof saved.launch.origin === 'string' ? saved.launch.origin : null }
      : newLaunch(saved.context);
    setState({ listId: rt.listId, shuffle: saved.shuffle === true, smart: saved.smart === true, repeat: saved.repeat === 'all' || saved.repeat === 'one' ? saved.repeat : 'off' });
    const shouldAutoplay = saved.autoplay === true && consumeReloadAutoplay();
    because('restore');
    rt.start(queue, saved.index, { position: saved.position, autoplay: shouldAutoplay, immediate: true });
    rt.smartHooks?.restored();
    for (const fn of restoredSubs) fn();
  } catch { /* Ignore an incomplete or obsolete snapshot. */ }
}
