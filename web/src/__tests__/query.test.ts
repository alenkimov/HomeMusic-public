import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  cancelQuietTimer,
  coalesceInvalidate,
  getSnapshot,
  invalidateFavorite,
  invalidateForYou,
  invalidateHttpPrefix,
  invalidateQuietly,
  invalidateSelections,
  invalidateTelegramLink,
  invalidateTrackEdited,
  onFavoriteChanged,
  onTrackEdited,
  queryClient,
  rememberSnapshot,
  resetQueryCache,
  setQueryAccount,
  snapshotStorageKey,
} from '../lib/queryClient';
import { setApiAccount } from '../api/http';
import { qk } from '../lib/queryKeys';

describe('queryClient cache & invalidation', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    setQueryAccount(1);
    resetQueryCache();
  });

  afterEach(() => {
    resetQueryCache();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('invalidates targeted domains without touching unrelated queries', () => {
    queryClient.setQueryData(qk.library.liked(), { songs: [] });
    queryClient.setQueryData(qk.library.liked(42), { songs: [] });
    queryClient.setQueryData(qk.library.likedSummary(42), { count: 2, songs: [] });
    expect(queryClient.getQueryData(qk.library.liked(42))).not.toEqual(queryClient.getQueryData(qk.library.likedSummary(42)));
    queryClient.setQueryData(qk.library.selections(), []);
    queryClient.setQueryData(qk.forYou.list(), []);
    queryClient.setQueryData(qk.system.telegram(), { configured: true, ready: false });
    queryClient.setQueryData(qk.system.telegramLink(), { configured: true, ready: false, start_url: 'https://t.me/bot' });
    queryClient.setQueryData(qk.system.backup(), { enabled: false });

    invalidateSelections();
    expect(queryClient.getQueryState(qk.library.selections())?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(qk.system.backup())?.isInvalidated).toBe(false);

    invalidateForYou();
    expect(queryClient.getQueryState(qk.forYou.list())?.isInvalidated).toBe(true);

    invalidateTelegramLink();
    expect(queryClient.getQueryState(qk.system.telegram())?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(qk.system.telegramLink())?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(qk.system.backup())?.isInvalidated).toBe(false);

    invalidateFavorite({ ref: 'dz:1', star: true });
    expect(queryClient.getQueryState(qk.library.liked())?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(qk.library.liked(42))?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(qk.library.likedSummary(42))?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(qk.system.backup())?.isInvalidated).toBe(false);
  });

  it('notifies subscribers on track edit and favorite changes and cleans up on unsubscribe', () => {
    const edited = vi.fn();
    const fav = vi.fn();
    const offEdit = onTrackEdited(edited);
    const offFav = onFavoriteChanged(fav);

    invalidateTrackEdited();
    invalidateFavorite({ ref: 'dz:99', star: true });
    expect(edited).toHaveBeenCalledTimes(1);
    expect(fav).toHaveBeenCalledWith({ ref: 'dz:99', star: true });

    offEdit();
    offFav();
    invalidateTrackEdited();
    invalidateFavorite({ ref: 'dz:99', star: false });
    expect(edited).toHaveBeenCalledTimes(1);
    expect(fav).toHaveBeenCalledTimes(1);
  });

  it('coalesces rapid SSE invalidation bursts into a single invalidation per window', () => {
    const spy = vi.spyOn(queryClient, 'invalidateQueries');
    coalesceInvalidate('library', qk.library.all, 2000);
    coalesceInvalidate('library', qk.library.all, 2000);
    coalesceInvalidate('library', qk.library.all, 2000);

    expect(spy).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1999);
    expect(spy).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy).toHaveBeenCalledWith({ queryKey: qk.library.all });
  });

  it('throttles quiet invalidations and cancels pending timers', () => {
    const spy = vi.spyOn(queryClient, 'invalidateQueries');
    const key = qk.library.playlists();

    invalidateQuietly(key, 3000);
    expect(spy).toHaveBeenCalledTimes(1);

    invalidateQuietly(key, 3000);
    invalidateQuietly(key, 3000);
    expect(spy).toHaveBeenCalledTimes(1);

    cancelQuietTimer(key);
    vi.advanceTimersByTime(5000);
    expect(spy).toHaveBeenCalledTimes(1);

    invalidateQuietly(key, 3000);
    expect(spy).toHaveBeenCalledTimes(2);
  });

  it('removes HTTP cache entries by prefix and resets cache + snapshots on account switch', () => {
    queryClient.setQueryData(qk.http('/api/catalog/album/1'), { id: 1 });
    queryClient.setQueryData(qk.http('/api/stats/counts'), { total: 5 });
    rememberSnapshot('liked', { songs: [{ id: '1' }] });

    invalidateHttpPrefix('/api/catalog/album/');
    expect(queryClient.getQueryData(qk.http('/api/catalog/album/1'))).toBeUndefined();
    expect(queryClient.getQueryData(qk.http('/api/stats/counts'))).toEqual({ total: 5 });
    expect(getSnapshot('liked')).toEqual({ songs: [{ id: '1' }] });

    resetQueryCache();
    expect(queryClient.getQueryData(qk.http('/api/stats/counts'))).toBeUndefined();
    expect(getSnapshot('liked')).toBeUndefined();
  });

  it('stores core library snapshots under sticky keys and preserves them on initial account binding', () => {
    setApiAccount(null);
    setQueryAccount(1);
    expect(snapshotStorageKey('playlists')).toBe('sticky:1:playlists');
    expect(snapshotStorageKey('liked')).toBe('sticky:1:liked');
    expect(snapshotStorageKey('selections')).toBe('sticky:1:selections');
    expect(snapshotStorageKey('artist-card:foo')).toBe('1:artist-card:foo');

    rememberSnapshot('playlists', [{ id: '1', name: 'Rock' }]);
    // Cold-start binding (null -> 1) must not wipe cached snapshots.
    setApiAccount(1);
    expect(getSnapshot('playlists')).toEqual([{ id: '1', name: 'Rock' }]);

    // Switching accounts (1 -> 2) wipes snapshots.
    setApiAccount(2);
    expect(getSnapshot('playlists')).toBeUndefined();
    setApiAccount(null);
  });
});
