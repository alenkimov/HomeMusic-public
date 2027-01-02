import { compareVersionTuples, parseVersionTuple, type VersionTuple } from './versionTuple';

/** Typed bridge to the native Swift iOS shell (`ios/`, `ru.homemusic.app`).
 *
 * Inside the native iOS app, audio decks delegate to Swift's dual-deck `AVPlayer` engine (`NativeAudioEngine.swift`)
 * with `AVAudioSession(.playback)` + `UIBackgroundModes: [audio]`. This unlocks real per-deck `0..1` volume ramps
 * (Crossfade, Playlist «Микс» BPM + Camelot transitions, soft pause/resume fades, EBU R128 loudness attenuation),
 * uninterrupted background track transitions while locked, and native Lock Screen / Dynamic Island controls.
 */

export interface HomeMusicIosBridge {
  versionName: string;
  versionCode: number;
  serverUrl: string;
  nativeSearchBar?: boolean;
  getVersionName?: () => string;
  getVersionCode?: () => number;
}

interface WebkitMessageHandler {
  postMessage: (msg: Record<string, unknown>) => void;
}

interface DeckEventPayload {
  currentTime?: number;
  duration?: number;
  code?: number;
  message?: string;
}

interface IosWindow extends Window {
  HomeMusicIOS?: HomeMusicIosBridge;
  webkit?: {
    messageHandlers?: {
      homemusic?: WebkitMessageHandler;
    };
  };
  __hmIosDeckEvent?: (deckId: number, event: string, payload?: DeckEventPayload) => void;
  __hmIosAuthEvent?: (kind: string, value?: string) => void;
  __hmIosSearchEvent?: (kind: string, value?: string) => void;
}

const BLOB_CHUNK_BYTES = 512 * 1024;
let nextDeckId = 1;

interface DeckListener {
  onNativeEvent: (event: string, payload: DeckEventPayload) => void;
}

const activeDecks = new Map<number, DeckListener>();
let listenerInstalled = false;

function iosWin(): IosWindow | null {
  return typeof window !== 'undefined' ? (window as IosWindow) : null;
}

function handler(): WebkitMessageHandler | null {
  return iosWin()?.webkit?.messageHandlers?.homemusic ?? null;
}

export function getNativeIos(): HomeMusicIosBridge | null {
  const w = iosWin();
  if (!w?.HomeMusicIOS || !handler()) return null;
  return w.HomeMusicIOS;
}

export function isNativeIos(): boolean {
  return getNativeIos() !== null;
}

/** True only inside iOS Safari's Home-Screen standalone PWA (never inside the native Swift `.ipa` shell). */
export function isIosStandalonePwa(): boolean {
  if (isNativeIos() || typeof navigator === 'undefined') return false;
  return Boolean((navigator as Navigator & { standalone?: boolean }).standalone);
}

if (typeof document !== 'undefined' && isIosStandalonePwa()) {
  document.documentElement.dataset.iosPwa = '1';
}

export function postIosCommand(cmd: string, params: Record<string, unknown> = {}): boolean {
  const h = handler();
  if (!h) return false;
  try {
    h.postMessage({ cmd, ...params });
    return true;
  } catch (err) {
    console.debug('ios bridge postMessage failed', cmd, err);
    return false;
  }
}

export function openIosServerPrompt(): void {
  postIosCommand('changeServer');
}

export function versionCodeFromName(name: string | null | undefined): number {
  const tuple = parseVersionTuple(name);
  if (!tuple) return 0;
  return tuple[0] * 10000 + tuple[1] * 100 + tuple[2];
}

export function iosNativeVersionName(bridge?: HomeMusicIosBridge | null): string {
  const b = bridge === undefined ? getNativeIos() : bridge;
  return (b?.getVersionName?.() ?? b?.versionName ?? '').trim();
}

export function iosNativeVersionCode(bridge?: HomeMusicIosBridge | null): number {
  const b = bridge === undefined ? getNativeIos() : bridge;
  if (!b) return 0;
  const rawCode = b.getVersionCode?.() ?? b.versionCode;
  const numCode = typeof rawCode === 'number' && Number.isFinite(rawCode) ? rawCode : 0;
  const derivedCode = versionCodeFromName(iosNativeVersionName(b));
  return Math.max(numCode, derivedCode);
}

