import { ApiError, api, errorMessage, isAbort } from '../api/client';
import { filePickerTarget, openFindFile } from './findFile';
import { insertManualTrack, releaseUnplayedClaim, renderManualQueue } from './listenManualQueue';
import {
  aacFallback,
  because,
  clearAudio,
  getListenState,
  markTrackAvailability,
  rt,
  setState,
  type MediaSource,
  type StartOptions,
} from './listenState';
import type { ListenTrack } from './listenTrack';
import { toast } from './ui';

/** Desktop dual-deck standby preloader: opens the next network track on a muted standby `<audio>` element
 * while the current track keeps playing, promoting it seamlessly once ready. */

export function cancelPendingPlayback() {
  const request = rt.pendingPlayback;
  if (!request) return;
  rt.pendingPlayback = null;
  request.controller.abort();
  clearAudio(request.deck);
  releaseUnplayedClaim(request.claim);
  setState({ pending: null });
  if (request.claim) renderManualQueue();
}

export function startStandby(
  queue: readonly ListenTrack[],
  index: number,
  options: StartOptions,
  source: MediaSource,
  context: string,
  hooks: {
    makeAudio: () => HTMLAudioElement;
    startNow: (q: readonly ListenTrack[], i: number, opts: StartOptions, src: MediaSource, prepared?: HTMLAudioElement) => void;
    advance: (auto: boolean, wrap?: boolean) => boolean;
    stepPrev: () => void;
  },
) {
  const track = queue[index];
  const s = getListenState();
  const a = rt.standby ??= hooks.makeAudio();
  const controller = new AbortController();
  const { signal } = controller;
  rt.pendingPlayback = { deck: a, controller, claim: options.claim, queue, index };
  setState({ pending: { track, context, dir: options.dir } });
  if (options.claim) renderManualQueue();
  const sameQueue = !options.list && queue === s.queue;
  const occurrence = sameQueue ? queue.slice(0, index).filter((entry) => entry === track).length : 0;
  let preloading = false;
  let failing = false;
  let retriedServer = false;
  let started = false;

  function promote(playing: boolean) {
    if (signal.aborted || a.seeking || rt.pendingPlayback?.controller.signal !== signal) return;
    const cur = getListenState();
    // Never promote a standby track if the listener paused playback during the transition.
    if (cur.phase === 'paused') return cancelPendingPlayback();
    if (options.claim) {
      [queue, index] = insertManualTrack(track);
    } else if (sameQueue && queue !== cur.queue) {
      let remaining = occurrence;
      queue = cur.queue;
      index = queue.findIndex((entry) => entry === track && remaining-- === 0);
      if (index < 0) return cancelPendingPlayback();
    }
    const chosen = a.getAttribute('src') ?? source.url;
    rt.pendingPlayback = null;
    controller.abort();
    if (!playing) clearAudio(a);
    hooks.startNow(queue, index, options, { ...source, url: chosen }, playing ? a : undefined);
  }

  function fail(message: string, notFound = false) {
    if (signal.aborted) return;
    if (options.claim) rt.failedManualEntries.add(options.claim.key);
    if (notFound) {
      markTrackAvailability(track.ref, true);
      if (source.ref !== track.ref) markTrackAvailability(source.ref, true);
    }
    cancelPendingPlayback();
    const picker = filePickerTarget(track);
    toast(
      `Не удалось включить «${track.title}»`,
      'error',
      picker ? { label: 'Выбрать файл', run: () => openFindFile({ ...picker, has_file: Boolean(track.file) }) } : undefined,
      false,
      { sub: message !== 'Не удалось воспроизвести' ? message : undefined },
    );
    if (getListenState().phase === 'ended' || (notFound && (options.dir === 'next' || options.auto))) {
      because('opening-failed');
      hooks.advance(true, false);
    } else if (notFound && options.dir === 'prev') {
      because('opening-failed');
      hooks.stepPrev();
    }
  }

  async function mediaError() {
    if (signal.aborted || failing) return;
    failing = true;
    try {
      if (!source.info) await api.listen(source.ref, signal);
      if (signal.aborted) return;
      const fallback = aacFallback(a);
      if (fallback) {
        a.src = fallback;
        requestPlay();
        return;
      }
      fail('Не удалось воспроизвести');
    } catch (e) {
      if (signal.aborted) return;
      if (e instanceof ApiError && e.status === 500 && !retriedServer) {
        retriedServer = true;
        a.load();
        requestPlay();
      } else fail(errorMessage(e), e instanceof ApiError && e.status === 404);
    } finally {
      failing = false;
    }
  }

  function ready() {
    if (a.readyState < HTMLMediaElement.HAVE_FUTURE_DATA) return;
    if (preloading) promote(false);
    else if (started && !a.paused) promote(true);
  }

  function requestPlay() {
    if (preloading) { a.load(); return; }
    started = false;
    void a.play().catch((e: unknown) => {
      if (signal.aborted || isAbort(e)) return;
      if ((e as Error)?.name === 'NotAllowedError') {
        preloading = true;
        if (a.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) ready();
        else a.load();
      } else void mediaError();
    });
  }

  a.addEventListener('loadedmetadata', () => {
    const position = typeof options.position === 'function' ? options.position() : options.position ?? 0;
    if (position > 0) a.currentTime = Number.isFinite(a.duration) ? Math.min(position, Math.max(0, a.duration - 0.1)) : position;
  }, { signal });
  a.addEventListener('playing', () => { started = true; ready(); }, { signal });
  a.addEventListener('canplay', ready, { signal });
  a.addEventListener('seeked', ready, { signal });
  a.addEventListener('error', () => void mediaError(), { signal });
  a.muted = true;
  a.src = source.url;
  rt.srcSetAt = performance.now();
  if (rt.transition && rt.transition.ref === track.ref && rt.transition.uiRespondedAt === null) {
    rt.transition.uiRespondedAt = performance.now();
    rt.lastTransitionMetrics = {
      ref: track.ref,
      cause: rt.transition.cause,
      mode: rt.transition.mode,
      uiMs: +(rt.transition.uiRespondedAt - rt.transition.requestedAt).toFixed(2),
      audioMs: null,
    };
  }
  requestPlay();
}
