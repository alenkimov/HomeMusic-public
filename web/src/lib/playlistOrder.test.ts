import { expect, it } from 'vitest';
import { selectRange, edgeSpeed, recordOrder, moveRows, stepRows } from './playlistOrder';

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

it('selects in current list order even when extending upwards', () => {
  expect([...selectRange(rows, 4, 2)]).toEqual([2, 3, 4]);
  expect([...selectRange(rows, 9, 3)]).toEqual([3]);
});

it('keeps redo after a no-op, discards it on a new branch and bounds history', () => {
  const branch = [rows, [2, 1, 3, 4, 5]];
  expect(recordOrder(branch, 0, rows).history).toBe(branch);
  expect(recordOrder(branch, 0, [5]).history).toEqual([rows, [5]]);
  const many = Array.from({ length: 40 }, (_, i) => [i]);
  expect(recordOrder(many, 39, [40])).toEqual({ history: [...many.slice(10), [40]], cursor: 30 });
});

it('only scrolls at the edges and caps the speed outside the pane', () => {
  expect(edgeSpeed(200, 80, 320)).toBe(0);
  expect(edgeSpeed(96, 80, 320)).toBe(-edgeSpeed(304, 80, 320));
  expect(edgeSpeed(0, 80, 320)).toBe(-1);
  expect(edgeSpeed(400, 80, 320)).toBe(1);
});
