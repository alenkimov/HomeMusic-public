import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { setApiAccount } from '../api/http';
import type { TrackOut } from '../api/types';
import { getSavedListSearch, setSavedListSearch } from '../lib/listSearchStore';
import {
  artistRefFromListId,
  baseListId,
  filteredListId,
  getListShuffle,
  isFilteredListId,
  listPolicy,
  resetPlaybackModes,
  setTransientShuffle,
} from '../lib/playbackModes';
import { orderedDisplayedTracks } from '../lib/listOrder';

function makeStorage() {
  const data = new Map<string, string>();
  return {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => { data.set(k, v); },
    removeItem: (k: string) => { data.delete(k); },
    clear: () => { data.clear(); },
  };
}

const mkTrack = (ref: string, title: string): TrackOut => ({
  ref,
  title,
  artist: 'Artist',
  duration_s: 180,
} as TrackOut);

describe('listSearchStore', () => {
  beforeEach(() => {
    vi.stubGlobal('sessionStorage', makeStorage());
    setApiAccount(1);
    setSavedListSearch('/playlist/pl1', '');
    setSavedListSearch('/playlist/pl2', '');
    setSavedListSearch('/liked', '');
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('persists search text per tab/list key and clears when emptied', () => {
    setSavedListSearch('/playlist/pl1', 'radiohead');
    expect(getSavedListSearch('/playlist/pl1')).toBe('radiohead');
    expect(getSavedListSearch('/playlist/pl2')).toBe('');
    expect(getSavedListSearch('/liked')).toBe('');

    setSavedListSearch('/playlist/pl1', '   ');
    expect(getSavedListSearch('/playlist/pl1')).toBe('');
  });

  it('isolates saved searches between accounts', () => {
    setApiAccount(10);
    setSavedListSearch('/playlist/pl1', 'rock');
    expect(getSavedListSearch('/playlist/pl1')).toBe('rock');

    setApiAccount(20);
    expect(getSavedListSearch('/playlist/pl1')).toBe('');
    setSavedListSearch('/playlist/pl1', 'jazz');

    setApiAccount(10);
    expect(getSavedListSearch('/playlist/pl1')).toBe('rock');
  });
});

describe('filtered playback policy', () => {
  beforeEach(() => {
    resetPlaybackModes();
  });

  it('disables smart shuffle, persistence, and artist expansion for :filtered lists while keeping fixed-order locks', () => {
    const f = filteredListId('playlist:42');
    expect(f).toBe('playlist:42:filtered');
    expect(isFilteredListId(f)).toBe(true);
    expect(baseListId(f)).toBe('playlist:42');

    expect(listPolicy(f, 'playlist')).toEqual({
      allowShuffle: true,
      allowSmart: false,
      persistShuffle: false,
    });
    expect(listPolicy(filteredListId('liked'), 'liked')).toEqual({
      allowShuffle: true,
      allowSmart: false,
      persistShuffle: false,
    });
    expect(listPolicy(filteredListId('for-you:mix'), 'mix')).toEqual({
      allowShuffle: false,
      allowSmart: false,
      persistShuffle: false,
    });
    expect(artistRefFromListId('artist:7')).toBe('7');
    expect(artistRefFromListId(filteredListId('artist:7'))).toBeNull();
  });

  it('stores transient shuffle on filtered lists without mutating the base playlist', () => {
    const base = 'playlist:99';
    const filtered = filteredListId(base)!;
    expect(getListShuffle(base, 'playlist')).toBe('off');
    expect(getListShuffle(filtered, 'playlist')).toBe('off');

    setTransientShuffle(filtered, 'on');
    expect(getListShuffle(filtered, 'playlist')).toBe('on');
    expect(getListShuffle(base, 'playlist')).toBe('off');

    // Smart mode is clamped to plain shuffle on filtered views
    setTransientShuffle(filtered, 'smart');
    expect(getListShuffle(filtered, 'playlist')).toBe('on');
  });
});

describe('orderedDisplayedTracks', () => {
  it('keeps ranked search order for primary hits and appends lyrics hits after them', () => {
    const tracks = [
      mkTrack('t0', 'Zebra'),
      mkTrack('t1', 'Alpha'),
      mkTrack('t2', 'Beta'),
      mkTrack('t3', 'Gamma'),
    ];
    const ordered = orderedDisplayedTracks(
      tracks,
      [
        { index: 3, line: 'matched lyric line', ranked: true },
        { index: 0, ranked: true },
        { index: 2, ranked: true },
      ],
      'title',
    );
    expect(ordered.map((t) => t.ref)).toEqual(['t0', 't2', 't3']);
  });
});
