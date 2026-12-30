import type { TrackOut } from '../api/types';
import type { ListSort } from '../components/catalog';
import { parseTime } from './format';

export const MIN_RAIL_ITEMS = 40;
export const MIN_RAIL_BUCKETS = 3;

export type IndexRailMode = 'alpha' | 'date';

export interface RailLandmark {
  cover?: string | null;
  title: string;
  subtitle?: string | null;
}

export interface IndexRailBucket {
  key: string;
  railLabel: string;
  previewLabel: string;
  index: number;
  count: number;
  landmark?: RailLandmark;
}

export interface ListIndexModel {
  mode: IndexRailMode;
  buckets: readonly IndexRailBucket[];
}

export interface RailTick {
  bucketIndex: number;
  label: string;
}

const MONTHS_FULL = [
  'Январь',
  'Февраль',
  'Март',
  'Апрель',
  'Май',
  'Июнь',
  'Июль',
  'Август',
  'Сентябрь',
  'Октябрь',
  'Ноябрь',
  'Декабрь',
] as const;

const MONTHS_SHORT = [
  'Янв',
  'Фев',
  'Мар',
  'Апр',
  'Май',
  'Июн',
  'Июл',
  'Авг',
  'Сен',
  'Окт',
  'Ноя',
  'Дек',
] as const;

export function alphaBucketKey(raw: string | null | undefined): string {
  const trimmed = (raw ?? '').trim();
  if (!trimmed) return '#';
  const first = Array.from(trimmed)[0] ?? '';
  // Check Cyrillic before NFD normalization so «Й» never decomposes into «И».
  const upperRu = first.toLocaleUpperCase('ru').replace('Ё', 'Е');
  if (/^[А-Я]$/.test(upperRu)) return upperRu;
  const upperLatin = upperRu.normalize('NFD').replace(/[\u0300-\u036f]/g, '');
  if (/^[A-Z]$/.test(upperLatin)) return upperLatin;
  return '#';
}

export function buildAlphaIndex<T>(
  items: readonly T[],
  getText: (item: T) => string | null | undefined,
): ListIndexModel | null {
  if (items.length < MIN_RAIL_ITEMS) return null;
  const buckets: IndexRailBucket[] = [];
  const seen = new Map<string, number>();

  for (let i = 0; i < items.length; i += 1) {
    const key = alphaBucketKey(getText(items[i]));
    const existing = seen.get(key);
    if (existing !== undefined) {
      buckets[existing].count += 1;
      continue;
    }
    seen.set(key, buckets.length);
    buckets.push({
      key,
      railLabel: key,
      previewLabel: key,
      index: i,
      count: 1,
    });
  }

  return buckets.length >= MIN_RAIL_BUCKETS ? { mode: 'alpha', buckets } : null;
}

export function buildDateIndex<T>(
  items: readonly T[],
  getDate: (item: T) => string | null | undefined,
): ListIndexModel | null {
  if (items.length < MIN_RAIL_ITEMS) return null;

  const parsed: Array<{ year: number; month: number } | null> = [];
  const distinctYears = new Set<number>();

  for (let i = 0; i < items.length; i += 1) {
    const raw = getDate(items[i]);
    if (!raw) {
      parsed.push(null);
      continue;
    }
    const d = parseTime(raw);
    if (Number.isNaN(d.getTime())) {
      parsed.push(null);
      continue;
    }
    const year = d.getFullYear();
    distinctYears.add(year);
    parsed.push({ year, month: d.getMonth() });
  }

  const multiYear = distinctYears.size >= 3;
  const buckets: IndexRailBucket[] = [];
  const seen = new Map<string, number>();
  const seenYears = new Set<number>();

  for (let i = 0; i < parsed.length; i += 1) {
    const entry = parsed[i];
    if (!entry) {
      const existing = seen.get('undated');
      if (existing !== undefined) {
        buckets[existing].count += 1;
        continue;
      }
      seen.set('undated', buckets.length);
      buckets.push({
        key: 'undated',
        railLabel: '—',
        previewLabel: 'Без даты',
        index: i,
        count: 1,
      });
      continue;
    }

    const { year, month } = entry;
    const key = `${year}-${String(month + 1).padStart(2, '0')}`;
    const existing = seen.get(key);
    if (existing !== undefined) {
      buckets[existing].count += 1;
      continue;
    }

    const isYearStart = !seenYears.has(year);
    if (isYearStart) seenYears.add(year);

    seen.set(key, buckets.length);
    buckets.push({
      key,
      railLabel: multiYear ? (isYearStart ? String(year) : '') : MONTHS_SHORT[month],
      previewLabel: `${MONTHS_FULL[month]} ${year}`,
      index: i,
      count: 1,
    });
  }

  return buckets.length >= MIN_RAIL_BUCKETS ? { mode: 'date', buckets } : null;
}

function trackCover(track: TrackOut): string | null {
  return track.cover_small_url || track.cover_url || null;
}

function trackPlays(track: TrackOut, playCounts?: Readonly<Record<string, number>>): number {
  if (!playCounts) return 0;
  if (track.nd_song_id && track.nd_song_id in playCounts) return playCounts[track.nd_song_id] ?? 0;
  return playCounts[track.ref] ?? 0;
}

