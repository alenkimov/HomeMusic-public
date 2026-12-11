import { describe, expect, it } from 'vitest';
import { applyPendingTags, tagCompact, tagEmojiKey, tagLabel, type TagsData } from '../lib/tags';
import { usedEmojiMap } from '../components/TagEditor';

const sample: TagsData = {
  groups: [
    {
      id: 'lang',
      title: 'Язык',
      tags: [
        { id: 1, group: 'lang', name: 'Английский', code: 'en', emoji: '🇬🇧', count: 2 },
        { id: 2, group: 'lang', name: 'Без слов', code: 'instrumental', emoji: null, count: 1 },
      ],
    },
    {
      id: 'own',
      title: 'Теги',
      tags: [
        { id: 10, group: 'own', name: 'Пляжный', code: null, emoji: '🏖️', count: 1 },
        { id: 11, group: 'own', name: 'Настолки', code: null, emoji: '🎲', count: 1 },
        { id: 12, group: 'own', name: 'Minecraft', code: null, emoji: null, count: 0 },
      ],
    },
  ],
  map: {
    '100': [1, 10],
    '200': [1, 11],
  },
};

describe('tags helpers and offline pending application', () => {
  it('formats full and compact tag labels and normalizes emoji variation selectors', () => {
    const beach = sample.groups[1].tags[0];
    const mc = sample.groups[1].tags[2];
    const en = sample.groups[0].tags[0];

    expect(tagLabel(beach)).toBe('🏖️ Пляжный');
    expect(tagCompact(beach)).toBe('🏖️');
    expect(tagLabel(mc)).toBe('Minecraft');
    expect(tagCompact(mc)).toBe('Minecraft');
    expect(tagLabel(en)).toBe('🇬🇧 Английский');
    expect(tagCompact(en)).toBe('🇬🇧');
    expect(tagEmojiKey('🏖️')).toBe(tagEmojiKey('🏖'));
  });

  it('tracks used emojis excluding the tag currently being edited', () => {
    const own = sample.groups[1].tags;
    const all = usedEmojiMap(own);
    expect(all.get(tagEmojiKey('🏖'))).toBe('Пляжный');
    expect(all.get(tagEmojiKey('🎲'))).toBe('Настолки');

    const editingBeach = usedEmojiMap(own, 10);
    expect(editingBeach.has(tagEmojiKey('🏖️'))).toBe(false);
    expect(editingBeach.get(tagEmojiKey('🎲'))).toBe('Настолки');
  });

  it('applies pending offline tag changes to track map and tag counts accurately', () => {
    const next = applyPendingTags(sample, [
      { tracks: ['100', '200'], add: [12], remove: [10] },
      { tracks: ['200'], add: [10], remove: [11] },
    ]);

    expect(next.map['100']).toEqual([1, 12]);
    expect(next.map['200']).toEqual([1, 10, 12]);
    expect(next.byId.get(10)?.count).toBe(1); // removed from 100 (-1), added to 200 (+1)
    expect(next.byId.get(11)?.count).toBe(0); // removed from 200 (-1)
    expect(next.byId.get(12)?.count).toBe(2); // added to both (+2)
    // Original snapshot remains untouched
    expect(sample.map['100']).toEqual([1, 10]);
    expect(sample.groups[1].tags[2].count).toBe(0);
  });
});
