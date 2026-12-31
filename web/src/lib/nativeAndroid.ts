/** Typed bridge to the native Android shell (`android/`, `ru.homemusic.app`).
 *
 * When HomeMusic runs inside the native Android WebView shell, `window.HomeMusicAndroid` provides native
 * MediaSession + ForegroundService (lockscreen cover art, squiggly seekbar, custom Like heart, AudioFocus),
 * hardware Back routing, App Links, Share Target, and 1-tap APK self-updates. Outside the native app, every
 * helper is a safe no-op.
 */

import { putAppearance } from './appearance';
import { isNativeIos, postIosCommand } from './nativeIos';
import { isNativeWindows, postWindowsCommand } from './nativeWindows';

export interface HomeMusicAndroidBridge {
  getVersionCode(): number;
  getVersionName(): string;
  getSafeTop?: () => number;
  setMetadata(
    title: string,
    artist: string,
    album: string,
    coverUrl: string,
    durationMs: number,
    liked: boolean,
    hasNext: boolean,
  ): void;
  setPlaybackState(state: 'playing' | 'paused' | 'buffering' | 'stopped', positionMs: number, speed: number): void;
  setLiked(liked: boolean): void;
  clearSession(): void;
  openBatterySettings(): void;
  installUpdate(downloadUrl: string): void;
  minimize(): void;
}

export interface NativeMediaHandlers {
  resume: () => void;
  pause: () => void;
  seek: (seconds: number) => void;
  next: (() => void) | null;
  prev: () => void;
}

interface NativeAppCallbacks {
  getCurrentLiked: () => boolean;
  onToggleLike: () => void;
  onBack: () => boolean;
  onOpenRoute: (route: string) => void;
  onCheckUpdate?: () => void;
}

interface AndroidWindow extends Window {
  HomeMusicAndroid?: HomeMusicAndroidBridge;
  __hmNativeAction?: (action: string, arg?: string) => void;
}

const MAX_PENDING_APP_ACTIONS = 16;
const MAX_PENDING_MEDIA_ACTIONS = 8;
const pendingAppActions: Array<[string, string | undefined]> = [];
const pendingMediaActions: Array<[string, string | undefined]> = [];
let pendingOpenRoute: string | null = null;

let mediaHandlers: NativeMediaHandlers | null = null;
let appCallbacks: NativeAppCallbacks | null = null;
let lastPositionMs = 0;
let lastSpeed = 1;
let lastState: 'playing' | 'paused' | 'buffering' | 'stopped' = 'stopped';

export function getNativeAndroid(): HomeMusicAndroidBridge | null {
  if (typeof window === 'undefined') return null;
  return (window as AndroidWindow).HomeMusicAndroid ?? null;
}

function isMediaAction(action: string): boolean {
  return action === 'play' || action === 'pause' || action === 'next' || action === 'prev' || action === 'seekto';
}

function executeMediaAction(action: string, arg?: string) {
  switch (action) {
    case 'play':
      mediaHandlers?.resume();
      break;
    case 'pause':
      mediaHandlers?.pause();
      break;
    case 'next':
      mediaHandlers?.next?.();
      break;
    case 'prev':
      mediaHandlers?.prev();
      break;
    case 'seekto': {
      const ms = Number(arg);
      if (Number.isFinite(ms) && ms >= 0) mediaHandlers?.seek(ms / 1000);
      break;
    }
  }
}

function executeAppAction(action: string, arg?: string) {
  switch (action) {
    case 'toggleLike':
      appCallbacks?.onToggleLike();
      break;
    case 'back': {
      const handled = appCallbacks?.onBack() ?? false;
      if (!handled) getNativeAndroid()?.minimize();
      break;
    }
    case 'checkUpdate':
      appCallbacks?.onCheckUpdate?.();
      break;
    case 'setIcon':
      if (arg) void putAppearance({ icon: arg }).catch((err: unknown) => console.debug('tray setIcon failed', err));
      break;
    case 'setAccent':
      if (arg) void putAppearance({ accent: arg }).catch((err: unknown) => console.debug('tray setAccent failed', err));
      break;
    case 'openCustomIconDialog': {
      const notPrevented = window.dispatchEvent(new CustomEvent('hm:open-custom-icon', { cancelable: true }));
      if (notPrevented) appCallbacks?.onOpenRoute('/settings?tab=appearance');
      break;
    }
    case 'openCustomAccentDialog': {
      const notPrevented = window.dispatchEvent(new CustomEvent('hm:open-custom-accent', { cancelable: true }));
      if (notPrevented) appCallbacks?.onOpenRoute('/settings?tab=appearance');
      break;
    }
  }
}

function dispatchNativeAction(action: string, arg?: string) {
  if (isMediaAction(action)) {
    if (mediaHandlers === null) {
      if (pendingMediaActions.length < MAX_PENDING_MEDIA_ACTIONS) {
        pendingMediaActions.push([action, arg]);
      }
      return;
    }
    executeMediaAction(action, arg);
    return;
  }

  if (action === 'openRoute') {
    if (appCallbacks === null) {
      if (arg) pendingOpenRoute = arg;
      return;
    }
    if (arg) appCallbacks.onOpenRoute(arg);
    return;
  }

  if (appCallbacks === null) {
    if (pendingAppActions.length < MAX_PENDING_APP_ACTIONS) {
      pendingAppActions.push([action, arg]);
    }
    return;
  }
  executeAppAction(action, arg);
}

if (typeof window !== 'undefined') {
  const win = window as AndroidWindow;
  const top = getNativeAndroid()?.getSafeTop?.();
  if (typeof top === 'number' && top > 0) {
    document.documentElement.style.setProperty('--hm-safe-top', `${top}px`);
  }
  if (!win.__hmNativeAction) {
    win.__hmNativeAction = dispatchNativeAction;
  }
}

