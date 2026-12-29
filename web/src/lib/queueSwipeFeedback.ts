import { useSyncExternalStore } from 'react';
import type { SwipeActionContext } from '../components/SwipeRow';
import { getAppearanceUiSnapshot } from './appearance';
import { getListenState } from './listenState';
import type { ListenTrack } from './listenTrack';
import { addOneToQueue, removeManualQueue } from './manualQueue';
import { toast } from './ui';

export interface QueueSwipeFlight {
  id: number;
  coverSrc: string | null;
  sx: number;
  sy: number;
  tx: number;
  ty: number;
  arcRight: boolean;
  front: boolean;
  track: ListenTrack;
  title: string;
  queueTotal: number;
}

export interface QueueSwipeLanding {
  id: number;
  front: boolean;
  track: ListenTrack;
  title: string;
  queueTotal: number;
}

export interface QueueSwipeUndoBanner {
  id: number;
  entryKey: string;
  front: boolean;
  track: ListenTrack;
  title: string;
  queueTotal: number;
}

export interface QueueSwipeFeedbackState {
  flights: readonly QueueSwipeFlight[];
  landing: QueueSwipeLanding | null;
  pulseId: number;
  pulsing: boolean;
  ringing: boolean;
  undoBanner: QueueSwipeUndoBanner | null;
}

const EMPTY_STATE: QueueSwipeFeedbackState = {
  flights: [],
  landing: null,
  pulseId: 0,
  pulsing: false,
  ringing: false,
  undoBanner: null,
};

let state: QueueSwipeFeedbackState = EMPTY_STATE;
let nextId = 1;
let landingTimer: ReturnType<typeof setTimeout> | undefined;
let pulseTimer: ReturnType<typeof setTimeout> | undefined;
let ringTimer: ReturnType<typeof setTimeout> | undefined;
let undoTimer: ReturnType<typeof setTimeout> | undefined;
const flightCommitters = new Map<number, () => void>();
const flightSafetyTimers = new Map<number, ReturnType<typeof setTimeout>>();
const listeners = new Set<() => void>();

function emit(): void {
  for (const listener of listeners) listener();
}

function setFeedbackState(patch: Partial<QueueSwipeFeedbackState>): void {
  state = { ...state, ...patch };
  emit();
}

export function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

