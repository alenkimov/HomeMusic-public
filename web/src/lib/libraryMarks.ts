import type { Schemas } from '../api/types.ts';

export type LibraryMark = Schemas['LibraryMarkOut'];
export type MarkChange = Schemas['LibraryMarkIn'];
export type MarkTarget = Pick<LibraryMark, 'path' | 'title' | 'kind'> & Partial<Pick<LibraryMark, 'cover' | 'artist'>>;

export const PIN_LIMIT = 100;

export function applyMark(rows: LibraryMark[], change: MarkChange): LibraryMark[] {
  const { path, title, action, enabled } = change;
  const old = rows.find((item) => item.path === path);
  const pinned = action === 'pin' ? enabled : !!old?.pinned;
  const liked = action === 'like' ? enabled : !!old?.liked;
  const rest = rows.filter((item) => item.path !== path);
  if (!pinned && !liked) return rest;
  const item: LibraryMark = {
    path, title, pinned, liked, artist: change.artist ?? '', cover: change.cover ?? null,
    kind: /^\/(lib\/)?album\//.test(path) ? 'album' : 'playlist',
  };
  if (pinned && !old?.pinned) return [item, ...rest];
  if (!old) return [...rest, item];
  return rows.map((row) => row === old ? item : row);
}
