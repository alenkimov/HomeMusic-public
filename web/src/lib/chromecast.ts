import { useSyncExternalStore } from 'react';
import { api, errorMessage } from '../api/client';
import { hardPause, setMediaPlaybackState, updateMediaPosition } from './listenMedia';
import { getListenState, playbackRef, rt, setState } from './listenState';
import { reportStart } from './listenTelemetry';
import type { ListenTrack } from './listenTrack';
import { isNativeMobile } from './nativeAndroid';
import { setNowPlayingSource } from './nowPlayingReporter';
import { toast } from './ui';

const CAST_SDK_URL = 'https://www.gstatic.com/cv/js/sender/v1/cast_sender.js?loadCastFramework=1';
const CAST_SDK_TIMEOUT_MS = 4500;
const DEFAULT_RECEIVER_APP_ID = 'CC1AD845';

interface CastImage {
  url: string;
}

interface CastMusicMetadata {
  title?: string;
  artist?: string;
  albumName?: string;
  images?: CastImage[];
}

interface CastMediaInfo {
  metadata?: CastMusicMetadata;
  duration?: number;
}

interface CastLoadRequest {
  autoplay?: boolean;
  currentTime?: number;
}

interface CastMediaSession {
  idleReason?: string | null;
}

interface CastSession {
  getCastDevice(): { friendlyName?: string } | null;
  getMediaSession(): CastMediaSession | null;
  loadMedia(req: CastLoadRequest): Promise<void>;
  endSession(stopCasting: boolean): void;
}

interface CastContextInstance {
  setOptions(opts: { receiverApplicationId: string; autoJoinPolicy: string }): void;
  addEventListener(eventType: string, handler: (ev: { castState?: string; sessionState?: string }) => void): void;
  getCastState(): string;
  getCurrentSession(): CastSession | null;
  requestSession(): Promise<void>;
}

interface CastRemotePlayer {
  isConnected: boolean;
  isMediaLoaded: boolean;
  isPaused: boolean;
  currentTime: number;
  duration: number;
  volumeLevel: number;
  playerState: string | null;
}

interface CastRemotePlayerController {
  addEventListener(eventType: string, handler: () => void): void;
  playOrPause(): void;
  seek(): void;
  setVolumeLevel(): void;
}

interface CastFramework {
  CastContext: { getInstance(): CastContextInstance };
  CastContextEventType: { CAST_STATE_CHANGED: string; SESSION_STATE_CHANGED: string };
  CastState: { NO_DEVICES_AVAILABLE: string; NOT_CONNECTED: string; CONNECTING: string; CONNECTED: string };
  SessionState: { SESSION_STARTED: string; SESSION_RESUMED: string; SESSION_ENDED: string };
  RemotePlayer: new () => CastRemotePlayer;
  RemotePlayerController: new (player: CastRemotePlayer) => CastRemotePlayerController;
  RemotePlayerEventType: {
    IS_CONNECTED_CHANGED: string;
    IS_PAUSED_CHANGED: string;
    CURRENT_TIME_CHANGED: string;
    DURATION_CHANGED: string;
    VOLUME_LEVEL_CHANGED: string;
    PLAYER_STATE_CHANGED: string;
  };
}

interface ChromeCastNamespace {
  AutoJoinPolicy: { ORIGIN_SCOPED: string };
  Image: new (url: string) => CastImage;
  media: {
    DEFAULT_MEDIA_RECEIVER_APP_ID?: string;
    MediaInfo: new (contentId: string, contentType: string) => CastMediaInfo;
    MusicTrackMediaMetadata: new () => CastMusicMetadata;
    LoadRequest: new (mediaInfo: CastMediaInfo) => CastLoadRequest;
  };
}

interface CastWindow extends Window {
  chrome?: { cast?: ChromeCastNamespace };
  cast?: { framework?: CastFramework };
  __onGCastApiAvailable?: (isAvailable: boolean) => void;
}

export interface ChromecastState {
  supported: boolean;
  ready: boolean;
  available: boolean;
  connected: boolean;
  connecting: boolean;
  deviceName: string | null;
}

