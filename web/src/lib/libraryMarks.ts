import type { Schemas } from '../api/types.ts';

export type LibraryMark = Schemas['LibraryMarkOut'];
export type MarkChange = Schemas['LibraryMarkIn'];
export type MarkTarget = Pick<LibraryMark, 'path' | 'title' | 'kind'> & Partial<Pick<LibraryMark, 'cover' | 'artist'>>;

export const PIN_LIMIT = 100;

export type LibraryChange = MarkChange | Schemas['PinOrder'];

export function applyMark(rows: LibraryMark[], change: LibraryChange): LibraryMark[] {
  if ('paths' in change) {
    const group = rows.filter((m) => m.kind === change.kind && m.pinned);
    const pins = new Map(group.map((m) => [m.path, m]));
    if (pins.size !== change.paths.length || new Set(change.paths).size !== pins.size ||
      change.paths.some((path) => !pins.has(path))) return rows;
    return [...change.paths.map((path) => pins.get(path)!), ...rows.filter((m) => !pins.has(m.path))];
  }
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
