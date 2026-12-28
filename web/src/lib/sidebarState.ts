import { useSyncExternalStore } from 'react';

const STORAGE_KEY = 'hm-sidebar-collapsed';
const AUTO_COLLAPSE_WIDTH = 880;

function readManualPref(): boolean | null {
  try {
    if (typeof localStorage === 'undefined') return null;
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw === '1') return true;
    if (raw === '0') return false;
    return null;
  } catch {
    return null;
  }
}

function computeCollapsed(): boolean {
  const manual = readManualPref();
  if (manual !== null) return manual;
  if (typeof window === 'undefined') return false;
  return window.innerWidth < AUTO_COLLAPSE_WIDTH;
}

function syncDom(next: boolean): void {
  if (typeof document === 'undefined') return;
  document.documentElement.dataset.sidebarCollapsed = next ? '1' : '0';
}

let collapsed = computeCollapsed();
syncDom(collapsed);

const listeners = new Set<() => void>();

function emit(next: boolean): void {
  syncDom(next);
  if (next === collapsed) return;
  collapsed = next;
  for (const fn of listeners) fn();
}

if (typeof window !== 'undefined') {
  window.addEventListener('resize', () => {
    emit(computeCollapsed());
  });
}

export function getSidebarCollapsed(): boolean {
  return collapsed;
}

export function setSidebarCollapsed(next: boolean): void {
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(STORAGE_KEY, next ? '1' : '0');
    }
  } catch (err) {
    console.debug('sidebarState storage write skipped', err);
  }
  emit(next);
}

export function toggleSidebarCollapsed(): void {
  setSidebarCollapsed(!collapsed);
}

export function useSidebarCollapsed(): boolean {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => {
        listeners.delete(cb);
      };
    },
    () => collapsed,
    () => false,
  );
}

export function resetSidebarStateForTests(): void {
  emit(computeCollapsed());
}
