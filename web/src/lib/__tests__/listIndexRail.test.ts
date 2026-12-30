import { describe, expect, it } from 'vitest';
import type { TrackOut } from '../../api/types';
import {
  activeBucketIndex,
  alphaBucketKey,
  buildAlphaIndex,
  buildDateIndex,
  buildTrackListIndex,
  sampleRailTicks,
} from '../listIndexRail';

function makeTrack(overrides: Partial<TrackOut> & { id: string }): TrackOut {
  return {
    ref: `nd:${overrides.id}`,
    source: 'nd',
    title: 'Track',
    alternate_titles: [],
    artist: 'Artist',
    artists: [],
    artist_refs: [],
    credits_complete: false,
    artist_ref: null,
    album_ref: null,
    album_title: null,
    album_artist: null,
    duration_s: 180,
    track_no: null,
    disc_no: null,
    isrc: null,
    explicit: null,
    release_date: null,
    cover_url: null,
    cover_small_url: null,
    preview_url: null,
    rank: null,
    spotify_id: null,
    spotify_plays: null,
    corrections: [],
    verified_audio_ref: null,
    album_bonus: false,
    owned: true,
    versions: 0,
    file: null,
    library_track_id: null,
    release_id: null,
    hub_artist_id: null,
    hub_artist_ids: [],
    nd_song_id: overrides.id,
    downloading: false,
    unknown: false,
    unavailable: false,
    added_at: null,
    ...overrides,
  };
}

describe('alphaBucketKey', () => {
  it('normalizes Cyrillic Yo to Ye and preserves other Cyrillic letters including I-kratkoye', () => {
    expect(alphaBucketKey('ёлка')).toBe('Е');
    expect(alphaBucketKey('Ёжик')).toBe('Е');
    expect(alphaBucketKey('Йошкар-Ола')).toBe('Й');
    expect(alphaBucketKey('яблоко')).toBe('Я');
  });

  it('normalizes Latin letters and strips Latin diacritics', () => {
    expect(alphaBucketKey('aurora')).toBe('A');
    expect(alphaBucketKey('Édith')).toBe('E');
    expect(alphaBucketKey('  zebra')).toBe('Z');
  });

  it('groups digits, punctuation, and empty strings into #', () => {
    expect(alphaBucketKey('1984')).toBe('#');
    expect(alphaBucketKey('«Кино»')).toBe('#');
    expect(alphaBucketKey('')).toBe('#');
    expect(alphaBucketKey(null)).toBe('#');
  });
});

describe('buildAlphaIndex', () => {
  it('returns null when fewer than 40 items are present', () => {
    const items = Array.from({ length: 39 }, (_, i) => ({ name: ['Alpha', 'Beta', 'Gamma'][i % 3] }));
    expect(buildAlphaIndex(items, (x) => x.name)).toBeNull();
  });

  it('returns null when fewer than 3 distinct buckets exist', () => {
    const items = Array.from({ length: 50 }, (_, i) => ({ name: i % 2 === 0 ? 'Alpha' : 'Beta' }));
    expect(buildAlphaIndex(items, (x) => x.name)).toBeNull();
  });

  it('preserves appearance order of buckets in pre-sorted mixed Cyrillic/Latin and reversed lists', () => {
    const items = [
      ...Array.from({ length: 10 }, () => ({ name: '99 Problems' })),
      ...Array.from({ length: 15 }, () => ({ name: 'Arctic Monkeys' })),
      ...Array.from({ length: 10 }, () => ({ name: 'Ёлка' })),
      ...Array.from({ length: 10 }, () => ({ name: 'Кино' })),
    ];

    const forward = buildAlphaIndex(items, (x) => x.name);
    expect(forward?.mode).toBe('alpha');
    expect(forward?.buckets).toEqual([
      { key: '#', railLabel: '#', previewLabel: '#', index: 0, count: 10 },
      { key: 'A', railLabel: 'A', previewLabel: 'A', index: 10, count: 15 },
      { key: 'Е', railLabel: 'Е', previewLabel: 'Е', index: 25, count: 10 },
      { key: 'К', railLabel: 'К', previewLabel: 'К', index: 35, count: 10 },
    ]);

    const reversed = buildAlphaIndex([...items].reverse(), (x) => x.name);
    expect(reversed?.buckets.map((b) => [b.key, b.index])).toEqual([
      ['К', 0],
      ['Е', 10],
      ['A', 20],
      ['#', 35],
    ]);
  });
});

