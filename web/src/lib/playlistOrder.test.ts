import { expect, it } from 'vitest';
import { moveRows, stepRows } from './playlistOrder';

const rows = [1, 2, 3, 4, 5];
const ids = (picked: number[], gap: number) => moveRows(rows, new Set(picked), gap);

it('moves to either end, including after the last row', () => {
  expect(ids([2], 5)).toEqual([1, 3, 4, 5, 2]);
  expect(ids([4], 0)).toEqual([4, 1, 2, 3, 5]);
});
it('keeps playlist order across disjoint selections and leaves the input intact', () => {
  expect(ids([5, 2], 3)).toEqual([1, 3, 2, 5, 4]);
  expect(ids([], 0)).toEqual([1, 2, 3, 4, 5]);
});
it('preserves identity when dropped inside a contiguous group', () => {
  expect(moveRows(rows, new Set([2, 3]), 2)).toBe(rows);
});

it('moves each run by one and respects both boundaries', () => {
  expect(stepRows(rows, new Set([1, 3, 4]), -1)).toEqual([1, 3, 4, 2, 5]);
  expect(stepRows(rows, new Set([2, 3, 5]), 1)).toEqual([1, 4, 2, 3, 5]);
  expect(stepRows(rows, new Set([1, 2]), -1)).toBe(rows);
  expect(stepRows(rows, new Set(rows), 1)).toBe(rows);
  expect(rows).toEqual([1, 2, 3, 4, 5]);
});
