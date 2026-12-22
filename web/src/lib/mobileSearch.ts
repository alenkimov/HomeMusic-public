import { useEffect, useSyncExternalStore } from 'react';

let count = 0;
const listeners = new Set<() => void>();

function notify() {
  if (typeof document !== 'undefined') {
    if (count > 0) document.documentElement.dataset.mobileSearch = '1';
    else delete document.documentElement.dataset.mobileSearch;
  }
  for (const fn of listeners) fn();
}

function subscribe(fn: () => void) {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

/** True while a phone list search dock is open (hides TabBar/MiniPlayer and disables pull-to-refresh). */
export function useMobileSearchActive(): boolean {
  return useSyncExternalStore(subscribe, () => count > 0, () => false);
}

/** Claim mobile search mode for as long as `active` is true. */
export function useClaimMobileSearch(active: boolean): void {
  useEffect(() => {
    if (!active) return;
    count += 1;
    notify();
    return () => {
      count = Math.max(0, count - 1);
      notify();
    };
  }, [active]);
}

const TEXT_INPUT_TYPES = new Set(['', 'text', 'search', 'url', 'email', 'tel', 'password', 'number']);

export function isTextEntryElement(el: EventTarget | null): boolean {
  if (!(el instanceof Element)) return false;
  if (el instanceof HTMLTextAreaElement) return !el.readOnly && !el.disabled;
  if (el instanceof HTMLInputElement) {
    return !el.readOnly && !el.disabled && TEXT_INPUT_TYPES.has((el.type || '').toLowerCase());
  }
  return el instanceof HTMLElement && el.isContentEditable;
}

let kbOpen = false;
let kbBlurTimer: number | undefined;
let kbBound = false;
const kbListeners = new Set<() => void>();

function setKbOpen(next: boolean) {
  if (kbOpen === next) return;
  kbOpen = next;
  for (const fn of kbListeners) fn();
}

function updateKeyboard() {
  const focused = isTextEntryElement(typeof document !== 'undefined' ? document.activeElement : null);
  const vv = typeof window !== 'undefined' ? window.visualViewport : null;
  const shrunk = vv ? vv.height < window.innerHeight * 0.85 : false;
  // On iOS Safari `position: fixed; bottom: 0` floats over scrolled results whenever a text input holds focus.
  setKbOpen(focused || (shrunk && isTextEntryElement(document.activeElement)));
}

function bindKeyboard() {
  if (kbBound || typeof window === 'undefined' || typeof document === 'undefined') return;
  kbBound = true;
  document.addEventListener('focusin', (e) => {
    if (kbBlurTimer !== undefined) {
      window.clearTimeout(kbBlurTimer);
      kbBlurTimer = undefined;
    }
    if (isTextEntryElement(e.target)) setKbOpen(true);
  }, true);
  document.addEventListener('focusout', () => {
    if (kbBlurTimer !== undefined) window.clearTimeout(kbBlurTimer);
    kbBlurTimer = window.setTimeout(() => {
      kbBlurTimer = undefined;
      updateKeyboard();
    }, 100);
  }, true);
  window.visualViewport?.addEventListener('resize', updateKeyboard);
}

/** True while a text input is focused on mobile (prevents iOS Safari fixed bottom dock from floating mid-screen). */
export function useMobileKeyboardOpen(): boolean {
  useEffect(() => {
    bindKeyboard();
    updateKeyboard();
  }, []);
  return useSyncExternalStore(
    (fn) => {
      kbListeners.add(fn);
      return () => { kbListeners.delete(fn); };
    },
    () => kbOpen,
    () => false,
  );
}
