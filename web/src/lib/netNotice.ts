import { useSyncExternalStore } from 'react';
import { hubReachable, onHubReach } from './reach';

/** Calm connectivity status with 3-second debounce hysteresis (`DS-21 / NT-07`):
 * - Short network handovers (< 3 s, Wi-Fi <-> LTE or wake-from-sleep) stay completely silent (zero reconnect spam).
 * - Sustained offline (>= 3 s) surfaces a compact top status chip (`'offline'`).
 * - Reconnection flashes `'reconnected'` for 1.4 s ONLY if `'offline'` was actually shown to the listener. */

export type NetBannerState = 'online' | 'offline' | 'reconnected';

export const OFFLINE_DEBOUNCE_MS = 3000;
export const RECONNECTED_SHOW_MS = 1400;

let state: NetBannerState = 'online';
let offlineTimer: ReturnType<typeof setTimeout> | undefined;
let backTimer: ReturnType<typeof setTimeout> | undefined;
const listeners = new Set<() => void>();

function setState(next: NetBannerState) {
  if (state === next) return;
  state = next;
  listeners.forEach((fn) => fn());
}

function clearTimers() {
  if (offlineTimer !== undefined) {
    clearTimeout(offlineTimer);
    offlineTimer = undefined;
  }
  if (backTimer !== undefined) {
    clearTimeout(backTimer);
    backTimer = undefined;
  }
}

export function handleReachChange(reachable: boolean) {
  if (!reachable) {
    if (backTimer !== undefined) {
      clearTimeout(backTimer);
      backTimer = undefined;
    }
    if (state === 'offline' || offlineTimer !== undefined) return;
    offlineTimer = setTimeout(() => {
      offlineTimer = undefined;
      if (!hubReachable()) setState('offline');
    }, OFFLINE_DEBOUNCE_MS);
    return;
  }

  if (offlineTimer !== undefined) {
    clearTimeout(offlineTimer);
    offlineTimer = undefined;
  }
  if (state === 'offline') {
    setState('reconnected');
    backTimer = setTimeout(() => {
      backTimer = undefined;
      setState('online');
    }, RECONNECTED_SHOW_MS);
  }
}

export function getNetBannerState(): NetBannerState {
  return state;
}

export function getOfflineBannerState(): { showOffline: boolean; showBackOnline: boolean } {
  return {
    showOffline: state === 'offline',
    showBackOnline: state === 'reconnected',
  };
}

export function resetNetBannerForTests() {
  clearTimers();
  state = 'online';
}

export function useNetBannerState(): NetBannerState {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => {
        listeners.delete(cb);
      };
    },
    () => state,
    () => 'online',
  );
}

export function useOfflineBannerState(): { showOffline: boolean; showBackOnline: boolean } {
  const net = useNetBannerState();
  return {
    showOffline: net === 'offline',
    showBackOnline: net === 'reconnected',
  };
}

onHubReach(handleReachChange);
if (!hubReachable()) handleReachChange(false);