export function isCastEnvironmentSupported(): boolean {
  if (typeof window === 'undefined' || isNativeMobile() || !window.isSecureContext) return false;
  if (typeof navigator !== 'undefined' && /\b(iPad|iPhone|iPod|CriOS|FxiOS)\b/i.test(navigator.userAgent)) {
    return false;
  }
  const w = window as CastWindow;
  return Boolean(w.chrome);
}

let state: ChromecastState = {
  supported: isCastEnvironmentSupported(),
  ready: false,
  available: false,
  connected: false,
  connecting: false,
  deviceName: null,
};

const listeners = new Set<() => void>();
let sdkPromise: Promise<boolean> | null = null;
let remotePlayer: CastRemotePlayer | null = null;
let remoteController: CastRemotePlayerController | null = null;
let loadRevision = 0;
let lastFinishedRef: string | null = null;

function emit(patch: Partial<ChromecastState>) {
  state = { ...state, ...patch };
  for (const fn of listeners) fn();
}

export function useChromecast(): ChromecastState {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => state,
    () => state,
  );
}

export function isCasting(): boolean {
  return state.connected;
}

function getCastApis(): { framework: CastFramework; chromeCast: ChromeCastNamespace } | null {
  if (typeof window === 'undefined') return null;
  const w = window as CastWindow;
  if (!w.cast?.framework || !w.chrome?.cast) return null;
  return { framework: w.cast.framework, chromeCast: w.chrome.cast };
}

function initFramework(): boolean {
  const apis = getCastApis();
  if (!apis) return false;
  if (remotePlayer && remoteController) return true;

  const { framework, chromeCast } = apis;
  const ctx = framework.CastContext.getInstance();
  ctx.setOptions({
    receiverApplicationId: chromeCast.media.DEFAULT_MEDIA_RECEIVER_APP_ID ?? DEFAULT_RECEIVER_APP_ID,
    autoJoinPolicy: chromeCast.AutoJoinPolicy.ORIGIN_SCOPED,
  });

  remotePlayer = new framework.RemotePlayer();
  remoteController = new framework.RemotePlayerController(remotePlayer);

  const syncCastState = () => {
    const castState = ctx.getCastState();
    const session = ctx.getCurrentSession();
    const connected = castState === framework.CastState.CONNECTED && session !== null;
    const connecting = castState === framework.CastState.CONNECTING;
    const available = castState !== framework.CastState.NO_DEVICES_AVAILABLE;
    const deviceName = connected ? (session.getCastDevice()?.friendlyName ?? 'Chromecast') : null;
    emit({ ready: true, available, connected, connecting, deviceName });
  };

  ctx.addEventListener(framework.CastContextEventType.CAST_STATE_CHANGED, syncCastState);

  ctx.addEventListener(framework.CastContextEventType.SESSION_STATE_CHANGED, (ev) => {
    syncCastState();
    const ss = ev.sessionState;
    if (ss === framework.SessionState.SESSION_STARTED || ss === framework.SessionState.SESSION_RESUMED) {
      setNowPlayingSource('cast');
      const cur = getListenState();
      if (rt.audio) hardPause(rt.audio);
      if (cur.track) {
        const shouldPlay = cur.phase === 'playing' || cur.phase === 'loading' || cur.phase === 'resolving';
        void castLoadTrack(cur.track, cur.position, shouldPlay);
      }
    } else if (ss === framework.SessionState.SESSION_ENDED) {
      setNowPlayingSource('web');
      const cur = getListenState();
      const pos = remotePlayer && Number.isFinite(remotePlayer.currentTime) ? remotePlayer.currentTime : cur.position;
      const wasPlaying = cur.phase === 'playing';
      if (cur.track && cur.queue.length > 0) {
        rt.start(cur.queue, cur.index, { position: pos, autoplay: wasPlaying, immediate: true });
      }
    }
  });

  const evt = framework.RemotePlayerEventType;
  remoteController.addEventListener(evt.CURRENT_TIME_CHANGED, () => {
    if (!state.connected || !remotePlayer) return;
    const pos = Number.isFinite(remotePlayer.currentTime) ? Math.max(0, remotePlayer.currentTime) : 0;
    const dur = remotePlayer.duration > 0 ? remotePlayer.duration : getListenState().duration;
    setState({ position: pos, ...(dur > 0 ? { duration: dur } : {}) });
    if (dur > 0) updateMediaPosition(dur, pos, 1);
  });

  remoteController.addEventListener(evt.DURATION_CHANGED, () => {
    if (!state.connected || !remotePlayer || remotePlayer.duration <= 0) return;
    setState({ duration: remotePlayer.duration });
    updateMediaPosition(remotePlayer.duration, remotePlayer.currentTime, 1);
  });

  remoteController.addEventListener(evt.IS_PAUSED_CHANGED, () => {
    if (!state.connected || !remotePlayer) return;
    const phase = remotePlayer.isPaused ? 'paused' : 'playing';
    setState({ phase });
    setMediaPlaybackState(phase);
  });

  remoteController.addEventListener(evt.VOLUME_LEVEL_CHANGED, () => {
    if (!state.connected || !remotePlayer) return;
    const v = Math.max(0, Math.min(1, remotePlayer.volumeLevel));
    if (Number.isFinite(v)) setState({ volume: v });
  });

  remoteController.addEventListener(evt.PLAYER_STATE_CHANGED, () => {
    if (!state.connected || !remotePlayer) return;
    const pState = remotePlayer.playerState;
    if (pState === 'PLAYING') {
      lastFinishedRef = null;
      setState({ phase: 'playing' });
      setMediaPlaybackState('playing');
    } else if (pState === 'PAUSED') {
      setState({ phase: 'paused' });
      setMediaPlaybackState('paused');
    } else if (pState === 'BUFFERING') {
      setState({ phase: 'loading' });
    } else if (pState === 'IDLE') {
      const session = ctx.getCurrentSession();
      const idleReason = session?.getMediaSession()?.idleReason;
      const curTrack = getListenState().track;
      if (idleReason === 'FINISHED' && curTrack && lastFinishedRef !== curTrack.ref) {
        lastFinishedRef = curTrack.ref;
        rt.reportEnd(true);
        if (!rt.advance(true)) {
          setState({ phase: 'ended' });
          setMediaPlaybackState('paused');
        }
      }
    }
  });

  syncCastState();
  return true;
}

