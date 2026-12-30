import { useEffect, useSyncExternalStore } from 'react';

const VELOCITY_THRESHOLD_PX_S = 1200;
const MIN_DELTA_MS = 16;
const SETTLE_MS = 160;
const MAX_SEEN_COVERS = 100;

let deferNewImages = false;
let railScrubbing = false;
let settleTimer: number | undefined;
let lastY = 0;
let lastTime = 0;
let listening = false;
const listeners = new Set<() => void>();
const seenCoverUrls = new Set<string>();

function notify() {
  for (const fn of listeners) fn();
}

function setDefer(next: boolean) {
  if (deferNewImages === next) return;
  deferNewImages = next;
  notify();
}

function scheduleSettle() {
  if (typeof window === 'undefined') return;
  if (settleTimer !== undefined) window.clearTimeout(settleTimer);
  settleTimer = window.setTimeout(() => {
    settleTimer = undefined;
    if (!railScrubbing) setDefer(false);
  }, SETTLE_MS);
}

function onScroll() {
  if (typeof window === 'undefined') return;
  const now = performance.now();
  const y = window.scrollY;
  const dt = now - lastTime;
  if (dt >= MIN_DELTA_MS) {
    const velocity = (Math.abs(y - lastY) / dt) * 1000;
    lastY = y;
    lastTime = now;
    if (velocity > VELOCITY_THRESHOLD_PX_S) {
      setDefer(true);
      if (!railScrubbing) scheduleSettle();
    }
  }
}

function attach() {
  if (listening || typeof window === 'undefined') return;
  listening = true;
  lastY = window.scrollY;
  lastTime = performance.now();
  window.addEventListener('scroll', onScroll, { passive: true });
}

function detach() {
  if (!listening || typeof window === 'undefined') return;
  listening = false;
  window.removeEventListener('scroll', onScroll);
}

function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  if (listeners.size === 1) attach();
  return () => {
    listeners.delete(fn);
    if (listeners.size === 0) detach();
  };
}

function markCoverSeen(url: string) {
  if (seenCoverUrls.has(url)) {
    seenCoverUrls.delete(url);
    seenCoverUrls.add(url);
    return;
  }
  seenCoverUrls.add(url);
  while (seenCoverUrls.size > MAX_SEEN_COVERS) {
    const oldest = seenCoverUrls.values().next().value;
    if (oldest === undefined) break;
    seenCoverUrls.delete(oldest);
  }
}

/** Toggle fast-scrub deferral while dragging `ListIndexRail`. */
export function setRailScrubbing(active: boolean): void {
  if (railScrubbing === active) return;
  railScrubbing = active;
  if (active) {
    if (settleTimer !== undefined && typeof window !== 'undefined') {
      window.clearTimeout(settleTimer);
      settleTimer = undefined;
    }
    setDefer(true);
  } else if (deferNewImages) {
    scheduleSettle();
  }
}

/** Whether the list is currently flying fast or scrubbing the index rail. */
export function useIsFastScrolling(): boolean {
  return useSyncExternalStore(subscribe, () => deferNewImages, () => false);
}

/** Defer mounting uncached `<img src=...>` covers during fast scrolling or rail scrubbing to avoid WebKit decode OOM. */
export function useDeferUncachedCover(activeSrc: string | undefined): boolean {
  const deferred = useSyncExternalStore(
    subscribe,
    () => Boolean(deferNewImages && activeSrc && !seenCoverUrls.has(activeSrc)),
    () => false,
  );

  useEffect(() => {
    if (!deferred && activeSrc) {
      markCoverSeen(activeSrc);
    }
  }, [deferred, activeSrc]);

  return deferred;
}
