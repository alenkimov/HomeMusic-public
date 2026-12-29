import { useSyncExternalStore } from 'react';
import { isNativeApp } from './nativeAndroid';

export type HandoffPlatform = 'ios' | 'android';

export interface HandoffEnv {
  ua?: string;
  maxTouchPoints?: number;
  standalone?: boolean;
  isNativeApp?: boolean;
}

export interface BootLocation {
  pathname: string;
  search: string;
  hash: string;
  origin: string;
}

export interface AppHandoff {
  platform: HandoffPlatform;
  appUrl: string;
  cleanQuery: string;
}

const PREFER_WEB_SESSION_KEY = 'hm.preferWebSession';
const PREFER_WEB_KEY = 'hm.preferWebOpen';
const HANDOFF_FIRED_KEY = 'hm.handoffFired';
const ANDROID_PACKAGE = 'ru.homemusic.app';
const RECOGNIZED_OPEN_PARAMS = ['dz', 'isrc', 'sp', 'a', 't', 'url', 'pl', 'album', 'nd_album'] as const;

let activeHandoff: AppHandoff | null = null;
let resolvedTargetRoute: string | null = null;
let routeWatcherCleanup: (() => void) | null = null;
const listeners = new Set<() => void>();

function notifyListeners() {
  for (const listener of listeners) listener();
}

function normalizeRoutePath(rawPath: string): string {
  if (rawPath.length > 1 && rawPath.endsWith('/')) {
    return rawPath.slice(0, -1);
  }
  return rawPath || '/';
}