let sdkUnsupported = false;

export function ensureCastSdk(): Promise<boolean> {
  if (sdkUnsupported || !isCastEnvironmentSupported()) {
    if (state.supported) emit({ supported: false, ready: false, available: false });
    return Promise.resolve(false);
  }
  if (state.ready) return Promise.resolve(true);
  if (sdkPromise) return sdkPromise;

  sdkPromise = new Promise<boolean>((resolve) => {
    const w = window as CastWindow;
    let settled = false;
    const finish = (ok: boolean) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      if (!ok) {
        sdkUnsupported = true;
        sdkPromise = null;
        emit({ supported: false, ready: false, available: false });
      }
      resolve(ok);
    };
    const timer = window.setTimeout(() => {
      finish(getCastApis() ? initFramework() : false);
    }, CAST_SDK_TIMEOUT_MS);

    if (getCastApis()) {
      finish(initFramework());
      return;
    }
    const prev = w.__onGCastApiAvailable;
    w.__onGCastApiAvailable = (isAvailable: boolean) => {
      prev?.(isAvailable);
      if (isAvailable) finish(initFramework());
      else finish(false);
    };
    const existing = document.querySelector<HTMLScriptElement>(`script[src="${CAST_SDK_URL}"]`);
    if (existing) return;
    const script = document.createElement('script');
    script.src = CAST_SDK_URL;
    script.async = true;
    script.onerror = () => finish(false);
    document.head.appendChild(script);
  });
  return sdkPromise;
}

export async function openCastPicker(): Promise<boolean> {
  let apis = getCastApis();
  if (apis && !state.ready) {
    initFramework();
  } else if (!apis) {
    const ok = await ensureCastSdk();
    apis = ok ? getCastApis() : null;
  }
  if (!apis) {
    toast('Chromecast недоступен в этом браузере — откройте Хаб в Chrome на компьютере или Android', 'info');
    return false;
  }
  try {
    await apis.framework.CastContext.getInstance().requestSession();
    return true;
  } catch (e: unknown) {
    const code = typeof e === 'string' ? e : (e as { code?: string })?.code;
    if (code === 'cancel') return false;
    console.debug('cast requestSession failed', e);
    if (code === 'receiver_unavailable') {
      toast('В текущей Wi-Fi сети не найдено устройств Chromecast или Google-колонок', 'info');
    } else {
      toast('Не удалось подключиться к Chromecast', 'error');
    }
    return false;
  }
}

