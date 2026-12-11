import { useSyncExternalStore } from 'react';

const SKIPPED_KEY = 'hm-android-update-skipped';

interface AndroidUpdateState {
  manualOpen: boolean;
  dismissedCode: number | null;
  skippedCode: number | null;
}

function readSkipped(): number | null {
  try {
    const raw = localStorage.getItem(SKIPPED_KEY);
    const n = raw ? Number(raw) : NaN;
    return Number.isInteger(n) && n > 0 ? n : null;
  } catch {
    return null;
  }
}

let state: AndroidUpdateState = {
  manualOpen: false,
  dismissedCode: null,
  skippedCode: readSkipped(),
};

const listeners = new Set<() => void>();

function emit(next: AndroidUpdateState) {
  state = next;
  listeners.forEach((fn) => fn());
}

export function openAndroidUpdate() {
  emit({ ...state, manualOpen: true });
}

export function closeAndroidUpdate() {
  if (!state.manualOpen) return;
  emit({ ...state, manualOpen: false });
}

export function dismissAndroidUpdate(versionCode: number) {
  emit({ ...state, manualOpen: false, dismissedCode: versionCode });
}

export function skipAndroidUpdate(versionCode: number) {
  try {
    localStorage.setItem(SKIPPED_KEY, String(versionCode));
  } catch {
    /* storage unavailable: fall back to session skip */
  }
  emit({ manualOpen: false, dismissedCode: versionCode, skippedCode: versionCode });
}

export function useAndroidUpdateState(): AndroidUpdateState {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => void listeners.delete(cb);
    },
    () => state,
    () => state,
  );
}
