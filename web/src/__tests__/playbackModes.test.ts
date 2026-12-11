import { describe, expect, it } from 'vitest';
import { getListenState, rt, setState } from '../lib/listenState';
import { mergeUpcomingShuffled } from '../lib/listenQueue';
import type { ListenTrack } from '../lib/listenTrack';
import { clampShuffleMode, listPolicy, nextShuffleMode } from '../lib/playbackModes';
import { routeListId } from '../lib/plays';

const mk = (ref: string): ListenTrack => ({ ref, title: ref, artist: 'Artist', nd_song_id: null });

describe('listPolicy, nextShuffleMode, and routeListId', () => {
  it('locks shuffle off on Daily Mix, Weekly Discoveries, and Wave', () => {
    for (const [listId, context] of [
      ['for-you:mix', 'mix:12'],
      ['for-you:weekly', 'discoveries'],
      [null, 'mix:99'],
      [null, 'discoveries'],
      [null, 'wave:session-1'],
    ] as const) {
      const p = listPolicy(listId, context);
      expect(p).toEqual({ allowShuffle: false, allowSmart: false, persistShuffle: false });
      expect(clampShuffleMode('on', p)).toBe('off');
      expect(clampShuffleMode('smart', p)).toBe('off');
    }
  });

  it('enables persistent shuffle + smart on playlists and liked, and persistent shuffle (no smart) on albums, artists, selections, and stat tops', () => {
    expect(listPolicy('playlist:japan', 'playlist')).toEqual({ allowShuffle: true, allowSmart: true, persistShuffle: true });
    expect(listPolicy('liked', 'liked')).toEqual({ allowShuffle: true, allowSmart: true, persistShuffle: true });

    for (const [listId, context] of [
      ['album:42', 'album'],
      ['nd-album:7', 'album'],
      ['artist:9', 'artist'],
      ['nd-artist:3', 'artist'],
      ['selection:5', 'selection'],
      ['for-you:top-month', 'auto'],
      ['for-you:forgotten', 'auto'],
    ] as const) {
      const p = listPolicy(listId, context);
      expect(p).toEqual({ allowShuffle: true, allowSmart: false, persistShuffle: true });
      expect(clampShuffleMode('smart', p)).toBe('on');
    }

    expect(listPolicy(null, 'search')).toEqual({ allowShuffle: true, allowSmart: false, persistShuffle: false });
  });

  it('cycles shuffle modes cleanly', () => {
    expect(nextShuffleMode('off', true)).toBe('on');
    expect(nextShuffleMode('on', true)).toBe('smart');
    expect(nextShuffleMode('smart', true)).toBe('off');

    expect(nextShuffleMode('off', false)).toBe('on');
    expect(nextShuffleMode('on', false)).toBe('off');
  });

  it('derives canonical listId from routes', () => {
    expect(routeListId('/playlist/japan')).toBe('playlist:japan');
    expect(routeListId('/liked')).toBe('liked');
    expect(routeListId('/liked/artist/7')).toBe('liked:artist:7');
    expect(routeListId('/album/42')).toBe('album:42');
    expect(routeListId('/lib/album/3')).toBe('nd-album:3');
    expect(routeListId('/artist/7')).toBe('artist:7');
    expect(routeListId('/lib/artist/9')).toBe('nd-artist:9');
    expect(routeListId('/selection/5')).toBe('selection:5');
    expect(routeListId('/selection/library')).toBeNull();
    expect(routeListId('/mix')).toBe('for-you:mix');
    expect(routeListId('/mix/123')).toBe('for-you:mix');
    expect(routeListId('/discoveries')).toBe('for-you:weekly');
    expect(routeListId('/auto/top-month')).toBe('for-you:top-month');
    expect(routeListId('/search')).toBeNull();
  });
});

describe('mergeUpcomingShuffled', () => {
  it('merges new artist discography tracks into upcoming queue without duplicating or disrupting playback', () => {
    const t1 = mk('sp:1');
    const t2 = mk('sp:2');
    const t3 = mk('sp:3');
    const t4 = mk('sp:4');
    const prevPersist = rt.persistListening;
    const prevPrefetch = rt.prefetchNext;
    rt.persistListening = () => {};
    rt.prefetchNext = () => {};
    try {
      setState({
        track: t1,
        queue: [t1, t2],
        index: 0,
        listId: 'artist:7',
        context: 'artist',
        shuffle: true,
        phase: 'playing',
      });

      mergeUpcomingShuffled([t1, t2, t3, t4], 'artist:7');
      const s = getListenState();
      expect(s.queue[0]).toBe(t1);
      expect(s.index).toBe(0);
      expect(s.queue.map((t) => t.ref).sort()).toEqual(['sp:1', 'sp:2', 'sp:3', 'sp:4']);

      // Ignores stale merge for a different listId
      const t5 = mk('sp:5');
      mergeUpcomingShuffled([t5], 'artist:999');
      expect(getListenState().queue.map((t) => t.ref)).not.toContain('sp:5');
    } finally {
      setState({ track: null, queue: [], index: 0, listId: null, context: 'other', shuffle: false, phase: 'paused' });
      rt.persistListening = prevPersist;
      rt.prefetchNext = prevPrefetch;
    }
  });
});