describe('buildDateIndex', () => {
  it('uses short Russian month labels on the rail when spanning fewer than 3 distinct years', () => {
    const dates = [
      ...Array.from({ length: 15 }, () => '2026-03-15T12:00:00'),
      ...Array.from({ length: 15 }, () => '2026-02-10T12:00:00'),
      ...Array.from({ length: 15 }, () => '2025-12-01T12:00:00'),
    ];
    const model = buildDateIndex(dates, (d) => d);
    expect(model?.mode).toBe('date');
    expect(model?.buckets).toEqual([
      { key: '2026-03', railLabel: 'Мар', previewLabel: 'Март 2026', index: 0, count: 15 },
      { key: '2026-02', railLabel: 'Фев', previewLabel: 'Февраль 2026', index: 15, count: 15 },
      { key: '2025-12', railLabel: 'Дек', previewLabel: 'Декабрь 2025', index: 30, count: 15 },
    ]);
  });

  it('shows year labels on year boundaries and full month+year previews when spanning 3+ years', () => {
    const dates = [
      ...Array.from({ length: 10 }, () => '2026-12-10T10:00:00'),
      ...Array.from({ length: 10 }, () => '2026-11-10T10:00:00'),
      ...Array.from({ length: 10 }, () => '2025-05-10T10:00:00'),
      ...Array.from({ length: 10 }, () => '2024-01-10T10:00:00'),
    ];
    const model = buildDateIndex(dates, (d) => d);
    expect(model?.buckets).toEqual([
      { key: '2026-12', railLabel: '2026', previewLabel: 'Декабрь 2026', index: 0, count: 10 },
      { key: '2026-11', railLabel: '', previewLabel: 'Ноябрь 2026', index: 10, count: 10 },
      { key: '2025-05', railLabel: '2025', previewLabel: 'Май 2025', index: 20, count: 10 },
      { key: '2024-01', railLabel: '2024', previewLabel: 'Январь 2024', index: 30, count: 10 },
    ]);
  });
});

describe('buildTrackListIndex', () => {
  const tracks = Array.from({ length: 45 }, (_, i) => {
    const month = (i % 6) + 1;
    const year = 2024 + (i % 3);
    const letter = ['А', 'Б', 'В', 'Г', 'Д'][i % 5];
    return makeTrack({
      id: String(i),
      title: `${letter} Track ${i}`,
      artist: `${letter} Artist ${i}`,
      album_title: `${letter} Album ${i}`,
      added_at: `${year}-${String(month).padStart(2, '0')}-15T10:00:00`,
    });
  });

  it('activates alpha mode for title/artist/album sorts and date mode for new/old', () => {
    expect(buildTrackListIndex(tracks, (t) => t, { sort: 'title' })?.mode).toBe('alpha');
    expect(buildTrackListIndex(tracks, (t) => t, { sort: '-artist' })?.mode).toBe('alpha');
    expect(buildTrackListIndex(tracks, (t) => t, { sort: 'album' })?.mode).toBe('alpha');
    expect(buildTrackListIndex(tracks, (t) => t, { sort: 'new' })?.mode).toBe('date');
    expect(buildTrackListIndex(tracks, (t) => t, { sort: 'old' })?.mode).toBe('date');
  });

  it('uses date mode when sort is null only if defaultDateWhenUnsorted is true', () => {
    expect(buildTrackListIndex(tracks, (t) => t, { sort: null })).toBeNull();
    expect(buildTrackListIndex(tracks, (t) => t, { sort: null, defaultDateWhenUnsorted: true })?.mode).toBe('date');
  });

  it('returns null for duration/plays sorts or when ranked search overrides sort', () => {
    expect(buildTrackListIndex(tracks, (t) => t, { sort: 'duration' })).toBeNull();
    expect(buildTrackListIndex(tracks, (t) => t, { sort: '-duration' })).toBeNull();
    expect(buildTrackListIndex(tracks, (t) => t, { sort: 'most' })).toBeNull();
    expect(buildTrackListIndex(tracks, (t) => t, { sort: 'least' })).toBeNull();
    expect(buildTrackListIndex(tracks, (t) => t, { sort: 'title', ranked: true })).toBeNull();
    expect(buildTrackListIndex(tracks, (t) => t, { sort: null, ranked: true, defaultDateWhenUnsorted: true })).toBeNull();
  });

  it('picks bucket landmark by top-played track -> repeated album -> first track fallback', () => {
    const padTail = Array.from({ length: 34 }, (_, i) =>
      makeTrack({
        id: `tail-${i}`,
        title: `${['В', 'Г', 'Д'][i % 3]} Tail ${i}`,
        artist: `Tail Artist ${i}`,
      }),
    );

    const bucketA = [
      makeTrack({ id: 'a1', title: 'А Первая', artist: 'Artist A1', album_title: 'Album X', cover_small_url: '/img/a1.jpg' }),
      makeTrack({ id: 'a2', title: 'А Вторая', artist: 'Artist A2', album_title: 'Album X', cover_small_url: '/img/a2.jpg' }),
      makeTrack({ id: 'a3', title: 'А Хит', artist: 'Artist A3', album_title: 'Single', cover_small_url: '/img/a3.jpg' }),
      makeTrack({ id: 'a4', title: 'А Без Обложки', artist: 'Artist A4', cover_small_url: null, cover_url: null }),
    ];

    const bucketB = [
      makeTrack({ id: 'b1', title: 'Б Одиночка', artist: 'Artist B1', album_title: 'One-Off', cover_small_url: '/img/b1.jpg' }),
      makeTrack({ id: 'b2', title: 'Б Альбом 1', artist: 'Artist B2', album_title: 'Big LP', cover_small_url: '/img/b2.jpg' }),
      makeTrack({ id: 'b3', title: 'Б Альбом 2', artist: 'Artist B2', album_title: 'Big LP', cover_small_url: '/img/b3.jpg' }),
    ];

    const bucketC = [
      makeTrack({ id: 'c1', title: 'Е Первая без обложки', artist: 'Artist C1' }),
      makeTrack({ id: 'c2', title: 'Е Вторая с обложкой', artist: 'Artist C2', cover_url: '/img/c2.jpg' }),
    ];

    const model = buildTrackListIndex(
      [...bucketA, ...bucketB, ...bucketC, ...padTail],
      (t) => t,
      {
        sort: 'title',
        playCounts: { a3: 15, a4: 99, a1: 3 },
      },
    );

    expect(model?.buckets[0].landmark).toEqual({
      cover: '/img/a3.jpg',
      title: 'А Хит',
      subtitle: 'Artist A3',
    });
    expect(model?.buckets[1].landmark).toEqual({
      cover: '/img/b2.jpg',
      title: 'Big LP',
      subtitle: 'Artist B2',
    });
    expect(model?.buckets[2].landmark).toEqual({
      cover: '/img/c2.jpg',
      title: 'Е Вторая с обложкой',
      subtitle: 'Artist C2',
    });
  });
});