export function subscribeQueueSwipeFeedback(cb: () => void): () => void {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

export function getQueueSwipeFeedback(): QueueSwipeFeedbackState {
  return state;
}

export function useQueueSwipeFeedback(): QueueSwipeFeedbackState {
  return useSyncExternalStore(subscribeQueueSwipeFeedback, getQueueSwipeFeedback, getQueueSwipeFeedback);
}

/** Completes an active flight once, removing its portal node and committing the landed MiniPlayer state. */
export function finishQueueSwipeFlight(flightId: number): void {
  const safety = flightSafetyTimers.get(flightId);
  if (safety !== undefined) {
    clearTimeout(safety);
    flightSafetyTimers.delete(flightId);
  }
  const commit = flightCommitters.get(flightId);
  const exists = state.flights.some((f) => f.id === flightId);
  if (!commit && !exists) return;
  flightCommitters.delete(flightId);
  if (exists) setFeedbackState({ flights: state.flights.filter((f) => f.id !== flightId) });
  commit?.();
}

export function undoLastSwipeQueue(): void {
  const banner = state.undoBanner;
  if (!banner) return;
  if (undoTimer !== undefined) {
    clearTimeout(undoTimer);
    undoTimer = undefined;
  }
  setFeedbackState({ undoBanner: null });
  if (typeof navigator !== 'undefined') navigator.vibrate?.(8);
  void removeManualQueue([banner.entryKey]);
}

export function resetQueueSwipeFeedbackForTests(): void {
  if (landingTimer !== undefined) {
    clearTimeout(landingTimer);
    landingTimer = undefined;
  }
  if (pulseTimer !== undefined) {
    clearTimeout(pulseTimer);
    pulseTimer = undefined;
  }
  if (ringTimer !== undefined) {
    clearTimeout(ringTimer);
    ringTimer = undefined;
  }
  if (undoTimer !== undefined) {
    clearTimeout(undoTimer);
    undoTimer = undefined;
  }
  for (const t of flightSafetyTimers.values()) clearTimeout(t);
  flightSafetyTimers.clear();
  flightCommitters.clear();
  state = EMPTY_STATE;
  emit();
}

/** Enqueues a swiped track and triggers the active `queue_swipe_style` feedback without top success toasts. */
export async function performTrackSwipeQueue(opts: {
  needsFile: boolean;
  track: ListenTrack | undefined;
  title: string;
  front: boolean;
  ctx: SwipeActionContext;
}): Promise<void> {
  if (opts.needsFile) {
    toast('У трека нет файла: выберите его в меню', 'info');
    return;
  }
  const track = opts.track;
  if (!track) return;

  const startRect = (opts.ctx.coverEl ?? opts.ctx.rowEl)?.getBoundingClientRect() ?? null;
  const style = getAppearanceUiSnapshot().queue_swipe_style;

  if (
    style === 'undo' &&
    opts.ctx.rowEl &&
    !prefersReducedMotion() &&
    typeof opts.ctx.rowEl.animate === 'function'
  ) {
    const startX = opts.ctx.dx || 0;
    const peakX = opts.front ? Math.min(startX - 28, -112) : Math.max(startX + 28, 112);
    opts.ctx.rowEl.animate(
      [
        { transform: `translate3d(${startX}px, 0, 0) scale(1)`, opacity: 0.92 },
        { transform: `translate3d(${peakX}px, 0, 0) scale(0.965)`, opacity: 0.38, offset: 0.32 },
        { transform: 'translate3d(0, 0, 0) scale(1)', opacity: 1 },
      ],
      { duration: 340, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' },
    );
  }

  const entryKey = await addOneToQueue(track, { front: opts.front });
  if (!entryKey) return;

  const queueTotal = Math.max(1, getListenState().manualQueue.length);
  const activeStyle = getAppearanceUiSnapshot().queue_swipe_style;

  if (activeStyle === 'undo') {
    if (undoTimer !== undefined) clearTimeout(undoTimer);
    const id = nextId++;
    setFeedbackState({
      landing: null,
      undoBanner: {
        id,
        entryKey,
        front: opts.front,
        track,
        title: opts.title,
        queueTotal,
      },
    });
    undoTimer = setTimeout(() => {
      undoTimer = undefined;
      if (state.undoBanner?.id === id) setFeedbackState({ undoBanner: null });
    }, 2400);
    return;
  }

  const commitLanding = () => {
    if (landingTimer !== undefined) clearTimeout(landingTimer);
    if (pulseTimer !== undefined) clearTimeout(pulseTimer);
    if (ringTimer !== undefined) clearTimeout(ringTimer);
    const id = nextId++;
    const pulseSeq = state.pulseId + 1;
    const animatePulse = !prefersReducedMotion();
    setFeedbackState({
      pulseId: pulseSeq,
      pulsing: animatePulse,
      ringing: animatePulse,
      landing: {
        id,
        front: opts.front,
        track,
        title: opts.title,
        queueTotal,
      },
    });
    if (animatePulse) {
      pulseTimer = setTimeout(() => {
        pulseTimer = undefined;
        if (state.pulseId === pulseSeq) setFeedbackState({ pulsing: false });
      }, 240);
      ringTimer = setTimeout(() => {
        ringTimer = undefined;
        if (state.pulseId === pulseSeq) setFeedbackState({ ringing: false });
      }, 520);
    }
    landingTimer = setTimeout(() => {
      landingTimer = undefined;
      if (state.landing?.id === id) setFeedbackState({ landing: null });
    }, 1800);
  };

  if (
    prefersReducedMotion() ||
    !startRect ||
    startRect.width <= 0 ||
    typeof document === 'undefined' ||
    typeof requestAnimationFrame !== 'function'
  ) {
    commitLanding();
    return;
  }

  requestAnimationFrame(() => {
    const targetEl =
      document.querySelector<HTMLElement>('[data-mini-next-btn]') ??
      document.querySelector<HTMLElement>('[data-mini-player-box]');
    if (!targetEl) {
      commitLanding();
      return;
    }
    const targetRect = targetEl.getBoundingClientRect();
    if (targetRect.width <= 0) {
      commitLanding();
      return;
    }
    const flightId = nextId++;
    const flight: QueueSwipeFlight = {
      id: flightId,
      coverSrc: track.cover_small_url ?? track.cover_url ?? null,
      sx: startRect.left,
      sy: startRect.top,
      tx: targetRect.left + targetRect.width / 2 - 22,
      ty: targetRect.top + targetRect.height / 2 - 22,
      arcRight: !opts.front,
      front: opts.front,
      track,
      title: opts.title,
      queueTotal,
    };
    flightCommitters.set(flightId, commitLanding);
    flightSafetyTimers.set(
      flightId,
      setTimeout(() => finishQueueSwipeFlight(flightId), 550),
    );
    setFeedbackState({ flights: [...state.flights, flight] });
  });
}
