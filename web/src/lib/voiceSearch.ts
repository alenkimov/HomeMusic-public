import { useCallback, useEffect, useRef, useState } from 'react';
import { errorMessage, isAbort } from '../api/client';
import {
  downloadTinyAsrModels,
  getTinyAsrState,
  getTinyAsrStatus,
  subscribeTinyAsrState,
  transcribeOfflinePcm16k,
  type TinyAsrLang,
} from './tinyAsrOffline';
import { dismissToast, toast } from './ui';

export const MIN_VOICE_DURATION_MS = 400;
export const MAX_VOICE_DURATION_MS = 15_000;
export const VOICE_TOO_SHORT_MSG = 'Удерживайте кнопку чуть дольше или говорите чётче';

export type VoiceSearchPhase = 'idle' | 'downloading' | 'recording' | 'processing';

export type VoiceRecognitionResult =
  | { kind: 'too_short' }
  | { kind: 'ok'; text: string };

export interface RecognizeVoiceOpts {
  language?: TinyAsrLang;
  signal?: AbortSignal;
}

interface WebAudioWindow extends Window {
  webkitAudioContext?: typeof AudioContext;
}

const MIME_CANDIDATES = [
  'audio/webm;codecs=opus',
  'audio/webm',
  'audio/mp4',
  'audio/ogg;codecs=opus',
  'audio/ogg',
] as const;

function pickRecorderMimeType(): string | undefined {
  if (typeof MediaRecorder === 'undefined' || typeof MediaRecorder.isTypeSupported !== 'function') {
    return undefined;
  }
  return MIME_CANDIDATES.find((mime) => MediaRecorder.isTypeSupported(mime));
}

function resolveAudioContextCtor(): typeof AudioContext | null {
  if (typeof AudioContext !== 'undefined') return AudioContext;
  if (typeof window !== 'undefined') {
    return (window as WebAudioWindow).webkitAudioContext ?? null;
  }
  return null;
}

export async function decodeAudioToPcm16k(audio: Blob): Promise<Float32Array> {
  const AudioCtx = resolveAudioContextCtor();
  if (!AudioCtx || typeof OfflineAudioContext === 'undefined') {
    throw new Error('Браузер не поддерживает декодирование аудио для распознавания речи');
  }
  const ctx = new AudioCtx();
  try {
    const raw = await audio.arrayBuffer();
    const decoded = await ctx.decodeAudioData(raw);
    const targetLength = Math.max(1, Math.ceil(decoded.duration * 16000));
    const offline = new OfflineAudioContext(1, targetLength, 16000);
    const source = offline.createBufferSource();
    source.buffer = decoded;
    source.connect(offline.destination);
    source.start(0);
    const rendered = await offline.startRendering();
    return rendered.getChannelData(0).slice();
  } finally {
    await ctx.close().catch((err) => console.debug('AudioContext close failed', err));
  }
}

export async function prepareTinyAsrForVoice(
  onProgress?: (percent: number) => void,
  signal?: AbortSignal,
): Promise<boolean> {
  signal?.throwIfAborted();
  const status = await getTinyAsrStatus();
  signal?.throwIfAborted();
  if (status === 'ready') return false;
  if (status === 'unsupported') {
    throw new Error('Голосовой поиск не поддерживается в этом браузере');
  }

  let lastPercent = getTinyAsrState().progress.percent;
  onProgress?.(lastPercent);
  const unsub = subscribeTinyAsrState(() => {
    const next = getTinyAsrState().progress.percent;
    if (next !== lastPercent) {
      lastPercent = next;
      onProgress?.(next);
    }
  });

  try {
    await downloadTinyAsrModels();
    signal?.throwIfAborted();
    return true;
  } finally {
    unsub();
  }
}

export async function recognizeRecordedVoice(
  audio: Blob,
  durationMs: number,
  opts: RecognizeVoiceOpts = {},
): Promise<VoiceRecognitionResult> {
  if (durationMs < MIN_VOICE_DURATION_MS) {
    return { kind: 'too_short' };
  }

  await prepareTinyAsrForVoice(undefined, opts.signal);
  const pcm = await decodeAudioToPcm16k(audio);
  opts.signal?.throwIfAborted();
  const text = (await transcribeOfflinePcm16k(pcm, opts.language)).trim();
  return { kind: 'ok', text };
}

function humanizeVoiceError(err: unknown): string {
  if (err instanceof Error) {
    if (err.name === 'NotAllowedError' || err.name === 'PermissionDeniedError') {
      return 'Нет доступа к микрофону. Разрешите запись в настройках браузера';
    }
    if (err.name === 'NotFoundError' || err.name === 'DevicesNotFoundError') {
      return 'Микрофон не найден';
    }
    if (err.name === 'NotReadableError' || err.name === 'TrackStartError') {
      return 'Микрофон занят другим приложением';
    }
  }
  return errorMessage(err);
}

