import { IOS } from './listenState';
import { computeLoudnessGain, getPlaybackSettings } from './playbackSettings';

declare global {
  interface Window {
    webkitAudioContext?: typeof AudioContext;
  }
}

/** Standard 10-band ISO graphic equalizer center frequencies (Hz). */
export const EQ_FREQUENCIES = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000] as const;

interface DeckNodes {
  source: MediaElementAudioSourceNode;
  gain: GainNode;
}

interface EqParams {
  enabled: boolean;
  gainsDb: number[];
  preampDb: number;
}

let ctx: AudioContext | null = null;
let eqInput: GainNode | null = null;
let preampNode: GainNode | null = null;
let filters: BiquadFilterNode[] = [];
let limiter: DynamicsCompressorNode | null = null;
let analyser: AnalyserNode | null = null;
let analyserBuf: Float32Array<ArrayBuffer> | null = null;
let freqBuf: Uint8Array<ArrayBuffer> | null = null;
let midScratch: Uint8Array<ArrayBuffer> | null = null;
const decks = new WeakMap<HTMLAudioElement, DeckNodes>();
const deckTargets = new WeakMap<HTMLAudioElement, { lufs: number | null; peak: number | null }>();
const fallbackMultipliers = new WeakMap<HTMLAudioElement, number>();

let eqParams: EqParams = {
  enabled: false,
  gainsDb: EQ_FREQUENCIES.map(() => 0),
  preampDb: 0,
};
let suspendTimer: number | undefined;
let onDeckAttached: (() => void) | null = null;

export function setOnAudioGraphDeckAttached(cb: (() => void) | null): void {
  onDeckAttached = cb;
}

function clearSuspendTimer() {
  if (suspendTimer !== undefined && typeof window !== 'undefined') {
    window.clearTimeout(suspendTimer);
    suspendTimer = undefined;
  }
}

function canUseWebAudio(): boolean {
  if (IOS || typeof window === 'undefined') return false;
  return typeof (window.AudioContext || window.webkitAudioContext) === 'function';
}

function isGraphNeeded(): boolean {
  return eqParams.enabled || getPlaybackSettings().normalizeLoudness;
}

function ensureContext(): AudioContext | null {
  if (ctx) return ctx;
  if (!canUseWebAudio()) return null;
  const Ctor = window.AudioContext || window.webkitAudioContext;
  if (!Ctor) return null;
  try {
    const ac = new Ctor();
    const input = ac.createGain();
    const preamp = ac.createGain();
    const bands = EQ_FREQUENCIES.map((freq, idx) => {
      const f = ac.createBiquadFilter();
      f.type = idx === 0 ? 'lowshelf' : idx === EQ_FREQUENCIES.length - 1 ? 'highshelf' : 'peaking';
      f.frequency.value = freq;
      f.Q.value = 1.41;
      f.gain.value = 0;
      return f;
    });
    const comp = ac.createDynamicsCompressor();
    comp.threshold.value = -1.0;
    comp.knee.value = 6.0;
    comp.ratio.value = 12.0;
    comp.attack.value = 0.002;
    comp.release.value = 0.08;

    input.connect(preamp);
    let prev: AudioNode = preamp;
    for (const band of bands) {
      prev.connect(band);
      prev = band;
    }
    prev.connect(comp);
    comp.connect(ac.destination);
    const an = ac.createAnalyser();
    an.fftSize = 1024;
    an.smoothingTimeConstant = 0;
    comp.connect(an);

    ctx = ac;
    eqInput = input;
    preampNode = preamp;
    filters = bands;
    limiter = comp;
    analyser = an;
    analyserBuf = new Float32Array(new ArrayBuffer(an.fftSize * 4));
    freqBuf = new Uint8Array(new ArrayBuffer(an.frequencyBinCount));
    midScratch = new Uint8Array(new ArrayBuffer(an.frequencyBinCount));
    applyEqNodes();
    return ac;
  } catch {
    return null;
  }
}

function applyEqNodes() {
  if (!ctx || !preampNode || !filters.length) return;
  const now = ctx.currentTime;
  const preampGain = eqParams.enabled ? Math.pow(10, Math.max(-12, Math.min(12, eqParams.preampDb)) / 20) : 1;
  preampNode.gain.setTargetAtTime(preampGain, now, 0.02);
  for (let i = 0; i < filters.length; i++) {
    const db = eqParams.enabled ? Math.max(-12, Math.min(12, eqParams.gainsDb[i] ?? 0)) : 0;
    filters[i].gain.setTargetAtTime(db, now, 0.02);
  }
}

