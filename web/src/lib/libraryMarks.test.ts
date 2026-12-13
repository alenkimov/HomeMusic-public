import { describe, expect, it } from 'vitest';
import { applyMark, type MarkChange } from './libraryMarks';

const pin: MarkChange = { path: '/playlist/7', title: 'В дорогу', action: 'pin', enabled: true };
const like: MarkChange = { ...pin, action: 'like' };

describe('library shortcuts', () => {
  it('keeps likes independent of pins and drops only empty entries', () => {
    const both = [pin, like].reduce(applyMark, []);
    const liked = applyMark(both, { ...pin, enabled: false });
    expect(liked).toMatchObject([{ liked: true, pinned: false }]);
    expect(applyMark(both, { ...like, enabled: false })).toMatchObject([{ liked: false, pinned: true }]);
    expect(applyMark(liked, { ...like, enabled: false })).toEqual([]);
    expect(both).toMatchObject([{ liked: true, pinned: true }]);
  });

  it('replays pending switches without duplicating or moving an existing pin', () => {
    const next = { ...pin, path: '/spotify/playlist/jazz' };
    const rows = [like, pin, next, pin, like].reduce(applyMark, []);
    expect(rows.map((row) => row.path)).toEqual([next.path, pin.path]);
  });

  it.each(['/lib/album/abc', '/album/42'])('counts %s as an album', (path) => {
    expect(applyMark([], { ...pin, path })).toMatchObject([{ kind: 'album', pinned: true }]);
  });
});
