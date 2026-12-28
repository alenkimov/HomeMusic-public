import { useSyncExternalStore } from 'react';

export type GlobalSearchTab = 'catalog' | 'files' | 'reuploads';

export interface GlobalSearchState {
  query: string;
  immediateSeq: number;
  tab: GlobalSearchTab;
  lastTypedAt: number;
}

const TYPING_GUARD_MS = 450;

let state: GlobalSearchState = {
  query: '',
  immediateSeq: 0,
  tab: 'catalog',
  lastTypedAt: 0,
};

const listeners = new Set<() => void>();

function emit(next: GlobalSearchState): void {
  state = next;
  for (const fn of listeners) fn();
}

export function getGlobalSearchState(): GlobalSearchState {
  return state;
}

export function useGlobalSearch(): GlobalSearchState {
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

export function setGlobalSearchQuery(
  query: string,
  opts?: { immediate?: boolean; fromInput?: boolean },
): void {
  const immediate = Boolean(opts?.immediate) || query === '';
  const lastTypedAt = opts?.fromInput ? Date.now() : state.lastTypedAt;
  const immediateSeq = immediate ? state.immediateSeq + 1 : state.immediateSeq;
  if (query === state.query && immediateSeq === state.immediateSeq && lastTypedAt === state.lastTypedAt) {
    return;
  }
  emit({ ...state, query, immediateSeq, lastTypedAt });
}

export function commitGlobalSearch(): void {
  emit({ ...state, immediateSeq: state.immediateSeq + 1 });
}

export function setGlobalSearchTab(tab: GlobalSearchTab): void {
  if (state.tab === tab) return;
  emit({ ...state, tab });
}

export function syncGlobalSearchFromRoute(
  initialQuery: string,
  initialTab: GlobalSearchTab,
): void {
  if (Date.now() - state.lastTypedAt < TYPING_GUARD_MS) return;
  const queryChanged = state.query.trim() !== initialQuery;
  const tabChanged = state.tab !== initialTab;
  if (!queryChanged && !tabChanged) return;
  emit({
    ...state,
    query: queryChanged ? initialQuery : state.query,
    immediateSeq: queryChanged ? state.immediateSeq + 1 : state.immediateSeq,
    tab: initialTab,
  });
}

export function resetGlobalSearchForTests(): void {
  emit({
    query: '',
    immediateSeq: 0,
    tab: 'catalog',
    lastTypedAt: 0,
  });
}