function iosAtLeast(minTuple: VersionTuple, minCode: number): boolean {
  const b = getNativeIos();
  const rawCode = b?.getVersionCode?.() ?? b?.versionCode;
  const explicitCode = typeof rawCode === 'number' && Number.isFinite(rawCode) ? rawCode : 0;
  if (explicitCode >= minCode) return true;
  const tuple = parseVersionTuple(iosNativeVersionName(b));
  if (tuple) return compareVersionTuples(tuple, minTuple) >= 0;
  return false;
}

export function supportsIosWebAuth(): boolean {
  return isNativeIos() && iosAtLeast([2026, 12, 67], 20261267);
}

export type IosAuthEventKind = 'code' | 'passkeyAdded' | 'cancelled' | 'failed';

let pendingAuthResolve: ((res: { kind: IosAuthEventKind; value: string }) => void) | null = null;
let pendingAuthStartTimer: number | null = null;
let authListenerInstalled = false;

function clearPendingAuthStartTimer(): void {
  if (pendingAuthStartTimer !== null && typeof window !== 'undefined') {
    window.clearTimeout(pendingAuthStartTimer);
    pendingAuthStartTimer = null;
  }
}

function settlePendingAuth(res: { kind: IosAuthEventKind; value: string }): void {
  clearPendingAuthStartTimer();
  const resolve = pendingAuthResolve;
  pendingAuthResolve = null;
  resolve?.(res);
}

function ensureAuthDispatcher(): void {
  if (authListenerInstalled) return;
  const w = iosWin();
  if (!w) return;
  authListenerInstalled = true;
  w.__hmIosAuthEvent = (rawKind: string, rawVal?: string) => {
    if (rawKind === 'started') {
      clearPendingAuthStartTimer();
      return;
    }
    const kind: IosAuthEventKind =
      rawKind === 'code' || rawKind === 'passkeyAdded' || rawKind === 'failed' ? rawKind : 'cancelled';
    settlePendingAuth({ kind, value: rawVal ?? '' });
  };
}

export function cancelIosWebAuth(): void {
  postIosCommand('cancelWebAuth');
  settlePendingAuth({ kind: 'cancelled', value: '' });
}

export function startIosWebAuth(path = '/?ios_auth=1'): Promise<{ kind: IosAuthEventKind; value: string }> {
  ensureAuthDispatcher();
  if (pendingAuthResolve) {
    settlePendingAuth({ kind: 'cancelled', value: '' });
  }
  if (!supportsIosWebAuth()) {
    return Promise.resolve({
      kind: 'failed',
      value: 'Обновите приложение HomeMusic (.ipa до свежей версии), чтобы входить с Face ID',
    });
  }
  if (!postIosCommand('startWebAuth', { path })) {
    return Promise.resolve({ kind: 'failed', value: 'Не удалось открыть системное окно входа iOS' });
  }
  return new Promise((resolve) => {
    pendingAuthResolve = resolve;
    if (typeof window !== 'undefined' && iosAtLeast([2026, 12, 69], 20261269)) {
      pendingAuthStartTimer = window.setTimeout(() => {
        settlePendingAuth({
          kind: 'failed',
          value: 'Системное окно входа iOS не ответило. Войдите по логину и паролю.',
        });
      }, 2000);
    }
  });
}

export function clearIosAuthSession(): void {
  postIosCommand('clearAuthSession');
}

let lastIdleTimerDisabled = false;

export function setIosIdleTimerDisabled(disabled: boolean): void {
  if (disabled === lastIdleTimerDisabled) return;
  if (!isNativeIos()) return;
  lastIdleTimerDisabled = disabled;
  postIosCommand('setIdleTimerDisabled', { disabled });
}

export function supportsIosNativeSearchBar(): boolean {
  const bridge = getNativeIos();
  return Boolean(bridge?.nativeSearchBar);
}

export interface IosSearchCallbacks {
  onInput: (text: string) => void;
  onSubmit: (text: string) => void;
  onClose: () => void;
  onFocus: (focused: boolean) => void;
}

const searchOwners: Array<{ id: symbol; cb: IosSearchCallbacks }> = [];
let searchDispatcherInstalled = false;

