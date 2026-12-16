export interface JamSyncDecision {
  kind: 'ok' | 'rate' | 'seek';
  playbackRate: number;
  seekToSec?: number;
}

/** Pure drift-correction controller for Group Jam guests:
 * - |drift| <= 120ms: leave playbackRate at 1.0
 * - 120ms..1500ms: smoothly catch up using pitch-transparent playbackRate (0.98..1.02)
 * - > 1500ms: hard seek directly to the expected timestamp */
export function computeJamSyncAction(expectedPosMs: number, actualPosMs: number): JamSyncDecision {
  const driftMs = expectedPosMs - actualPosMs;
  const abs = Math.abs(driftMs);
  if (abs <= 120) return { kind: 'ok', playbackRate: 1 };
  if (abs <= 1500) {
    const rate = Math.max(0.98, Math.min(1.02, 1 + driftMs / 4000));
    return { kind: 'rate', playbackRate: Math.round(rate * 1000) / 1000 };
  }
  return { kind: 'seek', playbackRate: 1, seekToSec: Math.max(0, expectedPosMs / 1000) };
}
