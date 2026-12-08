import { useSyncExternalStore } from 'react';
import {
  because,
  getListenState,
  idOf,
  manualPlayable,
  onWave,
  rt,
  setModes,
  setState,
  shuffled,
  subscribeListening,
  type ListenState,
  type SmartHooks,
} from './listenState';
import type { ListenTrack } from './listenTrack';

/** On: the tracks after the current one go in random order; off: back to the list's own order (a smart shuffle ends:
 * its recommendations leave the queue). */
function setShuffle(on: boolean) {
  const s = getListenState();
  const wasSmart = s.smart;
  if (!on) rt.smartChosen = false;
  setModes({ shuffle: on });
  if (wasSmart && !on) {
    rt.smartHooks?.end();
    setState({ smart: false });
  }
  const cur = getListenState();
  if (!cur.track || onWave()) return;
  const current = cur.queue[cur.index];
  if (on) {
    if (wasSmart) return;
    rt.unshuffled = cur.queue.filter((t) => !t.queued);
    setState({ queue: [current, ...shuffled(cur.queue.filter((_, i) => i !== cur.index))], index: 0 });
  } else {
    const base = rt.unshuffled ?? cur.queue;
    const own = cur.queue.filter((t) => !t.rec);
    let queue: readonly ListenTrack[];
    if (current.rec || current.queued) {
      // The current track is outside the list. Put the remaining list tracks after it in their original order.
      const left = new Set(cur.queue.slice(cur.index + 1).filter((t) => !t.rec));
      queue = [current, ...base.filter((t) => left.has(t)), ...[...left].filter((t) => !base.includes(t))];
    } else {
      queue = [...base.filter((t) => own.includes(t)), ...own.filter((t) => !base.includes(t))];
    }
    rt.unshuffled = null;
    setState({ queue, index: Math.max(0, queue.indexOf(current)) });
  }
  rt.prefetchNext();
}

/** The shuffle button: off → shuffle → smart shuffle (only where the playing list can have one: a playlist or
 * «Любимое», and the setting on) → off. */
export function cycleShuffle() {
  if (onWave()) return;
  const s = getListenState();
  if (!s.shuffle) return setShuffle(true);
  if (s.smart) return setShuffle(false);
  if (s.track && rt.smartHooks?.canStart()) {
    rt.smartChosen = true;
    setModes({});
    setState({ smart: true });
    rt.smartHooks.begin((rt.unshuffled ?? s.queue).filter((t) => !t.rec && !t.queued), s.queue[s.index]);
    return;
  }
  setShuffle(false);
}

/** The shuffle button of a list's page (beside its ▶): the same round — off → shuffle → smart shuffle (`canSmart`:
 * the page is a playlist's or «Любимое») → off. It is the choice for what ▶ starts; a list of this page that plays
 * already takes it at once. */
export function cyclePageShuffle(canSmart: boolean) {
  const s = getListenState();
  if (!s.shuffle) return setShuffle(true);
  if (rt.smartChosen || !canSmart) return setShuffle(false);
  if (s.track && !onWave() && rt.smartHooks?.canStart()) return cycleShuffle();
  rt.smartChosen = true;
  setModes({});
}

export function registerSmart(hooks: SmartHooks) {
  rt.smartHooks = hooks;
}

/** The smart shuffle chosen (the last choice of the button); `smart` of the state is whether the playing list has it. */
export function useSmartChosen(): boolean {
  return useSyncExternalStore(subscribeListening, () => rt.smartChosen);
}

/** The Hub did not answer or the session is over: the plain shuffle goes on. */
export function endSmart() {
  if (getListenState().smart) setState({ smart: false });
}

export const hasNext = (s: ListenState) => s.queue.slice(s.index + 1).some((t) => !t.unavailable) ||
  s.manualQueue.some((entry) => !rt.failedManualEntries.has(entry.key) && manualPlayable(entry, s.context));

export const hasPrev = (s: ListenState) => s.queue.slice(0, s.index).some((t) => !t.unavailable);

/** Recommendations into the queue, each right after the own song it names (not behind the player). */
export function insertAfterOwn(items: ReadonlyArray<{ after: string; track: ListenTrack }>) {
  const s = getListenState();
  if (!s.track || !items.length) return;
  const queue = [...s.queue];
  let added = 0;
  for (const { after, track } of items) {
    if (queue.some((t) => t.ref === track.ref)) continue;
    const i = queue.findIndex((t) => !t.rec && idOf(t) === after);
    if (i < 0 || i < s.index) continue;
    queue.splice(i + 1, 0, track);
    added++;
  }
  if (!added) return;
  setState({ queue });
  const nextState = getListenState();
  if (nextState.phase === 'ended' && hasNext(nextState)) {
    because('smart-insert');
    rt.advance(true);
  } else if (nextState.phase !== 'error') {
    rt.prefetchNext();
  }
}

/** «+»: the recommendation became the list's own song (no ✨ any more). */
export function markOwn(ref: string) {
  const s = getListenState();
  if (!s.queue.some((t) => t.ref === ref && t.rec)) return;
  const queue = s.queue.map((t) => (t.ref === ref && t.rec ? { ...t, rec: null } : t));
  setState({ queue, track: queue[s.index] ?? s.track });
}

export function cycleRepeat() {
  const r = getListenState().repeat;
  setModes({ repeat: r === 'off' ? 'all' : r === 'all' ? 'one' : 'off' });
  rt.prefetchNext();
}

/** Takes a track that is not the current one out of the queue. */
export function removeFromQueue(index: number) {
  const s = getListenState();
  if (index === s.index || index < 0 || index >= s.queue.length) return;
  setState({ queue: s.queue.filter((_, i) => i !== index), index: index < s.index ? s.index - 1 : s.index });
  rt.prefetchNext();
}

/** Moves a track of the queue to another place (the current one too). */
export function moveInQueue(from: number, to: number) {
  const s = getListenState();
  const q = [...s.queue];
  if (from === to || from < 0 || to < 0 || from >= q.length || to >= q.length) return;
  const [t] = q.splice(from, 1);
  q.splice(to, 0, t);
  // where the playing track is now — counted, not looked up: the same track may stand in the queue twice
  const i = s.index;
  const index = from === i ? to : from < i && to >= i ? i - 1 : from > i && to <= i ? i + 1 : i;
  setState({ queue: q, index });
  rt.prefetchNext();
}

/** More tracks of a list were loaded (search results): if it is the list playing, it plays on through them too. */
export function extendQueue(list: readonly ListenTrack[]) {
  const s = getListenState();
  const q = s.queue.filter((track) => !track.queued);
  // the playing queue is the list as it was: the same refs in the same order
  if (!s.track || list.length <= q.length || q.some((t, i) => t.ref !== list[i].ref)) return;
  setState({ queue: [...s.queue, ...list.slice(q.length)] });
  if (s.phase !== 'error' && s.phase !== 'ended') rt.prefetchNext();
}

/** The tracks after the current one are replaced (the Hub picked «Моя волна» anew, `lib/wave.ts`). A queue that ran
 * out meanwhile plays on. */
export function replaceUpcoming(list: readonly ListenTrack[]) {
  const s = getListenState();
  if (!s.track) return;
  const ended = s.phase === 'ended';
  setState({ queue: [...s.queue.slice(0, s.index + 1), ...list] });
  const cur = getListenState();
  if (ended && !rt.pendingPlayback && hasNext(cur)) {
    because('wave-refill');
    rt.advance(true);
  } else if (cur.phase !== 'error') {
    rt.prefetchNext();
  }
}