function pickBucketLandmark<T>(
  items: readonly T[],
  getTrack: (item: T) => TrackOut,
  playCounts?: Readonly<Record<string, number>>,
): RailLandmark | undefined {
  if (!items.length) return undefined;

  let bestPlayed: TrackOut | null = null;
  let bestPlays = 0;
  const albumGroups = new Map<string, { count: number; coverTrack: TrackOut | null }>();
  let firstWithCover: TrackOut | null = null;
  let firstTrack: TrackOut | null = null;

  for (let i = 0; i < items.length; i += 1) {
    const track = getTrack(items[i]);
    if (!firstTrack) firstTrack = track;
    const cover = trackCover(track);
    if (cover && !firstWithCover) firstWithCover = track;

    if (cover && playCounts) {
      const plays = trackPlays(track, playCounts);
      if (plays > bestPlays) {
        bestPlays = plays;
        bestPlayed = track;
      }
    }

    const album = track.album_title?.trim();
    if (album) {
      const entry = albumGroups.get(album);
      if (entry) {
        entry.count += 1;
        if (!entry.coverTrack && cover) entry.coverTrack = track;
      } else {
        albumGroups.set(album, { count: 1, coverTrack: cover ? track : null });
      }
    }
  }

  if (bestPlayed) {
    return {
      cover: trackCover(bestPlayed),
      title: bestPlayed.title,
      subtitle: bestPlayed.artist,
    };
  }

  let bestAlbumTitle: string | null = null;
  let bestAlbumCount = 1;
  let bestAlbumTrack: TrackOut | null = null;
  for (const [album, group] of albumGroups) {
    if (group.count > bestAlbumCount && group.coverTrack) {
      bestAlbumCount = group.count;
      bestAlbumTitle = album;
      bestAlbumTrack = group.coverTrack;
    }
  }
  if (bestAlbumTitle && bestAlbumTrack) {
    return {
      cover: trackCover(bestAlbumTrack),
      title: bestAlbumTitle,
      subtitle: bestAlbumTrack.artist,
    };
  }

  const fallback = firstWithCover ?? firstTrack;
  if (!fallback) return undefined;
  return {
    cover: trackCover(fallback),
    title: fallback.title,
    subtitle: fallback.artist,
  };
}

export function buildTrackListIndex<T>(
  items: readonly T[],
  getTrack: (item: T) => TrackOut,
  options: {
    sort: ListSort;
    ranked?: boolean;
    defaultDateWhenUnsorted?: boolean;
    playCounts?: Readonly<Record<string, number>>;
  },
): ListIndexModel | null {
  if (items.length < MIN_RAIL_ITEMS || options.ranked) return null;
  const { sort, defaultDateWhenUnsorted = false, playCounts } = options;

  let model: ListIndexModel | null;
  switch (sort) {
    case 'title':
    case '-title':
      model = buildAlphaIndex(items, (item) => getTrack(item).title);
      break;
    case 'artist':
    case '-artist':
      model = buildAlphaIndex(items, (item) => getTrack(item).artist);
      break;
    case 'album':
    case '-album':
      model = buildAlphaIndex(items, (item) => getTrack(item).album_title);
      break;
    case 'new':
    case 'old':
      model = buildDateIndex(items, (item) => getTrack(item).added_at);
      break;
    case null:
      model = defaultDateWhenUnsorted ? buildDateIndex(items, (item) => getTrack(item).added_at) : null;
      break;
    case 'duration':
    case '-duration':
    case 'most':
    case 'least':
      return null;
  }
  if (!model) return null;
  return {
    mode: model.mode,
    buckets: model.buckets.map((bucket) => ({
      ...bucket,
      landmark: pickBucketLandmark(
        items.slice(bucket.index, bucket.index + bucket.count),
        getTrack,
        playCounts,
      ),
    })),
  };
}

export function activeBucketIndex(buckets: readonly IndexRailBucket[], topIndex: number): number {
  if (!buckets.length) return 0;
  let lo = 0;
  let hi = buckets.length - 1;
  let best = 0;

  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (buckets[mid].index <= topIndex) {
      best = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }

  return best;
}

export function sampleRailTicks(buckets: readonly IndexRailBucket[], maxSlots: number): RailTick[] {
  const n = buckets.length;
  if (n === 0 || maxSlots <= 0) return [];

  if (n <= maxSlots) {
    return buckets.map((b, bucketIndex) => ({
      bucketIndex,
      label: b.railLabel || '•',
    }));
  }

  const k = Math.max(3, Math.min(n, maxSlots));
  const hasUnlabeled = buckets.some((b) => b.railLabel === '');
  const ticks: RailTick[] = [{ bucketIndex: 0, label: buckets[0].railLabel || '•' }];
  const middleSlots = k - 2;
  const middleSpan = n - 2;

  for (let m = 0; m < middleSlots; m += 1) {
    const sliceStart = 1 + Math.floor((m * middleSpan) / middleSlots);
    const sliceEnd = Math.max(sliceStart, Math.floor(((m + 1) * middleSpan) / middleSlots));

    if (hasUnlabeled) {
      let labeledIdx = -1;
      for (let idx = sliceStart; idx <= sliceEnd; idx += 1) {
        if (buckets[idx].railLabel !== '') {
          labeledIdx = idx;
          break;
        }
      }
      if (labeledIdx !== -1) {
        ticks.push({ bucketIndex: labeledIdx, label: buckets[labeledIdx].railLabel });
      } else {
        ticks.push({ bucketIndex: Math.floor((sliceStart + sliceEnd) / 2), label: '•' });
      }
      continue;
    }

    const midIdx = Math.floor((sliceStart + sliceEnd) / 2);
    const showDot = m % 2 === 0;
    ticks.push({
      bucketIndex: midIdx,
      label: showDot ? '•' : (buckets[midIdx].railLabel || '•'),
    });
  }

  ticks.push({ bucketIndex: n - 1, label: buckets[n - 1].railLabel || '•' });
  return ticks;
}
