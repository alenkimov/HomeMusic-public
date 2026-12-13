import { describe, expect, it } from 'vitest';
import type { ReleasesOut } from '../api/types';
import { applySeen, releaseDay } from './releaseFeed';

const release = {
  album_ref: 'a', title: 'Волны', artist: 'Кино', artist_ref: 'x', record_type: 'album', release_date: '2026-12-13',
  cover_url: null, nb_tracks: null, new: true, tracks: null, unseen_ids: [1, 2],
};
const feed: ReleasesOut = {
  artists: 1, unseen: 2,
  following: [{ ref: 'x', name: 'Кино', new: 2, picture_url: null, like_ref: 'x', nd_id: null, last_release_date: null, last_release_title: null }],
  items: [release, { ...release, album_ref: 'b', unseen_ids: [3] }],
};

describe('release feed', () => {
  it('updates both counters only for the visible album and leaves unrelated rows intact', () => {
    const next = applySeen(feed, new Set([1, 2]));
    expect(next.unseen).toBe(1);
    expect(next.following[0].new).toBe(1);
    expect(next.items[0].new).toBe(false);
    expect(next.items[1]).toBe(feed.items[1]);
    expect(applySeen(next, new Set([1, 2]))).toBe(next);
    expect(feed.items[0].new).toBe(true);
  });

  it('keeps new provider rows that arrived while an acknowledgement was in flight', () => {
    const next = applySeen(feed, new Set([1]));
    expect(next.items[0].unseen_ids).toEqual([2]);
    expect(next.items[0].new).toBe(true);
    expect(next.unseen).toBe(2);
  });

  it('formats local calendar dates consistently after noon and across a new year', () => {
    const late = new Date(2027, 0, 1, 23, 58);
    expect(releaseDay('2027-01-01', late)).toBe('Сегодня');
    expect(releaseDay('2026-12-31', late)).toBe('Вчера');
    expect(releaseDay('2026-12-30', late)).toBe('2 дня назад');
    expect(releaseDay('2027-01-02', late)).toContain('января');
  });
});
