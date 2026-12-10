/** Typed bridge to the native Android shell (`android/`, `ru.homemusic.app`).
 *
 * When HomeMusic runs inside the native Android WebView shell, `window.HomeMusicAndroid` provides native
 * MediaSession + ForegroundService (lockscreen cover art, squiggly seekbar, custom Like heart, AudioFocus),
 * hardware Back routing, App Links, Share Target, and 1-tap APK self-updates. Outside the native app, every
 * helper is a safe no-op.
 */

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
}

interface AndroidWindow extends Window {
  HomeMusicAndroid?: HomeMusicAndroidBridge;
  __hmNativeAction?: (action: string, arg?: string) => void;
}

let mediaHandlers: NativeMediaHandlers | null = null;
let appCallbacks: NativeAppCallbacks | null = null;
let lastPositionMs = 0;
let lastSpeed = 1;
let lastState: 'playing' | 'paused' | 'buffering' | 'stopped' = 'stopped';

export function getNativeAndroid(): HomeMusicAndroidBridge | null {
  if (typeof window === 'undefined') return null;
  return (window as AndroidWindow).HomeMusicAndroid ?? null;
}

if (typeof window !== 'undefined') {
  const top = getNativeAndroid()?.getSafeTop?.();
  if (typeof top === 'number' && top > 0) {
    document.documentElement.style.setProperty('--hm-safe-top', `${top}px`);
  }
}

export function isNativeAndroid(): boolean {
  return getNativeAndroid() !== null;
}

export function isAndroidBrowser(): boolean {
  if (typeof navigator === 'undefined' || isNativeAndroid()) return false;
  return /Android/i.test(navigator.userAgent);
}

export function setNativeMediaHandlers(handlers: NativeMediaHandlers | null) {
  mediaHandlers = handlers;
}

export function pushNativeMetadata(meta: {
  title: string;
  artist: string;
  album: string;
  coverUrl: string;
  durationMs: number;
  hasNext: boolean;
}) {
  const bridge = getNativeAndroid();
  if (!bridge) return;
  const liked = appCallbacks?.getCurrentLiked() ?? false;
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
  const bridge = getNativeAndroid();
  if (!bridge) return;
  lastState = state;
  if (typeof positionMs === 'number' && Number.isFinite(positionMs)) lastPositionMs = Math.max(0, Math.round(positionMs));
  if (typeof speed === 'number' && Number.isFinite(speed) && speed > 0) lastSpeed = speed;
  try {
    bridge.setPlaybackState(lastState, lastPositionMs, lastSpeed);
  } catch {
    /* bridge unavailable */
  }
}

export function pushNativePosition(positionMs: number, speed = 1) {
  const bridge = getNativeAndroid();
  if (!bridge) return;
  if (Number.isFinite(positionMs)) lastPositionMs = Math.max(0, Math.round(positionMs));
  if (Number.isFinite(speed) && speed > 0) lastSpeed = speed;
  if (lastState === 'stopped') return;
  try {
    bridge.setPlaybackState(lastState, lastPositionMs, lastSpeed);
  } catch {
    /* bridge unavailable */
  }
}

export function pushNativeLiked(liked: boolean) {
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
  if (typeof window === 'undefined') return;
  const top = getNativeAndroid()?.getSafeTop?.();
  if (typeof top === 'number' && top > 0) {
    document.documentElement.style.setProperty('--hm-safe-top', `${top}px`);
  }
  const win = window as AndroidWindow;
  win.__hmNativeAction = (action: string, arg?: string) => {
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
      case 'toggleLike':
        appCallbacks?.onToggleLike();
        break;
      case 'back': {
        const handled = appCallbacks?.onBack() ?? false;
        if (!handled) getNativeAndroid()?.minimize();
        break;
      }
      case 'openRoute':
        if (arg) appCallbacks?.onOpenRoute(arg);
        break;
    }
  };
}
