import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  starred: vi.fn(),
  star: vi.fn(),
  download: vi.fn(),
  typedFavoritesSupported: vi.fn(async () => true),
}));

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, msg: string) {
      super(msg);
      this.status = status;
    }
  },
  api: {
    starred: mocks.starred,
    star: mocks.star,
    download: mocks.download,
  },
}));

vi.mock('../lib/capabilities', () => ({
  typedFavoritesSupported: mocks.typedFavoritesSupported,
}));

vi.mock('../lib/queryClient', () => ({
  invalidateFavorite: vi.fn(),
  onFavoriteChanged: vi.fn(),
}));

vi.mock('../lib/lastStore', () => ({
  readLast: vi.fn(async () => null),
  writeLast: vi.fn(async () => undefined),
}));

vi.mock('../lib/events', () => ({
  hubEvents: { on: vi.fn(() => () => {}) },
}));

vi.mock('../lib/listen', () => ({
  markQueued: vi.fn(),
}));

vi.mock('../lib/plays', () => ({
  newEventId: () => 'ev-1',
  playEvent: vi.fn(),
  routeContext: () => 'test',
}));

vi.mock('../lib/ui', () => ({
  toast: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock('../lib/outbox', () => ({
  keep: vi.fn(() => false),
  onDropped: vi.fn(),
  onSettled: vi.fn(),
  waiting: vi.fn(() => []),
  waits: vi.fn(() => false),
}));

import { isLiked, linkAlbumAlias, resetStars, setStarsAccount, toggleLike } from '../lib/stars';

describe('album favorite alias linking and unliking', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    (globalThis as unknown as { window: unknown }).window = {
      setTimeout: globalThis.setTimeout,
      clearTimeout: globalThis.clearTimeout,
    };
    resetStars();
  });

  it('links a Navidrome-starred album to its canonical release_id so AlbumPage sees it liked and unliking sends nd_album_id', async () => {
    mocks.starred.mockResolvedValueOnce({
      song_ids: [],
      album_ids: ['nd-voodoo'],
      artist_ids: [],
      refs: [],
      subjects: [
        {
          target_type: 'album',
          key: 'nd:nd-voodoo',
          ref: null,
          nd_id: 'nd-voodoo',
          liked: true,
          aliases: ['nd:nd-voodoo'],
          provenance: 'import',
          target_data: { title: 'VOODOO CHILD', artist: 'GONE.Fludd' },
        },
      ],
    });
    mocks.star.mockResolvedValueOnce({ ok: true, event_ids: ['ev-unlike'] });
    mocks.starred.mockResolvedValueOnce({
      song_ids: [],
      album_ids: [],
      artist_ids: [],
      refs: [],
      subjects: [
        {
          target_type: 'album',
          key: 'ref:456',
          ref: '456',
          nd_id: 'nd-voodoo',
          liked: false,
          aliases: ['nd:nd-voodoo', 'ref:456'],
          provenance: 'own',
          target_data: { title: 'VOODOO CHILD', artist: 'GONE.Fludd' },
        },
      ],
    });

    setStarsAccount(7);
    await new Promise((r) => setTimeout(r, 10));

    // Before NdAlbumPage links alias, only nd:nd-voodoo is liked
    expect(isLiked({ targetType: 'album', ndId: 'nd-voodoo' })).toBe(true);
    expect(isLiked({ targetType: 'album', ref: '456' })).toBe(false);

    // NdAlbumPage learns release_id=456 for nd-voodoo
    linkAlbumAlias('nd-voodoo', 456);
    expect(isLiked({ targetType: 'album', ref: '456' })).toBe(true);

    // Unliking from AlbumPage (which only passes ref: '456') must also send nd_album_id: 'nd-voodoo'
    await toggleLike({ targetType: 'album', ref: '456', data: { title: 'VOODOO CHILD' } });

    expect(mocks.star).toHaveBeenCalledTimes(1);
    const body = mocks.star.mock.calls[0][0];
    expect(body.unstar).toBe(true);
    expect(body.targets[0]).toMatchObject({
      target_type: 'album',
      ref: '456',
      nd_album_id: 'nd-voodoo',
    });
    expect(isLiked({ targetType: 'album', ref: '456' })).toBe(false);
    expect(isLiked({ targetType: 'album', ndId: 'nd-voodoo' })).toBe(false);
  });
});
