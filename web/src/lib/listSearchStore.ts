import { useCallback, useSyncExternalStore } from 'react';
import { currentApiAccount } from '../api/http';

const STORAGE_PREFIX = 'hm-list-search:';

const storeByAccount = new Map<string, Map<string, string>>();
const listeners = new Set<() => void>();

function accountKey(): string {
  return String(currentApiAccount() ?? 'anon');
}

function loadAccountMap(acc: string): Map<string, string> {
  let map = storeByAccount.get(acc);
  if (map) return map;
  map = new Map<string, string>();
  try {
    const raw = sessionStorage.getItem(STORAGE_PREFIX + acc);
    if (raw) {
      const parsed = JSON.parse(raw) as Record<string, unknown>;
      if (parsed && typeof parsed === 'object') {
        for (const [key, value] of Object.entries(parsed)) {
          if (typeof value === 'string' && value.trim()) map.set(key, value);
        }
      }
    }
  } catch {
    /* storage optional */
  }
  storeByAccount.set(acc, map);
  return map;
}

function persistAccountMap(acc: string, map: Map<string, string>) {
  try {
    if (!map.size) {
      sessionStorage.removeItem(STORAGE_PREFIX + acc);
      return;
    }
    const obj: Record<string, string> = {};
    for (const [k, v] of map) obj[k] = v;
    sessionStorage.setItem(STORAGE_PREFIX + acc, JSON.stringify(obj));
  } catch {
    /* storage optional */
  }
}

function emit() {
  for (const fn of listeners) fn();
}

export function getSavedListSearch(listKey: string): string {
  return loadAccountMap(accountKey()).get(listKey) ?? '';
}

export function setSavedListSearch(listKey: string, query: string) {
  const acc = accountKey();
  const map = loadAccountMap(acc);
  const prev = map.get(listKey) ?? '';
  if (query.trim()) {
    if (prev === query) return;
    map.set(listKey, query);
  } else {
    if (!map.has(listKey)) return;
    map.delete(listKey);
  }
  persistAccountMap(acc, map);
  emit();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Persistent per-tab search query (survives leaving and returning to the screen within the session). */
export function useSavedListSearch(listKey: string): [string, (next: string) => void] {
  const q = useSyncExternalStore(
    subscribe,
    () => getSavedListSearch(listKey),
    () => '',
  );
  const setQ = useCallback(
    (next: string) => {
      setSavedListSearch(listKey, next);
    },
    [listKey],
  );
  return [q, setQ];
}