function readCurrentRoutePath(): string {
  if (typeof window === 'undefined') return '/';
  const hash = window.location.hash ?? '';
  if (hash) {
    const raw = hash.replace(/^#/, '') || '/';
    const qi = raw.indexOf('?');
    return normalizeRoutePath(qi >= 0 ? raw.slice(0, qi) : raw);
  }
  return normalizeRoutePath(window.location.pathname || '/');
}

function stopRouteWatcher() {
  if (routeWatcherCleanup) {
    routeWatcherCleanup();
    routeWatcherCleanup = null;
  }
  resolvedTargetRoute = null;
}

function startRouteWatcher() {
  if (routeWatcherCleanup || typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
  const onRouteChange = () => {
    if (!activeHandoff) {
      stopRouteWatcher();
      return;
    }
    const currentPath = readCurrentRoutePath();
    if (currentPath === '/open') return;
    if (resolvedTargetRoute === null) {
      resolvedTargetRoute = currentPath;
      return;
    }
    if (currentPath !== resolvedTargetRoute) {
      setActiveHandoff(null);
    }
  };
  window.addEventListener('hashchange', onRouteChange);
  window.addEventListener('popstate', onRouteChange);
  window.addEventListener('hm:route', onRouteChange);
  routeWatcherCleanup = () => {
    window.removeEventListener('hashchange', onRouteChange);
    window.removeEventListener('popstate', onRouteChange);
    window.removeEventListener('hm:route', onRouteChange);
  };
}

function setActiveHandoff(next: AppHandoff | null) {
  activeHandoff = next;
  if (next) {
    resolvedTargetRoute = null;
    startRouteWatcher();
  } else {
    stopRouteWatcher();
  }
  notifyListeners();
}

function isStandalonePwa(): boolean {
  if (typeof window === 'undefined') return false;
  const nav = typeof navigator !== 'undefined' ? (navigator as Navigator & { standalone?: boolean }) : undefined;
  if (nav?.standalone === true) return true;
  return Boolean(window.matchMedia?.('(display-mode: standalone)').matches);
}

function isStorageBlockedError(err: unknown): boolean {
  return (
    (typeof DOMException !== 'undefined' &&
      err instanceof DOMException &&
      (err.name === 'SecurityError' || err.name === 'QuotaExceededError')) ||
    (err instanceof Error && (err.name === 'SecurityError' || err.name === 'QuotaExceededError'))
  );
}

function readStorage(kind: 'local' | 'session', key: string): string | null {
  if (typeof window === 'undefined') return null;
  try {
    const store = kind === 'local' ? window.localStorage : window.sessionStorage;
    return store.getItem(key);
  } catch (err) {
    if (isStorageBlockedError(err)) return null;
    throw err;
  }
}

function writeStorage(kind: 'local' | 'session', key: string, value: string): void {
  if (typeof window === 'undefined') return;
  try {
    const store = kind === 'local' ? window.localStorage : window.sessionStorage;
    store.setItem(key, value);
  } catch (err) {
    if (isStorageBlockedError(err)) return;
    throw err;
  }
}

function removeStorage(kind: 'local' | 'session', key: string): void {
  if (typeof window === 'undefined') return;
  try {
    const store = kind === 'local' ? window.localStorage : window.sessionStorage;
    store.removeItem(key);
  } catch (err) {
    if (isStorageBlockedError(err)) return;
    throw err;
  }
}

/** Detect an external mobile browser eligible for native app handoff (`null` inside native shells, PWAs, or desktop). */
export function detectHandoffPlatform(env?: HandoffEnv): HandoffPlatform | null {
  if (env?.isNativeApp ?? isNativeApp()) return null;
  if (env?.standalone ?? isStandalonePwa()) return null;
  const ua = env?.ua ?? (typeof navigator !== 'undefined' ? navigator.userAgent : '');
  const maxTouchPoints = env?.maxTouchPoints ?? (typeof navigator !== 'undefined' ? navigator.maxTouchPoints : 0);
  if (/iPhone|iPad|iPod/i.test(ua) || (/Macintosh/i.test(ua) && maxTouchPoints > 1)) return 'ios';
  if (/Android/i.test(ua)) return 'android';
  return null;
}

function extractOpenParams(loc: Pick<BootLocation, 'pathname' | 'search' | 'hash'>): URLSearchParams | null {
  if (loc.hash) {
    const match = loc.hash.match(/^#\/open\/?(?:\?(.*))?$/);
    if (!match) return null;
    return new URLSearchParams(match[1] ?? '');
  }
  if (loc.pathname === '/open' || loc.pathname === '/open/') {
    return new URLSearchParams(loc.search);
  }
  return null;
}

/** Build native iOS custom-scheme or Android Intent handoff descriptor from a `/open?...` landing URL. */
export function resolveAppHandoff(loc: BootLocation, env?: HandoffEnv): AppHandoff | null {
  const platform = detectHandoffPlatform(env);
  if (!platform) return null;
  const params = extractOpenParams(loc);
  if (!params) return null;
  if (params.get('web') === '1') return null;
  const cleanParams = new URLSearchParams(params);
  cleanParams.delete('web');
  const hasTarget = RECOGNIZED_OPEN_PARAMS.some((key) => {
    const val = cleanParams.get(key);
    return val !== null && val.trim().length > 0;
  });
  if (!hasTarget) return null;
  const cleanQuery = cleanParams.toString();
  if (!cleanQuery) return null;

  if (platform === 'ios') {
    return {
      platform,
      cleanQuery,
      appUrl: `homemusic://open?${cleanQuery}`,
    };
  }

  const fallbackPart = /^https?:\/\//i.test(loc.origin)
    ? `S.browser_fallback_url=${encodeURIComponent(`${loc.origin}/open?${cleanQuery}&web=1`)};`
    : '';
  const appUrl = `intent://open?${cleanQuery}#Intent;scheme=homemusic;package=${ANDROID_PACKAGE};${fallbackPart}end`;
  return { platform, cleanQuery, appUrl };
}

function defaultLaunch(url: string): void {
  if (typeof window !== 'undefined') window.location.assign(url);
}

/** Evaluate initial `/open` deep-link on boot, render the handoff banner, and fire one automatic native launch. */
export function initBootAppHandoff(
  loc: BootLocation,
  opts?: { env?: HandoffEnv; launch?: (url: string) => void },
): AppHandoff | null {
  const handoff = resolveAppHandoff(loc, opts?.env);
  setActiveHandoff(handoff);
  if (!handoff) return null;

  const preferWeb =
    readStorage('session', PREFER_WEB_SESSION_KEY) === '1' ||
    readStorage('local', PREFER_WEB_KEY) === '1';
  const alreadyFired = readStorage('session', HANDOFF_FIRED_KEY) === handoff.cleanQuery;
  if (!preferWeb && !alreadyFired) {
    writeStorage('session', HANDOFF_FIRED_KEY, handoff.cleanQuery);
    const launch = opts?.launch ?? defaultLaunch;
    launch(handoff.appUrl);
  }
  return handoff;
}

export function getAppHandoffSnapshot(): AppHandoff | null {
  return activeHandoff;
}

export function useAppHandoff(): AppHandoff | null {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => {
        listeners.delete(cb);
      };
    },
    () => activeHandoff,
    () => null,
  );
}

export function confirmAppHandoff(): void {
  removeStorage('session', PREFER_WEB_SESSION_KEY);
  removeStorage('local', PREFER_WEB_KEY);
}

export function dismissAppHandoff(rememberWeb = false): void {
  if (rememberWeb) {
    writeStorage('session', PREFER_WEB_SESSION_KEY, '1');
  }
  setActiveHandoff(null);
}

export function resetAppHandoff(): void {
  setActiveHandoff(null);
}