function ensureSearchDispatcher(): void {
  if (searchDispatcherInstalled) return;
  const w = iosWin();
  if (!w) return;
  searchDispatcherInstalled = true;
  w.__hmIosSearchEvent = (kind: string, value?: string) => {
    const active = searchOwners[searchOwners.length - 1]?.cb;
    if (!active) return;
    const text = value ?? '';
    switch (kind) {
      case 'input':
        active.onInput(text);
        break;
      case 'submit':
        active.onSubmit(text);
        break;
      case 'close':
        active.onClose();
        break;
      case 'focus':
        active.onFocus(text === '1');
        break;
    }
  };
}

export function registerIosSearchOwner(id: symbol, cb: IosSearchCallbacks): () => void {
  ensureSearchDispatcher();
  const existing = searchOwners.findIndex((o) => o.id === id);
  if (existing >= 0) searchOwners[existing] = { id, cb };
  else searchOwners.push({ id, cb });
  return () => {
    const idx = searchOwners.findIndex((o) => o.id === id);
    if (idx >= 0) searchOwners.splice(idx, 1);
    if (searchOwners.length === 0) {
      queueMicrotask(() => {
        if (searchOwners.length === 0) {
          postIosCommand('searchBarSync', {
            visible: false,
            text: '',
            placeholder: 'Поиск',
            closable: false,
            dockOffset: 0,
            focus: false,
          });
        }
      });
    }
  };
}

export function isTopIosSearchOwner(id: symbol): boolean {
  return searchOwners.length > 0 && searchOwners[searchOwners.length - 1]?.id === id;
}

export function syncIosSearchBar(params: {
  visible: boolean;
  text: string;
  placeholder: string;
  count?: number | null;
  closable: boolean;
  dockOffset: number;
  focus?: boolean;
  selectAll?: boolean;
}): void {
  postIosCommand('searchBarSync', {
    visible: params.visible,
    text: params.text,
    placeholder: params.placeholder,
    count: typeof params.count === 'number' ? params.count : null,
    closable: params.closable,
    dockOffset: params.dockOffset,
    focus: Boolean(params.focus),
    selectAll: params.selectAll ?? true,
  });
}

export function focusIosSearchBar(selectAll = true): void {
  postIosCommand('searchBarFocus', { selectAll });
}

export function blurIosSearchBar(): void {
  postIosCommand('searchBarBlur');
}

function ensureDeckDispatcher(): void {
  if (listenerInstalled) return;
  const w = iosWin();
  if (!w) return;
  listenerInstalled = true;
  w.__hmIosDeckEvent = (deckId: number, event: string, payload?: DeckEventPayload) => {
    activeDecks.get(deckId)?.onNativeEvent(event, payload ?? {});
  };
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = '';
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    const slice = bytes.subarray(i, Math.min(i + step, bytes.length));
    binary += String.fromCharCode(...slice);
  }
  return btoa(binary);
}

function resolveStreamUrl(raw: string): string {
  if (!raw || raw.startsWith('blob:') || raw.startsWith('hmfile:') || raw.startsWith('http://') || raw.startsWith('https://')) {
    return raw;
  }
  if (typeof window !== 'undefined') {
    try {
      return new URL(raw, window.location.origin).href;
    } catch {
      return raw;
    }
  }
  return raw;
}

