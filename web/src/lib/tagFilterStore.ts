import { useCallback, useSyncExternalStore } from 'react';
import { currentApiAccount } from '../api/http';
import { filterActive, type TagFilter } from './tags';

const STORAGE_PREFIX = 'hm-tag-filters:';
const EMPTY: TagFilter = Object.freeze({});

const storeByAccount = new Map<string, Map<string, TagFilter>>();
const listeners = new Set<() => void>();

function accountKey(): string {
  return String(currentApiAccount() ?? 'anon');
}

function loadAccountMap(acc: string): Map<string, TagFilter> {
  let map = storeByAccount.get(acc);
  if (map) return map;
  map = new Map<string, TagFilter>();
  try {
    const raw = localStorage.getItem(STORAGE_PREFIX + acc);
    if (raw) {
      const parsed = JSON.parse(raw) as Record<string, Record<string, unknown>>;
      if (parsed && typeof parsed === 'object') {
        for (const [listKey, value] of Object.entries(parsed)) {
          if (!value || typeof value !== 'object') continue;
          const clean: TagFilter = {};
          for (const [k, v] of Object.entries(value)) {
            if (v === 'yes' || v === 'no') clean[k] = v;
          }
          if (filterActive(clean)) map.set(listKey, clean);
        }
      }
    }
  } catch {
    /* storage optional */
  }
  storeByAccount.set(acc, map);
  return map;
}

function persistAccountMap(acc: string, map: Map<string, TagFilter>) {
  try {
    if (!map.size) {
      localStorage.removeItem(STORAGE_PREFIX + acc);
      return;
    }
    const obj: Record<string, TagFilter> = {};
    for (const [k, v] of map) obj[k] = v;
    localStorage.setItem(STORAGE_PREFIX + acc, JSON.stringify(obj));
  } catch {
    /* storage optional */
  }
}

function emit() {
  for (const fn of listeners) fn();
}

export function getSavedTagFilter(listKey: string): TagFilter {
  const map = loadAccountMap(accountKey());
  return map.get(listKey) ?? EMPTY;
}

export function setSavedTagFilter(listKey: string, next: TagFilter) {
  const acc = accountKey();
  const map = loadAccountMap(acc);
  const clean: TagFilter = {};
  for (const [k, v] of Object.entries(next)) {
    if (v === 'yes' || v === 'no') clean[k] = v;
  }
  if (filterActive(clean)) map.set(listKey, clean);
  else map.delete(listKey);
  persistAccountMap(acc, map);
  emit();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Persistent per-list tag filter (included/excluded tags survive leaving and returning to the screen). */
export function useSavedTagFilter(listKey: string): [TagFilter, (next: TagFilter) => void] {
  const filter = useSyncExternalStore(
    subscribe,
    () => getSavedTagFilter(listKey),
    () => EMPTY,
  );
  const setFilter = useCallback(
    (next: TagFilter) => {
      setSavedTagFilter(listKey, next);
    },
    [listKey],
  );
  return [filter, setFilter];
}