async function ensureModelDownloadedWithToast(
  onPercent: (pct: number) => void,
  setToastId: (id: number | null) => void,
  isCancelled: () => boolean,
): Promise<void> {
  const showToast = (pct: number) => {
    const id = toast(
      `Загрузка голосовой модели (34 МБ)… ${pct} %`,
      'info',
      undefined,
      false,
      { icon: 'download', durationMs: 60_000 },
    );
    setToastId(id);
  };
  onPercent(0);
  showToast(0);
  await prepareTinyAsrForVoice((pct) => {
    if (isCancelled()) return;
    onPercent(pct);
    showToast(pct);
  });
}

async function finalizeRecordedBlob(
  audioBlob: Blob,
  durationMs: number,
  language: TinyAsrLang | undefined,
  signal: AbortSignal,
  onResult: (text: string) => void,
): Promise<void> {
  const result = await recognizeRecordedVoice(audioBlob, durationMs, { language, signal });
  if (signal.aborted) return;
  if (result.kind === 'too_short') {
    toast(VOICE_TOO_SHORT_MSG, 'info');
  } else if (!result.text) {
    toast('Речь не распознана. Попробуйте сказать чётче', 'info');
  } else {
    onResult(result.text);
  }
}

interface RecorderSessionOpts {
  stream: MediaStream;
  language: TinyAsrLang | undefined;
  isCancelled: () => boolean;
  onMediaStop: () => void;
  onProcessing: () => AbortController;
  onDone: (ctl: AbortController) => void;
  onResult: (text: string) => void;
  onError: (msg: string) => void;
  onShort: () => void;
}

function createVoiceRecorderSession(opts: RecorderSessionOpts): MediaRecorder {
  const mimeType = pickRecorderMimeType();
  const recorder = mimeType ? new MediaRecorder(opts.stream, { mimeType }) : new MediaRecorder(opts.stream);
  const chunks: Blob[] = [];
  const startedAt = performance.now();

  recorder.ondataavailable = (ev: BlobEvent) => {
    if (ev.data && ev.data.size > 0) chunks.push(ev.data);
  };
  recorder.onerror = () => {
    opts.onMediaStop();
    if (!opts.isCancelled()) opts.onError('Не удалось записать звук с микрофона');
  };
  recorder.onstop = () => {
    const durationMs = performance.now() - startedAt;
    const resolvedMime = recorder.mimeType || mimeType || 'audio/webm';
    opts.onMediaStop();
    if (opts.isCancelled()) return;
    if (durationMs < MIN_VOICE_DURATION_MS) {
      opts.onShort();
      return;
    }
    const ctl = opts.onProcessing();
    void finalizeRecordedBlob(new Blob(chunks, { type: resolvedMime }), durationMs, opts.language, ctl.signal, opts.onResult)
      .catch((err) => {
        if (!opts.isCancelled() && !ctl.signal.aborted && !isAbort(err)) opts.onError(humanizeVoiceError(err));
      })
      .finally(() => opts.onDone(ctl));
  };

  recorder.start();
  return recorder;
}

interface VoiceCaptureCtx {
  language: TinyAsrLang | undefined;
  isCancelled: () => boolean;
  setPhase: (p: VoiceSearchPhase) => void;
  setPercent: (pct: number) => void;
  setToastId: (id: number | null) => void;
  dismissToast: () => void;
  setStream: (s: MediaStream | null) => void;
  setRecorder: (r: MediaRecorder | null) => void;
  setTimer: (t: number | undefined) => void;
  setAbort: (c: AbortController | null) => void;
  getAbort: () => AbortController | null;
  stopMedia: () => void;
  stopRecording: () => void;
  onResult: (text: string) => void;
  onError: (msg: string) => void;
}

async function runVoiceCapturePipeline(ctx: VoiceCaptureCtx): Promise<void> {
  const status = await getTinyAsrStatus();
  if (ctx.isCancelled()) return;

  if (status !== 'ready') {
    ctx.setPhase('downloading');
    try {
      await ensureModelDownloadedWithToast(ctx.setPercent, ctx.setToastId, ctx.isCancelled);
    } catch (err) {
      ctx.dismissToast();
      if (!ctx.isCancelled()) {
        ctx.setPhase('idle');
        ctx.onError(humanizeVoiceError(err));
      }
      return;
    }
    ctx.dismissToast();
    if (ctx.isCancelled()) {
      ctx.setPhase('idle');
      return;
    }
  }

  ctx.setPhase('recording');
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    if (ctx.isCancelled()) {
      for (const track of stream.getTracks()) track.stop();
      return;
    }
    ctx.setStream(stream);
    ctx.setRecorder(
      createVoiceRecorderSession({
        stream,
        language: ctx.language,
        isCancelled: ctx.isCancelled,
        onMediaStop: ctx.stopMedia,
        onShort: () => {
          ctx.setPhase('idle');
          toast(VOICE_TOO_SHORT_MSG, 'info');
        },
        onProcessing: () => {
          const ctl = new AbortController();
          ctx.setAbort(ctl);
          ctx.setPhase('processing');
          return ctl;
        },
        onResult: ctx.onResult,
        onError: (msg) => {
          ctx.setPhase('idle');
          ctx.onError(msg);
        },
        onDone: (ctl) => {
          if (ctx.getAbort() === ctl) ctx.setAbort(null);
          if (!ctx.isCancelled()) ctx.setPhase('idle');
        },
      }),
    );
    ctx.setTimer(window.setTimeout(ctx.stopRecording, MAX_VOICE_DURATION_MS));
  } catch (err) {
    if (!ctx.isCancelled()) {
      ctx.setPhase('idle');
      ctx.onError(humanizeVoiceError(err));
    }
  }
}

