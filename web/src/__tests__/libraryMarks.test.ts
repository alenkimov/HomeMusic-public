import { describe, expect, it } from 'vitest';
import { applyMark, type LibraryMark } from '../lib/libraryMarks';
import { moveRows, stepRows } from '../lib/playlistOrder';

describe('library ordering', () => {
  const change = (path: string) => ({ path, title: path, action: 'pin' as const, enabled: true });
  const a = '/album/a', b = '/album/b', mix = '/mix';
  const pinned = [a, mix, b].reduce<LibraryMark[]>((rows, path) => applyMark(rows, change(path)), []);
  it('orders only the pins of the specified kind', () => {
    const rows = applyMark(pinned, { kind: 'album', previous: [b, a], paths: [a, b] });
    expect(rows.map((r) => r.path)).toEqual([a, b, mix]);
    expect(pinned.map((r) => r.path)).toEqual([b, mix, a]);
  });
  it('keeps likes independent of pins and removes the last mark', () => {
    const rows = applyMark(pinned, { ...change(mix), action: 'like' });
    const removed = applyMark(rows, { ...change(mix), enabled: false });
    expect(removed.find((r) => r.path === mix)).toMatchObject({ liked: true, pinned: false });
    expect(applyMark(removed, { ...change(mix), action: 'like', enabled: false })).toHaveLength(2);
  });
  it('never loses a pin if a stale order is replayed', () => {
    for (const paths of [[a, a], [a, mix], [a]]) {
      expect(applyMark(pinned, { kind: 'album', previous: [b, a], paths })).toBe(pinned);
    }
  });
  it('moves a selection together while retaining its internal order', () => {
    const tracks = [1, 2, 3, 4, 5];
    const picked = new Set([4, 2]);
    expect(moveRows(tracks, picked, 5)).toEqual([1, 3, 5, 2, 4]);
    expect(moveRows(tracks, picked, 0)).toEqual([2, 4, 1, 3, 5]);
    expect(stepRows(tracks, picked, 1)).toEqual([1, 3, 2, 5, 4]);
    expect(stepRows(tracks, picked, -1)).toEqual([2, 1, 4, 3, 5]);
  });
});