export function isNativeAndroid(): boolean {
  return getNativeAndroid() !== null;
}

export function isNativeMobile(): boolean {
  return isNativeAndroid() || isNativeIos();
}

export function isNativeApp(): boolean {
  return isNativeAndroid() || isNativeIos() || isNativeWindows();
}

export function isAndroidBrowser(): boolean {
  if (typeof navigator === 'undefined' || isNativeAndroid()) return false;
  return /Android/i.test(navigator.userAgent);
}

export function setNativeMediaHandlers(handlers: NativeMediaHandlers | null) {
  mediaHandlers = handlers;
  if (handlers !== null) {
    for (const [action, arg] of pendingMediaActions.splice(0)) {
      executeMediaAction(action, arg);
    }
  }
}

export function pushNativeMetadata(meta: {
  title: string;
  artist: string;
  album: string;
  coverUrl: string;
  durationMs: number;
  hasNext: boolean;
}) {
  const liked = appCallbacks?.getCurrentLiked() ?? false;
  if (isNativeIos()) {
    postIosCommand('setMetadata', {
      title: meta.title,
      artist: meta.artist,
      album: meta.album,
      coverUrl: meta.coverUrl,
      durationMs: Math.max(0, Math.round(meta.durationMs)),
      liked,
      hasNext: meta.hasNext,
    });
    return;
  }
  if (isNativeWindows()) {
    postWindowsCommand('setMetadata', {
      title: meta.title,
      artist: meta.artist,
      album: meta.album,
      duration_ms: Math.max(0, Math.round(meta.durationMs)),
      liked,
    });
    return;
  }
  const bridge = getNativeAndroid();
  if (!bridge) return;
  try {
    bridge.setMetadata(
      meta.title,
      meta.artist,
      meta.album,
      meta.coverUrl,
      Math.max(0, Math.round(meta.durationMs)),
      liked,
      meta.hasNext,
    );
  } catch {
    /* bridge unavailable */
  }
}

export function pushNativePlaybackState(
  state: 'playing' | 'paused' | 'buffering' | 'stopped',
  positionMs?: number,
  speed?: number,
) {
  lastState = state;
  if (typeof positionMs === 'number' && Number.isFinite(positionMs)) lastPositionMs = Math.max(0, Math.round(positionMs));
  if (typeof speed === 'number' && Number.isFinite(speed) && speed > 0) lastSpeed = speed;
  if (isNativeIos()) {
    postIosCommand('setPlaybackState', { state: lastState, positionMs: lastPositionMs, speed: lastSpeed });
    return;
  }
  if (isNativeWindows()) {
    postWindowsCommand('setPlaybackState', {
      playing: lastState === 'playing' || lastState === 'buffering',
      position_ms: lastPositionMs,
    });
    return;
  }
  const bridge = getNativeAndroid();
  if (!bridge) return;
  try {
    bridge.setPlaybackState(lastState, lastPositionMs, lastSpeed);
  } catch {
    /* bridge unavailable */
  }
}

export function pushNativePosition(positionMs: number, speed = 1) {
  if (Number.isFinite(positionMs)) lastPositionMs = Math.max(0, Math.round(positionMs));
  if (Number.isFinite(speed) && Number.isFinite(speed) && speed > 0) lastSpeed = speed;
  if (lastState === 'stopped') return;
  if (isNativeIos()) {
    postIosCommand('setPlaybackState', { state: lastState, positionMs: lastPositionMs, speed: lastSpeed });
    return;
  }
  if (isNativeWindows()) {
    postWindowsCommand('setPlaybackState', {
      playing: lastState === 'playing' || lastState === 'buffering',
      position_ms: lastPositionMs,
    });
    return;
  }
  const bridge = getNativeAndroid();
  if (!bridge) return;
  try {
    bridge.setPlaybackState(lastState, lastPositionMs, lastSpeed);
  } catch {
    /* bridge unavailable */
  }
}

export function pushNativeLiked(liked: boolean) {
  if (isNativeIos()) {
    postIosCommand('setLiked', { liked });
    return;
  }
  if (isNativeWindows()) {
    postWindowsCommand('setLiked', { liked });
    return;
  }
  const bridge = getNativeAndroid();
  if (!bridge) return;
  try {
    bridge.setLiked(liked);
  } catch {
    /* bridge unavailable */
  }
}

export function clearNativeSession() {
  lastState = 'stopped';
  lastPositionMs = 0;
  mediaHandlers = null;
  if (isNativeIos()) {
    postIosCommand('clearSession');
    return;
  }
  if (isNativeWindows()) {
    postWindowsCommand('clearSession');
    return;
  }
  const bridge = getNativeAndroid();
  if (!bridge) return;
  try {
    bridge.clearSession();
  } catch {
    /* bridge unavailable */
  }
}

export function initNativeAndroidBridge(callbacks: NativeAppCallbacks) {
  appCallbacks = callbacks;
  if (typeof window !== 'undefined') {
    const top = getNativeAndroid()?.getSafeTop?.();
    if (typeof top === 'number' && top > 0) {
      document.documentElement.style.setProperty('--hm-safe-top', `${top}px`);
    }
    (window as AndroidWindow).__hmNativeAction = dispatchNativeAction;
  }
  const route = pendingOpenRoute;
  pendingOpenRoute = null;
  if (route) {
    appCallbacks.onOpenRoute(route);
  }
  for (const [action, arg] of pendingAppActions.splice(0)) {
    executeAppAction(action, arg);
  }
}
