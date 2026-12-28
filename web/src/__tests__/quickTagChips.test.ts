import { describe, expect, it } from 'vitest';
import { matchPlaylistTags } from '../components/QuickTagChips';
import { filterOfQuery, queryOfFilter, type Tag } from '../lib/tags';

function makeTag(id: number, name: string, group: Tag['group'] = 'genre', emoji: string | null = null): Tag {
  return { id, name, group, code: name.toLowerCase(), count: 10, emoji };
}

describe('QuickTagChips bilingual tag search', () => {
  const tags: Tag[] = [
    makeTag(1, 'Мейдкор'),
    makeTag(2, 'Витч-хаус'),
    makeTag(3, 'Драм-н-бэйс'),
    makeTag(4, 'Lo-Fi', 'genre', '🎧'),
    makeTag(5, 'Синтвейв'),
    makeTag(6, 'Пост-рок'),
    makeTag(7, 'Хэппи-хардкор'),
  ];
  const byId = new Map(tags.map((t) => [t.id, t] as const));
  const songIds = ['101', '102', '103'];
  const tagMap: Record<string, number[]> = {
    '101': [1, 2, 3],
    '102': [4, 5, 6],
    '103': [1, 4, 7],
  };

  it('surfaces micro-genres by English/scene aliases and alternative Russian spellings', () => {
    expect(matchPlaylistTags('maid', songIds, songIds, tagMap, byId, {}).map((t) => t.label)).toEqual(['Мейдкор']);
    expect(matchPlaylistTags('мэйд', songIds, songIds, tagMap, byId, {}).map((t) => t.label)).toEqual(['Мейдкор']);
    expect(matchPlaylistTags('witch', songIds, songIds, tagMap, byId, {}).map((t) => t.label)).toEqual(['Витч-хаус']);
    expect(matchPlaylistTags('dnb', songIds, songIds, tagMap, byId, {}).map((t) => t.label)).toEqual(['Драм-н-бэйс']);
    expect(matchPlaylistTags('лоу', songIds, songIds, tagMap, byId, {}).map((t) => t.label)).toEqual(['🎧 Lo-Fi']);
    expect(matchPlaylistTags('post-rock', songIds, songIds, tagMap, byId, {}).map((t) => t.label)).toEqual(['Пост-рок']);
    expect(matchPlaylistTags('gabber', songIds, songIds, tagMap, byId, {}).map((t) => t.label)).toEqual(['Хэппи-хардкор']);
  });

  it('matches aliases across QWERTY <-> ЙЦУКЕН keyboard layout swap', () => {
    // "ьфшв" on RU layout -> "maid" on EN layout -> Мейдкор (maidcore)
    expect(matchPlaylistTags('ьфшв', songIds, songIds, tagMap, byId, {}).map((t) => t.label)).toEqual(['Мейдкор']);
    // "vtql" on EN layout -> "мейд" on RU layout -> Мейдкор
    expect(matchPlaylistTags('vtql', songIds, songIds, tagMap, byId, {}).map((t) => t.label)).toEqual(['Мейдкор']);
    // "вие" vs "вти" -> "dnb" typed on RU layout is "вти"
    expect(matchPlaylistTags('вти', songIds, songIds, tagMap, byId, {}).map((t) => t.label)).toEqual(['Драм-н-бэйс']);
  });

  it('ranks prefix alias hits at top priority above substring hits', () => {
    const richTags: Tag[] = [
      makeTag(10, 'Нью-рейв'),
      makeTag(11, 'Синтвейв'),
      makeTag(12, 'Хардвейв'),
    ];
    const richById = new Map(richTags.map((t) => [t.id, t] as const));
    const richMap: Record<string, number[]> = {
      '201': [11],
      '202': [11],
      '203': [12],
    };
    const res = matchPlaylistTags('wave', ['201', '202', '203'], ['201', '202', '203'], richMap, richById, {});
    // Хардвейв has alias 'wave' (prefix priority 0), Синтвейв only contains 'wave' inside 'synthwave'/'retrowave' (priority 1)
    expect(res.map((t) => t.label)).toEqual(['Хардвейв', 'Синтвейв']);
  });
});

describe('filterOfQuery and queryOfFilter', () => {
  it('parses yes and no tag query params including untagged', () => {
    expect(filterOfQuery(new URLSearchParams('yes=42'))).toEqual({ '42': 'yes' });
    expect(filterOfQuery(new URLSearchParams('yes=42,untagged&no=7'))).toEqual({
      '42': 'yes',
      untagged: 'yes',
      '7': 'no',
    });
  });

  it('round-trips tag filters and formats empty filter as empty string', () => {
    expect(queryOfFilter({})).toBe('');
    const filter = { '42': 'yes', untagged: 'yes', '7': 'no' } as const;
    expect(filterOfQuery(new URLSearchParams(queryOfFilter(filter)))).toEqual(filter);
  });
});