export function disconnectCast(stopCasting = true): void {
  const apis = getCastApis();
  const session = apis?.framework.CastContext.getInstance().getCurrentSession();
  if (session) {
    try {
      session.endSession(stopCasting);
    } catch (e) {
      console.debug('cast endSession failed', e);
    }
  }
  setNowPlayingSource('web');
  emit({ connected: false, connecting: false, deviceName: null });
}

export async function castLoadTrack(track: ListenTrack, position: number, autoplay: boolean): Promise<boolean> {
  const apis = getCastApis();
  const session = apis?.framework.CastContext.getInstance().getCurrentSession();
  if (!apis || !session) return false;

  const rev = ++loadRevision;
  lastFinishedRef = null;
  if (rt.audio) hardPause(rt.audio);
  setState({ phase: autoplay ? 'loading' : 'paused', error: null });

  try {
    const media = await api.castMedia({
      ref: playbackRef(track),
      title: track.title,
      artist: track.artist,
      album: track.album ?? null,
      cover_url: track.cover_url ?? null,
      track_id: getListenState().info?.track_id ?? track.library_track_id ?? null,
    });
    if (rev !== loadRevision) return false;

    const { chromeCast } = apis;
    const info = new chromeCast.media.MediaInfo(media.stream_url, media.content_type);
    const meta = new chromeCast.media.MusicTrackMediaMetadata();
    meta.title = media.title || track.title;
    meta.artist = media.artist || track.artist;
    if (media.album ?? track.album) meta.albumName = media.album ?? track.album ?? undefined;
    if (media.cover_url) meta.images = [new chromeCast.Image(media.cover_url)];
    info.metadata = meta;
    if (media.duration_s && media.duration_s > 0) info.duration = media.duration_s;

    const req = new chromeCast.media.LoadRequest(info);
    req.autoplay = autoplay;
    req.currentTime = Math.max(0, position);

    await session.loadMedia(req);
    if (rev !== loadRevision) return false;

    setState({
      phase: autoplay ? 'playing' : 'paused',
      position: Math.max(0, position),
      ...(media.duration_s && media.duration_s > 0 ? { duration: media.duration_s } : {}),
    });
    setMediaPlaybackState(autoplay ? 'playing' : 'paused');
    reportStart();
    return true;
  } catch (e) {
    if (rev !== loadRevision) return false;
    console.debug('cast loadMedia failed', e);
    setState({ phase: 'error', error: errorMessage(e) });
    toast(`Chromecast: ${errorMessage(e)}`);
    return false;
  }
}

export function castPause(): void {
  if (!state.connected || !remotePlayer || !remoteController) return;
  if (!remotePlayer.isPaused) remoteController.playOrPause();
  setState({ phase: 'paused' });
  setMediaPlaybackState('paused');
}

export function castResume(): void {
  if (!state.connected || !remotePlayer || !remoteController) return;
  const s = getListenState();
  if ((s.phase === 'error' || s.phase === 'ended') && s.track) {
    void castLoadTrack(s.track, 0, true);
    return;
  }
  if (remotePlayer.isPaused) remoteController.playOrPause();
  setState({ phase: 'playing' });
  setMediaPlaybackState('playing');
}

export function castSeek(seconds: number): void {
  if (!state.connected || !remotePlayer || !remoteController || !Number.isFinite(seconds)) return;
  const clamped = Math.max(0, seconds);
  remotePlayer.currentTime = clamped;
  remoteController.seek();
  setState({ position: clamped });
  const dur = remotePlayer.duration || getListenState().duration;
  if (dur > 0) updateMediaPosition(dur, clamped, 1);
}

export function castSetVolume(volume: number): void {
  if (!state.connected || !remotePlayer || !remoteController || !Number.isFinite(volume)) return;
  remotePlayer.volumeLevel = Math.max(0, Math.min(1, volume));
  remoteController.setVolumeLevel();
}
