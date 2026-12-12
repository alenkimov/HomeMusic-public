import { expect, it } from 'vitest';
import { moveTracks } from './playlistOrder';

const rows = [1, 2, 3, 4, 5].map((library_track_id) => ({ library_track_id }));
const ids = (picked: number[], gap: number) => moveTracks(rows, new Set(picked), gap).map((t) => t.library_track_id);

it('moves to either end, including after the last row', () => {
  expect(ids([2], 5)).toEqual([1, 3, 4, 5, 2]);
  expect(ids([4], 0)).toEqual([4, 1, 2, 3, 5]);
});
it('keeps playlist order across disjoint selections and leaves the input intact', () => {
  expect(ids([5, 2], 3)).toEqual([1, 3, 2, 5, 4]);
  expect(ids([], 0)).toEqual([1, 2, 3, 4, 5]);
});
it('preserves identity when dropped inside a contiguous group', () => {
  expect(moveTracks(rows, new Set([2, 3]), 2)).toBe(rows);
});
