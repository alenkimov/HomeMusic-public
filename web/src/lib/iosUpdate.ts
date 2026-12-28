import { useSyncExternalStore } from 'react';

const SKIPPED_KEY = 'hm-ios-update-skipped';
const DEFAULT_IPA_PATH = '/api/ios/HomeMusic.ipa';

interface IosUpdateState {
  manualOpen: boolean;
  dismissedCode: number | null;
  skippedCode: number | null;
}

function readSkipped(): number | null {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(SKIPPED_KEY) : null;
    const n = raw ? Number(raw) : NaN;
    return Number.isInteger(n) && n > 0 ? n : null;
  } catch (err) {
    console.debug('iosUpdate skipped read failed', err);
    return null;
  }
}

let state: IosUpdateState = {
  manualOpen: false,
  dismissedCode: null,
  skippedCode: readSkipped(),
};

const listeners = new Set<() => void>();

function emit(next: IosUpdateState): void {
  state = next;
  listeners.forEach((fn) => fn());
}

/** Resolve the direct `.ipa` download URL against the configured server or current origin. */
export function resolveIosIpaUrl(downloadUrl: string | null | undefined, serverUrl?: string | null): string {
  const target = downloadUrl?.trim() || DEFAULT_IPA_PATH;
  if (/^https?:\/\//i.test(target)) return target;
  const rawBase = serverUrl?.trim() || (typeof window !== 'undefined' ? window.location.origin : '');
  if (!rawBase) return target;
  const normalizedBase = /^https?:\/\//i.test(rawBase) ? rawBase : `https://${rawBase}`;
  try {
    return new URL(target, normalizedBase).href;
  } catch {
    return target;
  }
}

export function openIosUpdate(): void {
  emit({ ...state, manualOpen: true });
}

export function closeIosUpdate(): void {
  if (!state.manualOpen) return;
  emit({ ...state, manualOpen: false });
}

export function dismissIosUpdate(versionCode: number): void {
  emit({ ...state, manualOpen: false, dismissedCode: versionCode });
}

export function skipIosUpdate(versionCode: number): void {
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(SKIPPED_KEY, String(versionCode));
    }
  } catch (err) {
    console.debug('iosUpdate skipped write failed', err);
  }
  emit({ manualOpen: false, dismissedCode: versionCode, skippedCode: versionCode });
}

export function getIosUpdateState(): IosUpdateState {
  return state;
}

export function useIosUpdateState(): IosUpdateState {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => {
        listeners.delete(cb);
      };
    },
    () => state,
    () => state,
  );
}

export function resetIosUpdateForTests(): void {
  state = {
    manualOpen: false,
    dismissedCode: null,
    skippedCode: null,
  };
}
