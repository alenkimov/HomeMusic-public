import { describe, expect, it } from 'vitest';
import { splitVersion } from '../lib/versionTail';

describe('splitVersion', () => {
  it('extracts standard version suffixes in brackets and after dashes', () => {
    expect(splitVersion('A New Kind Of Love (Demo)')).toEqual(['A New Kind Of Love', 'Demo']);
    expect(splitVersion('Song [Acoustic Version]')).toEqual(['Song', 'Acoustic Version']);
    expect(splitVersion('Track - Live')).toEqual(['Track', 'Live']);
    expect(splitVersion('Track -Hello ver.-')).toEqual(['Track', 'Hello ver.']);
  });

  it('stacks multiple version tails in order', () => {
    expect(splitVersion('Song (Live) (Remastered 2020)')).toEqual(['Song', 'Live, Remastered 2020']);
  });

  it('leaves non-version parentheticals untouched unless explicitly named', () => {
    expect(splitVersion('Song (feat. Artist)')).toEqual(['Song (feat. Artist)', null]);
    expect(splitVersion('Song (Special Edition)', 'Special Edition')).toEqual(['Song', 'Special Edition']);
  });

  it('handles Russian version keywords', () => {
    expect(splitVersion('Песня (акустика)')).toEqual(['Песня', 'акустика']);
    expect(splitVersion('Песня (Ремикс)')).toEqual(['Песня', 'Ремикс']);
  });
});