function isSameOriginOrBlob(src: string): boolean {
  if (!src || src.startsWith('blob:')) return true;
  if (typeof window === 'undefined') return false;
  try {
    return new URL(src, window.location.href).origin === window.location.origin;
  } catch {
    return false;
  }
}

function attachDeck(audio: HTMLAudioElement): DeckNodes | null {
  const existing = decks.get(audio);
  if (existing) return existing;
  if (audio.src && !isSameOriginOrBlob(audio.src)) return null;
  const ac = ensureContext();
  if (!ac || !eqInput || ac.state !== 'running') return null;
  try {
    const source = ac.createMediaElementSource(audio);
    const gain = ac.createGain();
    source.connect(gain);
    gain.connect(eqInput);
    const nodes = { source, gain };
    decks.set(audio, nodes);
    fallbackMultipliers.set(audio, 1);
    onDeckAttached?.();
    return nodes;
  } catch {
    return null;
  }
}

export function isAudioGraphAttached(audio: HTMLAudioElement | null | undefined): boolean {
  return !!audio && decks.has(audio);
}

/** Volume multiplier used by `applyVolume()` when Web Audio is not attached (e.g. iOS attenuation fallback). */
export function loudnessFallbackMultiplier(audio: HTMLAudioElement | null | undefined): number {
  if (!audio || decks.has(audio)) return 1;
  return fallbackMultipliers.get(audio) ?? 1;
}

/** Ensure Web Audio graph is resumed on user play gestures when active. */
export function resumeAudioGraph(audio?: HTMLAudioElement | null): void {
  clearSuspendTimer();
  if (!isGraphNeeded()) return;
  const ac = ensureContext();
  if (!ac) return;
  if (ac.state === 'running') {
    if (audio) {
      attachDeck(audio);
      const t = deckTargets.get(audio);
      applyDeckLoudness(audio, t?.lufs ?? null, t?.peak ?? null);
    }
    return;
  }
  if (ac.state === 'suspended') {
    const target = audio ?? null;
    void ac.resume().then(() => {
      if (target) refreshAudioGraph([target]);
    }).catch(() => { /* wait for gesture */ });
  }
}

/** Suspend the 10-band EQ + compressor Web Audio thread ~2s after playback pauses to save mobile battery. */
export function suspendAudioGraphSoon(isPlaying: () => boolean): void {
  clearSuspendTimer();
  if (!ctx || typeof window === 'undefined') return;
  suspendTimer = window.setTimeout(() => {
    suspendTimer = undefined;
    if (ctx && ctx.state === 'running' && !isPlaying()) {
      void ctx.suspend().catch(() => { /* ignore */ });
    }
  }, 2000);
}

/** Update per-deck EBU R128 loudness gain (lazily attaching Web Audio only when needed). */
export function applyDeckLoudness(
  audio: HTMLAudioElement | null | undefined,
  loudnessLufs: number | null | undefined,
  samplePeak: number | null | undefined,
): void {
  if (!audio) return;
  deckTargets.set(audio, { lufs: loudnessLufs ?? null, peak: samplePeak ?? null });
  const enabled = getPlaybackSettings().normalizeLoudness;
  const gain = enabled ? computeLoudnessGain(loudnessLufs, samplePeak) : 1;

  if (!isGraphNeeded()) {
    fallbackMultipliers.set(audio, 1);
    const nodes = decks.get(audio);
    if (nodes && ctx) nodes.gain.gain.setTargetAtTime(1, ctx.currentTime, 0.02);
    return;
  }

  const nodes = attachDeck(audio);
  if (nodes && ctx) {
    fallbackMultipliers.set(audio, 1);
    nodes.gain.gain.setTargetAtTime(gain, ctx.currentTime, 0.025);
  } else {
    // Fallback when Web Audio is unavailable (e.g. iOS): attenuate loud tracks cleanly without exceeding 1.0
    fallbackMultipliers.set(audio, Math.min(1, gain));
  }
}

/** Re-apply loudness & EQ state to the active audio decks (called when settings or EQ change). */
export function refreshAudioGraph(activeDecks: readonly (HTMLAudioElement | null | undefined)[]): void {
  if (isGraphNeeded()) {
    clearSuspendTimer();
    for (const d of activeDecks) {
      if (!d) continue;
      attachDeck(d);
    }
    if (ctx && ctx.state === 'suspended') {
      void ctx.resume().catch(() => { /* wait for gesture */ });
    }
  }
  applyEqNodes();
  for (const d of activeDecks) {
    if (!d) continue;
    const t = deckTargets.get(d);
    applyDeckLoudness(d, t?.lufs ?? null, t?.peak ?? null);
  }
}

