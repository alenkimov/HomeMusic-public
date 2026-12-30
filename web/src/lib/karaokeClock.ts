import { useEffect, useRef, useState } from 'react';
import { audioGraphLatencyMs } from './audioGraph';
import { rt } from './listenState';
import { extrapolatedMs } from './lyrics';

let lastAudio: HTMLAudioElement | null = null;
let lastMediaTime = -1;
let lastPerfAt = 0;

/** Live playback clock in ms anchored directly to `<audio>.currentTime` inside `requestAnimationFrame`
 * (zero `timeupdate` / React effect lag, with smooth sub-quantum interpolation and Web Audio latency compensation).
 * Falls back to `extrapolatedMs` when no local `<audio>` element is active (Chromecast or headless tests). */
export function livePlaybackMs(clock: { pos: number; at: number }, now: number): number {
  const a = rt.audio;
  if (!a || a.paused || a.ended || !Number.isFinite(a.currentTime)) {
    return extrapolatedMs(clock.pos, clock.at, now);
  }
  const ct = a.currentTime;
  if (a !== lastAudio || Math.abs(ct - lastMediaTime) > 0.0005) {
    lastAudio = a;
    lastMediaTime = ct;
    lastPerfAt = now;
  }
  const rate = Number.isFinite(a.playbackRate) && a.playbackRate > 0 ? a.playbackRate : 1;
  const subQuantumMs = Math.min(45, Math.max(0, now - lastPerfAt)) * rate;
  const latencyMs = audioGraphLatencyMs(a);
  return Math.max(0, ct * 1000 + subQuantumMs - latencyMs);
}

/** Force a fresh server source pick (`?fresh=1`) when retrying a failed `/api/listen/stream` URL. */
export function retryStreamSource(a: Pick<HTMLAudioElement, 'src' | 'getAttribute' | 'load'>): void {
  const src = a.getAttribute('src') || a.src;
  if (src && src.includes('/api/listen/stream') && !/[?&]fresh=1\b/.test(src)) {
    a.src = `${src}${src.includes('?') ? '&' : '?'}fresh=1`;
  } else {
    a.load();
  }
}

export function useKaraokeClock({
  position,
  playing,
  active,
  stepMs = 0,
  liveAudio = false,
  maxDriftMs,
  syncKey,
}: {
  position: number;
  playing: boolean;
  active: boolean;
  stepMs?: number;
  liveAudio?: boolean;
  maxDriftMs?: number;
  syncKey?: string | number | null;
}): number {
  const [ms, setMs] = useState(() => position * 1000);
  const clock = useRef({ pos: position, at: 0 });
  const [prevPosition, setPrevPosition] = useState(position);

  if (prevPosition !== position) {
    setPrevPosition(position);
    setMs(position * 1000);
  }

  useEffect(() => {
    clock.current = { pos: position, at: performance.now() };
  }, [position, playing, syncKey]);

  useEffect(() => {
    if (!active) return;
    let raf = 0;
    let last = 0;
    const tick = (now: number) => {
      if (stepMs <= 0 || now - last >= stepMs) {
        last = now;
        const { pos, at } = clock.current;
        setMs(liveAudio ? livePlaybackMs({ pos, at }, now) : extrapolatedMs(pos, at, now));
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [active, liveAudio, stepMs]);

  const baseMs = position * 1000;
  if (maxDriftMs !== undefined) {
    return active && Math.abs(ms - baseMs) < maxDriftMs ? ms : baseMs;
  }
  return ms;
}
