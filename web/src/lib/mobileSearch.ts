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