export interface UseVoiceSearchOptions {
  onResult: (text: string) => void;
  onError?: (message: string) => void;
  language?: TinyAsrLang;
}

export interface UseVoiceSearchState {
  phase: VoiceSearchPhase;
  downloadPercent: number;
  toggle: () => void;
  cancel: () => void;
}

export function useVoiceSearch({ onResult, onError, language }: UseVoiceSearchOptions): UseVoiceSearchState {
  const [phase, setPhase] = useState<VoiceSearchPhase>('idle');
  const [downloadPercent, setDownloadPercent] = useState(0);

  const callbacksRef = useRef({ onResult, onError });
  useEffect(() => {
    callbacksRef.current = { onResult, onError };
  });

  const streamRef = useRef<MediaStream | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const timerRef = useRef<number | undefined>(undefined);
  const abortRef = useRef<AbortController | null>(null);
  const downloadToastRef = useRef<number | null>(null);
  const cancelledRef = useRef(false);
  const mountedRef = useRef(true);

  const dismissDownloadToast = useCallback(() => {
    if (downloadToastRef.current !== null) {
      dismissToast(downloadToastRef.current);
      downloadToastRef.current = null;
    }
  }, []);

  const stopMedia = useCallback(() => {
    if (timerRef.current !== undefined) {
      window.clearTimeout(timerRef.current);
      timerRef.current = undefined;
    }
    const stream = streamRef.current;
    streamRef.current = null;
    if (stream) {
      for (const track of stream.getTracks()) track.stop();
    }
    recorderRef.current = null;
  }, []);

  const reportError = useCallback((msg: string) => {
    if (callbacksRef.current.onError) callbacksRef.current.onError(msg);
    else toast(msg, 'error');
  }, []);

  const cancel = useCallback(() => {
    cancelledRef.current = true;
    abortRef.current?.abort();
    abortRef.current = null;
    dismissDownloadToast();
    const rec = recorderRef.current;
    if (rec && rec.state !== 'inactive') {
      rec.ondataavailable = null;
      rec.onstop = null;
      rec.onerror = null;
      try {
        rec.stop();
      } catch (err) {
        console.debug('MediaRecorder stop failed', err);
      }
    }
    stopMedia();
    if (mountedRef.current) setPhase('idle');
  }, [dismissDownloadToast, stopMedia]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      cancel();
    };
  }, [cancel]);

  const stopRecording = useCallback(() => {
    const rec = recorderRef.current;
    if (!rec || rec.state === 'inactive') return;
    try {
      rec.stop();
    } catch (err) {
      console.debug('MediaRecorder stop failed', err);
      stopMedia();
      if (mountedRef.current) setPhase('idle');
    }
  }, [stopMedia]);

  const beginRecording = useCallback(() => {
    if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      reportError('Голосовой ввод не поддерживается в этом браузере');
      return;
    }
    cancelledRef.current = false;
    void runVoiceCapturePipeline({
      language,
      isCancelled: () => !mountedRef.current || cancelledRef.current,
      setPhase,
      setPercent: setDownloadPercent,
      setToastId: (id) => { downloadToastRef.current = id; },
      dismissToast: dismissDownloadToast,
      setStream: (s) => { streamRef.current = s; },
      setRecorder: (r) => { recorderRef.current = r; },
      setTimer: (t) => { timerRef.current = t; },
      setAbort: (c) => { abortRef.current = c; },
      getAbort: () => abortRef.current,
      stopMedia,
      stopRecording,
      onResult: (text) => callbacksRef.current.onResult(text),
      onError: reportError,
    });
  }, [dismissDownloadToast, language, reportError, stopMedia, stopRecording]);

  const toggle = useCallback(() => {
    if (phase === 'idle') beginRecording();
    else if (phase === 'recording') stopRecording();
  }, [beginRecording, phase, stopRecording]);

  return { phase, downloadPercent, toggle, cancel };
}
