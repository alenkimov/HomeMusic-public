import { isAudioGraphAttached, readAudioGraphRms } from './audioGraph';
import { hasFinePointer } from './desktop';

/** Smoothed-loudness source for the «Моя волна» glow (`components/WaveGlow.tsx`): an
 * `AnalyserNode` on the page player's audio elements (`createMediaElementSource`). Once connected, the sound of an element
 * goes only through the AudioContext, so this is careful:
 *  - only on a computer (`isDesktop()`): nothing else ever touches the `<audio>` there,
 *  - the element is connected only while it is playing and the context is already `running` (a suspended context
 *    would make it silent) and plays from the same origin (a cross-origin source without CORS would be muted),
 *  - the context is resumed again on every `play` and when the browser suspends it,
 *  - `localStorage['hm-wave-audio'] = '0'` switches it off.
 * Without it the glow has no loudness input at all (a still, calm shape) — nothing else depends on it. */

const FLAG = 'hm-wave-audio';

export function loudnessEnabled(): boolean {
  if (!hasFinePointer() || typeof AudioContext === 'undefined') return false;
  try {
    if (localStorage.getItem(FLAG) === '0') return false;
  } catch { /* storage unavailable: the default below */ }
  return true;
}

let ctx: AudioContext | null = null;
let analyser: AnalyserNode | null = null;
const sources = new WeakSet<HTMLAudioElement>();
let connecting = false;
let buf: Float32Array<ArrayBuffer> | null = null;

/** Connects the analyser to `a` (once). Safe to call on every `playing`; does nothing when it isn't safe. */
export async function attachLoudness(a: HTMLAudioElement): Promise<void> {
  if (isAudioGraphAttached(a) || readAudioGraphRms() !== null) return;
  if (sources.has(a) || connecting || !loudnessEnabled() || a.paused || !a.src) return;
  try {
    if (new URL(a.src, location.href).origin !== location.origin) return;
  } catch { return; }
  connecting = true;
  try {
    const c = ctx ?? new AudioContext();
    if (c.state !== 'running') await c.resume().catch((e) => console.debug('audio context resume failed', e));
    // Still not running (no user gesture yet): connecting would silence the player, so leave it as it is.
    if (c.state !== 'running' || a.paused) {
      if (!ctx) void c.close().catch((e) => console.debug('audio context close failed', e));
      return;
    }
    const wake = () => { if (c.state !== 'running') void c.resume().catch((e) => console.debug('audio context resume failed', e)); };
    if (!analyser) {
      analyser = c.createAnalyser();
      analyser.fftSize = 1024;
      analyser.smoothingTimeConstant = 0;
      analyser.connect(c.destination);
      buf = new Float32Array(new ArrayBuffer(analyser.fftSize * 4));
      ctx = c;
      c.addEventListener('statechange', wake);
    }
    c.createMediaElementSource(a).connect(analyser);
    sources.add(a);
    a.addEventListener('play', wake);
    a.addEventListener('playing', wake);
  } catch (e) {
    console.warn('Wave loudness is unavailable', e);
  } finally {
    connecting = false;
  }
}

/** Instantaneous RMS of what plays, 0..1 (0 when not connected). The caller smooths it. */
export function readRms(): number {
  const shared = readAudioGraphRms();
  if (shared !== null) return shared;
  if (!analyser || !buf || ctx?.state !== 'running') return 0;
  analyser.getFloatTimeDomainData(buf);
  let sum = 0;
  for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
  return Math.min(1, Math.sqrt(sum / buf.length) * 3.2);
}
