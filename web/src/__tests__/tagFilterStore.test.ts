import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../lib/reach', () => ({
  hubFetch: vi.fn(),
  noteAnswer: vi.fn(),
  suspect: vi.fn(),
}));

import { setApiAccount } from '../api/http';
import { getSavedTagFilter, setSavedTagFilter } from '../lib/tagFilterStore';

function makeStorage() {
  const data = new Map<string, string>();
  return {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => { data.set(k, v); },
    removeItem: (k: string) => { data.delete(k); },
    clear: () => { data.clear(); },
  };
}

describe('tagFilterStore', () => {
  beforeEach(() => {
    vi.stubGlobal('localStorage', makeStorage());
    setApiAccount(1);
    setSavedTagFilter('playlist:pl1', {});
    setSavedTagFilter('liked', {});
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('persists included and excluded tags per list and clears on reset', () => {
    setSavedTagFilter('playlist:pl1', { '10': 'yes', '22': 'no' });
    expect(getSavedTagFilter('playlist:pl1')).toEqual({ '10': 'yes', '22': 'no' });
    expect(getSavedTagFilter('liked')).toEqual({});

    // Clearing removes the entry cleanly
    setSavedTagFilter('playlist:pl1', {});
    expect(getSavedTagFilter('playlist:pl1')).toEqual({});
  });

  it('isolates saved tag filters between accounts', () => {
    setApiAccount(101);
    setSavedTagFilter('playlist:pl1', { '7': 'yes' });
    expect(getSavedTagFilter('playlist:pl1')).toEqual({ '7': 'yes' });

    setApiAccount(202);
    expect(getSavedTagFilter('playlist:pl1')).toEqual({});
    setSavedTagFilter('playlist:pl1', { '9': 'no' });

    setApiAccount(101);
    expect(getSavedTagFilter('playlist:pl1')).toEqual({ '7': 'yes' });
  });
});