/** Update 10-band graphic EQ state (used by Phase 3 equalizer store). */
export function setEqGraphParams(
  enabled: boolean,
  gainsDb: readonly number[],
  preampDb: number,
  activeDecks: readonly (HTMLAudioElement | null | undefined)[] = [],
): void {
  eqParams = {
    enabled,
    gainsDb: EQ_FREQUENCIES.map((_, i) => gainsDb[i] ?? 0),
    preampDb,
  };
  refreshAudioGraph(activeDecks);
}

/** Estimated Web Audio processing + output latency (ms) when a deck is routed through the active EQ/loudness graph. */
export function audioGraphLatencyMs(audio: HTMLAudioElement | null | undefined): number {
  if (!ctx || !audio || !decks.has(audio) || ctx.state !== 'running') return 0;
  const out = typeof ctx.outputLatency === 'number' && Number.isFinite(ctx.outputLatency) ? ctx.outputLatency : 0;
  const base = typeof ctx.baseLatency === 'number' && Number.isFinite(ctx.baseLatency) ? ctx.baseLatency : 0;
  return Math.max(0, Math.min(400, (out + base) * 1000));
}

/** Read post-limiter RMS (0..1) from the shared Web Audio graph when active (used by `waveAudio.ts` so `WaveGlow`
 * shares the same `AudioContext` instead of colliding with `createMediaElementSource`). */
export function readAudioGraphRms(): number | null {
  if (!ctx || !analyser || !analyserBuf || ctx.state !== 'running') return null;
  analyser.getFloatTimeDomainData(analyserBuf);
  let sum = 0;
  for (let i = 0; i < analyserBuf.length; i++) sum += analyserBuf[i] * analyserBuf[i];
  return Math.min(1, Math.sqrt(sum / analyserBuf.length) * 3.2);
}

/** Read real-time normalized bass (kick ~35..190 Hz) and mid (vocal/snare ~350..3600 Hz) energy (0..1). */
export function readAudioBeatBands(): { bass: number; mid: number } | null {
  if (!ctx || !analyser || !freqBuf || ctx.state !== 'running') return null;
  analyser.getByteFrequencyData(freqBuf);

  const sampleRate = ctx.sampleRate > 0 ? ctx.sampleRate : 48_000;
  const hzPerBin = sampleRate / analyser.fftSize;

  const bassStart = Math.max(1, Math.floor(35 / hzPerBin));
  const bassEnd = Math.min(freqBuf.length - 1, Math.max(bassStart, Math.round(190 / hzPerBin)));
  let bassPeak = 0;
  let bassSqSum = 0;
  for (let i = bassStart; i <= bassEnd; i++) {
    const v = freqBuf[i] / 255;
    if (v > bassPeak) bassPeak = v;
    bassSqSum += v * v;
  }
  const bassCount = bassEnd - bassStart + 1;
  const bassRms = Math.sqrt(bassSqSum / bassCount);
  const bassRaw = 0.6 * bassPeak + 0.4 * bassRms;
  const bassFloor = 85 / 255;
  const bassClamped = Math.max(0, Math.min(1, (bassRaw - bassFloor) / (1 - bassFloor)));
  const bass = Math.max(0, Math.min(1, Math.pow(bassClamped, 1.35)));

  const midStart = Math.max(bassEnd + 1, Math.ceil(350 / hzPerBin));
  const midEnd = Math.min(freqBuf.length - 1, Math.max(midStart, Math.floor(3600 / hzPerBin)));
  const midCount = midEnd - midStart + 1;
  let midSum = 0;
  for (let i = 0; i < midCount; i++) {
    const byte = freqBuf[midStart + i];
    midSum += byte;
    if (midScratch) midScratch[i] = byte;
  }
  const midAvg = midSum / (midCount * 255);
  let midQ75 = midAvg;
  if (midScratch) {
    const slice = midScratch.subarray(0, midCount);
    slice.sort();
    midQ75 = slice[Math.floor(midCount * 0.75)] / 255;
  }
  const midRaw = 0.55 * midQ75 + 0.45 * midAvg;
  const midFloor = 65 / 255;
  const mid = Math.max(0, Math.min(1, (midRaw - midFloor) / (1 - midFloor)));

  return { bass, mid };
}

/** Expose limiter ref check for diagnostics/tests. */
export function getAudioGraphStatus() {
  return {
    active: ctx !== null,
    state: ctx?.state ?? 'uninitialized',
    eqEnabled: eqParams.enabled,
    hasLimiter: limiter !== null,
  };
}
