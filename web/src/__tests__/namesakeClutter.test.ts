import { describe, expect, it } from 'vitest';
import { partitionNamesakeClutter, type ClutterAlbum } from '../lib/namesakeClutter';

const alb = (id: string, source: ClutterAlbum['source'], found_in: string[], extra: Partial<ClutterAlbum> = {}): ClutterAlbum => ({
  ref: `${source}:${id}`,
  source,
  id,
  title: `Release ${id}`,
  found_in,
  ...extra,
});

describe('partitionNamesakeClutter', () => {
  it('folds bloated unconfirmed Deezer namesake clutter while keeping confirmed and owned releases', () => {
    const confirmed = Array.from({ length: 6 }, (_, i) => alb(`c${i}`, 'sp', ['spotify', 'deezer']));
    const spOnly = Array.from({ length: 4 }, (_, i) => alb(`s${i}`, 'sp', ['spotify']));
    const dzNoise = Array.from({ length: 24 }, (_, i) => alb(`n${i}`, 'dz', ['deezer']));
    const dzOwned = alb('owned', 'dz', ['deezer'], { owned_count: 1 });

    const { main, suspect, noisyServices } = partitionNamesakeClutter([...confirmed, ...spOnly, dzOwned, ...dzNoise], 'TAK');
    expect(noisyServices).toEqual(['deezer']);
    expect(suspect).toHaveLength(24);
    expect(main).toHaveLength(11);
    expect(main.some((a) => a.id === 'owned')).toBe(true);
  });

  it('never hides Yandex-only releases of a Cyrillic artist', () => {
    const confirmed = Array.from({ length: 4 }, (_, i) => alb(`c${i}`, 'sp', ['spotify', 'yandex'], { title: `Альбом ${i}` }));
    const ymOnly = Array.from({ length: 20 }, (_, i) => alb(`y${i}`, 'ym', ['yandex'], { title: `Релиз ${i}` }));
    const { main, suspect } = partitionNamesakeClutter([...confirmed, ...ymOnly], 'Операция Пластилин');
    expect(suspect).toHaveLength(0);
    expect(main).toHaveLength(24);
  });

  it('leaves single-catalog artists untouched', () => {
    const dzOnly = Array.from({ length: 15 }, (_, i) => alb(`d${i}`, 'dz', ['deezer']));
    const { main, suspect } = partitionNamesakeClutter(dzOnly, 'Solo');
    expect(suspect).toHaveLength(0);
    expect(main).toHaveLength(15);
  });
});