/** Create an `HTMLAudioElement` backed by a dedicated Swift `AVPlayer` deck (`deckId`) with 60fps interpolated clock. */
export function createNativeIosAudioDeck(baseElement?: HTMLAudioElement): HTMLAudioElement {
  ensureDeckDispatcher();
  const el = baseElement ?? document.createElement('audio');
  const deckId = nextDeckId++;

  let rawSrc = '';
  let resolvedSrc = '';
  let anchorPos = 0;
  let anchorPerf = typeof performance !== 'undefined' ? performance.now() : 0;
  let durationSec = NaN;
  let isPaused = true;
  let isPlaying = false;
  let isEnded = false;
  let vol = 1;
  let isMuted = false;
  let rate = 1;
  let ready = 0;
  let loadGeneration = 0;
  let mediaErr: { code: number; message: string } | null = null;
  let pendingPlayResolve: (() => void) | null = null;
  let pendingPlayReject: ((err: Error) => void) | null = null;

  const currentInterpolatedTime = (): number => {
    if (!isPlaying || isPaused || isEnded) return anchorPos;
    const now = typeof performance !== 'undefined' ? performance.now() : anchorPerf;
    const dt = Math.max(0, (now - anchorPerf) / 1000) * rate;
    const pos = anchorPos + dt;
    return Number.isFinite(durationSec) && durationSec > 0 ? Math.min(durationSec, pos) : pos;
  };

  const setAnchor = (pos: number): void => {
    if (Number.isFinite(pos) && pos >= 0) {
      anchorPos = pos;
      anchorPerf = typeof performance !== 'undefined' ? performance.now() : 0;
    }
  };

  const settlePlayPromise = (err?: Error): void => {
    const res = pendingPlayResolve;
    const rej = pendingPlayReject;
    pendingPlayResolve = null;
    pendingPlayReject = null;
    if (err) rej?.(err);
    else res?.();
  };

  activeDecks.set(deckId, {
    onNativeEvent: (event: string, payload: DeckEventPayload) => {
      if (typeof payload.duration === 'number' && payload.duration > 0) {
        const changed = !Number.isFinite(durationSec) || Math.abs(durationSec - payload.duration) > 0.05;
        durationSec = payload.duration;
        if (changed) el.dispatchEvent(new Event('durationchange'));
      }
      if (typeof payload.currentTime === 'number' && Number.isFinite(payload.currentTime)) {
        setAnchor(payload.currentTime);
      }

      switch (event) {
        case 'loadedmetadata':
          ready = Math.max(ready, 1);
          el.dispatchEvent(new Event('loadedmetadata'));
          break;
        case 'canplay':
          ready = 4;
          el.dispatchEvent(new Event('canplay'));
          break;
        case 'playing':
          ready = 4;
          isPaused = false;
          isPlaying = true;
          isEnded = false;
          mediaErr = null;
          setAnchor(payload.currentTime ?? anchorPos);
          settlePlayPromise();
          el.dispatchEvent(new Event('play'));
          el.dispatchEvent(new Event('playing'));
          break;
        case 'timeupdate':
          el.dispatchEvent(new Event('timeupdate'));
          break;
        case 'waiting':
          isPlaying = false;
          ready = Math.min(ready, 2);
          el.dispatchEvent(new Event('waiting'));
          break;
        case 'seeking':
          el.dispatchEvent(new Event('seeking'));
          break;
        case 'seeked':
          el.dispatchEvent(new Event('seeked'));
          break;
        case 'pause':
          isPlaying = false;
          isPaused = true;
          el.dispatchEvent(new Event('pause'));
          break;
        case 'ended':
          isPlaying = false;
          isPaused = true;
          isEnded = true;
          if (Number.isFinite(durationSec) && durationSec > 0) setAnchor(durationSec);
          el.dispatchEvent(new Event('ended'));
          break;
        case 'error': {
          isPlaying = false;
          isPaused = true;
          ready = 0;
          mediaErr = {
            code: typeof payload.code === 'number' ? payload.code : 4,
            message: typeof payload.message === 'string' ? payload.message : 'Ошибка воспроизведения',
          };
          const err = new Error(mediaErr.message);
          err.name = 'NotSupportedError';
          settlePlayPromise(err);
          el.dispatchEvent(new Event('error'));
          break;
        }
      }
    },
  });

  const stageBlobToSwift = async (blobUrl: string, gen: number): Promise<void> => {
    try {
      const resp = await fetch(blobUrl);
      if (gen !== loadGeneration) return;
      const mime = resp.headers.get('content-type') ?? '';
      const buf = new Uint8Array(await resp.arrayBuffer());
      if (gen !== loadGeneration) return;
      postIosCommand('blobBegin', { deckId, mime });
      for (let offset = 0; offset < buf.length; offset += BLOB_CHUNK_BYTES) {
        if (gen !== loadGeneration) return;
        const slice = buf.subarray(offset, Math.min(offset + BLOB_CHUNK_BYTES, buf.length));
        postIosCommand('blobChunk', { deckId, data: bytesToBase64(slice) });
      }
      if (gen !== loadGeneration) return;
      postIosCommand('blobCommit', { deckId });
    } catch (err) {
      if (gen !== loadGeneration) return;
      const msg = err instanceof Error ? err.message : 'Не удалось прочитать локальный файл';
      activeDecks.get(deckId)?.onNativeEvent('error', { code: 4, message: msg });
    }
  };

  const triggerLoad = (): void => {
    const gen = ++loadGeneration;
    setAnchor(0);
    durationSec = NaN;
    isEnded = false;
    isPlaying = false;
    ready = 0;
    mediaErr = null;
    if (!rawSrc) {
      isPaused = true;
      settlePlayPromise();
      postIosCommand('deckClear', { deckId });
      return;
    }
    postIosCommand('deckVolume', { deckId, volume: vol, muted: isMuted });
    if (rate !== 1) postIosCommand('deckRate', { deckId, rate });
    if (rawSrc.startsWith('blob:')) {
      void stageBlobToSwift(rawSrc, gen);
    } else {
      postIosCommand('deckLoad', { deckId, url: resolvedSrc });
    }
  };

  Object.defineProperties(el, {
    src: {
      configurable: true,
      get: () => resolvedSrc,
      set: (val: string) => {
        rawSrc = val ?? '';
        resolvedSrc = resolveStreamUrl(rawSrc);
        triggerLoad();
      },
    },
    currentTime: {
      configurable: true,
      get: () => currentInterpolatedTime(),
      set: (val: number) => {
        if (!Number.isFinite(val) || val < 0) return;
        setAnchor(val);
        isEnded = false;
        if (rawSrc) postIosCommand('deckSeek', { deckId, seconds: val });
      },
    },
    duration: {
      configurable: true,
      get: () => durationSec,
    },
    paused: {
      configurable: true,
      get: () => isPaused,
    },
    ended: {
      configurable: true,
      get: () => isEnded,
    },
    volume: {
      configurable: true,
      get: () => vol,
      set: (val: number) => {
        if (!Number.isFinite(val)) return;
        vol = Math.max(0, Math.min(1, val));
        postIosCommand('deckVolume', { deckId, volume: vol, muted: isMuted });
      },
    },
    muted: {
      configurable: true,
      get: () => isMuted,
      set: (val: boolean) => {
        isMuted = Boolean(val);
        postIosCommand('deckVolume', { deckId, volume: vol, muted: isMuted });
      },
    },
    playbackRate: {
      configurable: true,
      get: () => rate,
      set: (val: number) => {
        if (!Number.isFinite(val) || val <= 0) return;
        setAnchor(currentInterpolatedTime());
        rate = val;
        postIosCommand('deckRate', { deckId, rate });
      },
    },
    readyState: {
      configurable: true,
      get: () => ready,
    },
    error: {
      configurable: true,
      get: () => mediaErr,
    },
    play: {
      configurable: true,
      value: (): Promise<void> => {
        if (!rawSrc) {
          const abort = new Error('Аудиопоток не задан');
          abort.name = 'AbortError';
          return Promise.reject(abort);
        }
        isPaused = false;
        isEnded = false;
        postIosCommand('deckVolume', { deckId, volume: vol, muted: isMuted });
        postIosCommand('deckPlay', { deckId });
        if (isPlaying) return Promise.resolve();
        return new Promise<void>((resolve, reject) => {
          settlePlayPromise();
          pendingPlayResolve = resolve;
          pendingPlayReject = reject;
        });
      },
    },
    pause: {
      configurable: true,
      value: (): void => {
        setAnchor(currentInterpolatedTime());
        isPlaying = false;
        isPaused = true;
        settlePlayPromise();
        postIosCommand('deckPause', { deckId });
      },
    },
    load: {
      configurable: true,
      value: (): void => {
        triggerLoad();
      },
    },
    getAttribute: {
      configurable: true,
      value: (attr: string): string | null => {
        if (attr === 'src') return rawSrc || null;
        return HTMLElement.prototype.getAttribute.call(el, attr);
      },
    },
    removeAttribute: {
      configurable: true,
      value: (attr: string): void => {
        if (attr === 'src') {
          rawSrc = '';
          resolvedSrc = '';
          triggerLoad();
          return;
        }
        HTMLElement.prototype.removeAttribute.call(el, attr);
      },
    },
  });

  return el;
}
