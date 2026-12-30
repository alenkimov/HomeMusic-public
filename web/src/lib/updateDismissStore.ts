import { useSyncExternalStore } from 'react';

export interface UpdateDismissState {
  manualOpen: boolean;
  dismissedCode: number | null;
  skippedCode: number | null;
}

export interface UpdateStore<TState extends UpdateDismissState> {
  getState: () => TState;
  useState: () => TState;
  open: () => void;
  close: () => void;
  dismiss: (versionCode: number) => void;
  skip: (versionCode: number) => void;
  patch: (updater: Partial<TState> | ((prev: TState) => TState)) => void;
  resetForTests: () => void;
}

function readSkipped(skippedKey: string): number | null {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(skippedKey) : null;
    const n = raw ? Number(raw) : NaN;
    return Number.isInteger(n) && n > 0 ? n : null;
  } catch (err) {
    console.debug(`${skippedKey} read failed`, err);
    return null;
  }
}

function writeSkipped(skippedKey: string, versionCode: number): void {
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(skippedKey, String(versionCode));
    }
  } catch (err) {
    console.debug(`${skippedKey} write failed`, err);
  }
}

/** Create a persistent update-dismiss store backed by `localStorage` and `useSyncExternalStore`. */
export function createUpdateStore<TState extends UpdateDismissState>(
  skippedKey: string,
  extendInitial: (base: UpdateDismissState) => TState,
): UpdateStore<TState> {
  let state: TState = extendInitial({
    manualOpen: false,
    dismissedCode: null,
    skippedCode: readSkipped(skippedKey),
  });
  const listeners = new Set<() => void>();

  const emit = (next: TState): void => {
    state = next;
    for (const fn of listeners) fn();
  };

  return {
    getState: () => state,
    useState: () =>
      useSyncExternalStore(
        (cb) => {
          listeners.add(cb);
          return () => {
            listeners.delete(cb);
          };
        },
        () => state,
        () => state,
      ),
    open: () => emit({ ...state, manualOpen: true }),
    close: () => {
      if (!state.manualOpen) return;
      emit({ ...state, manualOpen: false });
    },
    dismiss: (versionCode: number) => emit({ ...state, manualOpen: false, dismissedCode: versionCode }),
    skip: (versionCode: number) => {
      writeSkipped(skippedKey, versionCode);
      emit({ ...state, manualOpen: false, dismissedCode: versionCode, skippedCode: versionCode });
    },
    patch: (updater) => {
      const next = typeof updater === 'function' ? updater(state) : { ...state, ...updater };
      emit(next);
    },
    resetForTests: () => {
      state = extendInitial({
        manualOpen: false,
        dismissedCode: null,
        skippedCode: null,
      });
    },
  };
}

export function createUpdateDismissStore(skippedKey: string): UpdateStore<UpdateDismissState> {
  return createUpdateStore(skippedKey, (base) => base);
}
