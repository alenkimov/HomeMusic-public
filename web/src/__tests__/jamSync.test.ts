import { describe, expect, it } from 'vitest';
import { computeJamSyncAction } from '../lib/jamMath';

describe('Group Jam drift synchronization math', () => {
  it('holds playbackRate=1 within ±120ms tolerance', () => {
    expect(computeJamSyncAction(10_000, 10_000)).toEqual({ kind: 'ok', playbackRate: 1 });
    expect(computeJamSyncAction(10_100, 10_000)).toEqual({ kind: 'ok', playbackRate: 1 });
    expect(computeJamSyncAction(9_900, 10_000)).toEqual({ kind: 'ok', playbackRate: 1 });
  });

  it('uses smooth playbackRate (0.98..1.02) for moderate drift', () => {
    const behind = computeJamSyncAction(10_400, 10_000);
    expect(behind.kind).toBe('rate');
    expect(behind.playbackRate).toBeGreaterThan(1);
    expect(behind.playbackRate).toBeLessThanOrEqual(1.02);

    const ahead = computeJamSyncAction(9_400, 10_000);
    expect(ahead.kind).toBe('rate');
    expect(ahead.playbackRate).toBeLessThan(1);
    expect(ahead.playbackRate).toBeGreaterThanOrEqual(0.98);
  });

  it('hard-seeks only when drift exceeds 1500ms', () => {
    const big = computeJamSyncAction(35_000, 30_000);
    expect(big.kind).toBe('seek');
    expect(big.playbackRate).toBe(1);
    expect(big.seekToSec).toBe(35);
  });
});
