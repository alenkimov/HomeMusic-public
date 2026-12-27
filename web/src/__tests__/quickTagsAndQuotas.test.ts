import { describe, expect, it } from 'vitest';
import { matchPlaylistTags, rankQuickTags } from '../components/QuickTagChips';
import { parseRangeIntQuota } from '../components/UserAccessPanel';
import type { Tag } from '../lib/tags';
import { isDocumentHidden } from '../lib/visibility';

function makeTag(id: number, name: string, group: Tag['group'], emoji: string | null = null): Tag {
  return { id, name, group, code: name.toLowerCase(), count: 10, emoji };
}

describe('rankQuickTags (#F-034)', () => {
  const tags: Tag[] = [
    makeTag(1, 'Спокойное', 'mood', '🌙'),
    makeTag(2, 'Бодрое', 'mood', '⚡'),
    makeTag(3, 'В дорогу', 'context', '🚗'),
    makeTag(4, 'Синтвейв', 'genre'),
    makeTag(5, 'Инди-рок', 'genre'),
    makeTag(6, 'Общий', 'genre'),
    makeTag(7, 'Любимый вайб', 'own'),
    makeTag(8, 'Русский', 'lang', '🇷🇺'),
  ];
  const byId = new Map(tags.map((t) => [t.id, t] as const));

  it('surfaces frequent moods, own tags, and genres while omitting tags on 100% of tracks', () => {
    const songIds = ['101', '102', '103', '104', '105', '106'];
    const tagMap: Record<string, number[]> = {
      '101': [1, 4, 6, 7, 8],
      '102': [1, 4, 6, 7, 8],
      '103': [1, 4, 6, 8],
      '104': [2, 5, 6],
      '105': [2, 5, 6],
      '106': [3, 6],
    };

    const ranked = rankQuickTags(songIds, tagMap, byId, {});
    const keys = ranked.map((r) => r.key);
    expect(keys).toContain('7');
    expect(keys).toContain('1');
    expect(keys).toContain('2');
    expect(keys).toContain('4');
    expect(keys).toContain('5');
    // Tag 6 covers 6/6 tracks (100%), tag 8 is lang, tag 3 only appears once (< 2 on >=6-track list)
    expect(keys).not.toContain('6');
    expect(keys).not.toContain('8');
    expect(keys).not.toContain('3');
  });

  it('pins active filter keys first even for language or exclusion tags', () => {
    const songIds = ['101', '102'];
    const tagMap: Record<string, number[]> = {
      '101': [1, 8],
      '102': [4],
    };
    const ranked = rankQuickTags(songIds, tagMap, byId, { '8': 'yes', '4': 'no' });
    expect(ranked[0]).toMatchObject({ key: '8', mode: 'yes' });
    expect(ranked[1]).toMatchObject({ key: '4', mode: 'no' });
  });
});

describe('matchPlaylistTags', () => {
  const tags: Tag[] = [
    makeTag(1, 'Аниме', 'genre'),
    makeTag(2, 'Азиатская', 'lang'),
    makeTag(3, 'Инди-рок', 'genre'),
    makeTag(4, 'Спокойное', 'mood', '🌙'),
    makeTag(5, 'Дорожная азия', 'own'),
  ];
  const byId = new Map(tags.map((t) => [t.id, t] as const));
  const songIds = ['101', '102', '103', '104'];
  const tagMap: Record<string, number[]> = {
    '101': [1, 2, 4],
    '102': [2, 3],
    '103': [2, 5],
    '104': [3, 4],
  };

  it('matches all playlist tags from 1-2 letters prioritizing word/tag prefixes over substrings', () => {
    const oneLetter = matchPlaylistTags('а', songIds, songIds, tagMap, byId, {});
    expect(oneLetter.map((t) => t.label)).toEqual(['Азиатская', 'Аниме', 'Дорожная азия']);
    expect(oneLetter[0].count).toBe(3);
    expect(oneLetter[1].count).toBe(1);

    const twoLetters = matchPlaylistTags('аз', songIds, songIds, tagMap, byId, {});
    expect(twoLetters.map((t) => t.label)).toEqual(['Азиатская', 'Дорожная азия']);
  });

  it('matches across QWERTY <-> ЙЦУКЕН keyboard layout', () => {
    const swapped = matchPlaylistTags('fp', songIds, songIds, tagMap, byId, {});
    expect(swapped.map((t) => t.label)).toEqual(['Азиатская', 'Дорожная азия']);
  });

  it('returns [] when no tags match the query', () => {
    expect(matchPlaylistTags('Король и Шут', songIds, songIds, tagMap, byId, {})).toEqual([]);
  });

  it('recomputes counts against shownSongIds both when query is empty and when searching', () => {
    const shownSlice = ['101', '104'];
    const facetedEmpty = matchPlaylistTags('', songIds, shownSlice, tagMap, byId, {});
    expect(facetedEmpty.map((t) => [t.label, t.count])).toEqual([
      ['🌙 Спокойное', 2],
      ['Аниме', 1],
      ['Инди-рок', 1],
    ]);

    const facetedQuery = matchPlaylistTags('аз', songIds, shownSlice, tagMap, byId, {});
    expect(facetedQuery.find((t) => t.label === 'Азиатская')?.count).toBe(1);
    expect(facetedQuery.find((t) => t.label === 'Дорожная азия')?.count).toBe(0);
  });
});

describe('parseRangeIntQuota (#F-009)', () => {
  it('validates 5..100 Telegram track quota overrides and allows empty reset', () => {
    expect(parseRangeIntQuota('', 5, 100)).toEqual({ ok: true, value: null });
    expect(parseRangeIntQuota('  ', 5, 100)).toEqual({ ok: true, value: null });
    expect(parseRangeIntQuota('5', 5, 100)).toEqual({ ok: true, value: 5 });
    expect(parseRangeIntQuota('50', 5, 100)).toEqual({ ok: true, value: 50 });
    expect(parseRangeIntQuota('100', 5, 100)).toEqual({ ok: true, value: 100 });
    expect(parseRangeIntQuota('4', 5, 100)).toEqual({ ok: false });
    expect(parseRangeIntQuota('101', 5, 100)).toEqual({ ok: false });
    expect(parseRangeIntQuota('12.5', 5, 100)).toEqual({ ok: false });
  });
});

describe('isDocumentHidden (#F-023)', () => {
  it('reflects document.visibilityState safely', () => {
    expect(typeof isDocumentHidden()).toBe('boolean');
  });
});
