import { describe, expect, it } from 'vitest';
import { activeLine, breakAt, type LyricsLine } from '../lib/lyrics';

const sample: LyricsLine[] = [
  { t: 10_000, end: 13_000, text: 'First line', words: null, opposite: false, bg: null },
  { t: 14_000, end: 17_000, text: 'Second line', words: null, opposite: true, bg: null },
  { t: 30_000, end: 33_000, text: 'After instrumental', words: null, opposite: false, bg: null },
];

describe('lyrics timing helpers', () => {
  it('finds the active line with binary search', () => {
    expect(activeLine(sample, 0)).toBe(-1);
    expect(activeLine(sample, 9_999)).toBe(-1);
    expect(activeLine(sample, 10_000)).toBe(0);
    expect(activeLine(sample, 13_999)).toBe(0);
    expect(activeLine(sample, 14_000)).toBe(1);
    expect(activeLine(sample, 30_000)).toBe(2);
    expect(activeLine(sample, 90_000)).toBe(2);
  });

  it('detects long intros and instrumental breaks', () => {
    expect(breakAt(sample, -1, 2_000)).toEqual({ left: 8_000, total: 10_000 });
    expect(breakAt(sample, 0, 13_500)).toBeNull();
    expect(breakAt(sample, 1, 16_000)).toBeNull();
    expect(breakAt(sample, 1, 18_000)).toEqual({ left: 12_000, total: 13_000 });
    expect(breakAt(sample, 2, 35_000)).toBeNull();
  });
});