describe('activeBucketIndex and sampleRailTicks', () => {
  it('resolves the active bucket index for any visible top row', () => {
    const buckets = [
      { key: 'А', railLabel: 'А', previewLabel: 'А', index: 0, count: 10 },
      { key: 'Б', railLabel: 'Б', previewLabel: 'Б', index: 10, count: 15 },
      { key: 'В', railLabel: 'В', previewLabel: 'В', index: 25, count: 20 },
    ];
    expect(activeBucketIndex(buckets, 0)).toBe(0);
    expect(activeBucketIndex(buckets, 9)).toBe(0);
    expect(activeBucketIndex(buckets, 10)).toBe(1);
    expect(activeBucketIndex(buckets, 24)).toBe(1);
    expect(activeBucketIndex(buckets, 25)).toBe(2);
    expect(activeBucketIndex(buckets, 100)).toBe(2);
  });

  it('downsamples dense buckets with dots while keeping first, last, and multi-year markers', () => {
    const alphaBuckets = Array.from({ length: 20 }, (_, i) => {
      const label = String.fromCharCode(65 + i);
      return { key: label, railLabel: label, previewLabel: label, index: i * 3, count: 3 };
    });
    const sampledAlpha = sampleRailTicks(alphaBuckets, 9);
    expect(sampledAlpha).toHaveLength(9);
    expect(sampledAlpha[0]).toEqual({ bucketIndex: 0, label: 'A' });
    expect(sampledAlpha[sampledAlpha.length - 1]).toEqual({ bucketIndex: 19, label: 'T' });
    expect(sampledAlpha.some((t) => t.label === '•')).toBe(true);

    const dateBuckets = Array.from({ length: 24 }, (_, i) => ({
      key: `k-${i}`,
      railLabel: i % 8 === 0 ? String(2026 - i / 8) : '',
      previewLabel: `P-${i}`,
      index: i * 2,
      count: 2,
    }));
    const sampledDate = sampleRailTicks(dateBuckets, 10);
    expect(sampledDate).toHaveLength(10);
    expect(sampledDate.map((t) => t.label)).toContain('2026');
    expect(sampledDate.map((t) => t.label)).toContain('2025');
    expect(sampledDate.map((t) => t.label)).toContain('2024');
  });
});
