import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  clearOfflineAudit,
  getOfflineAudit,
  getOfflineOwner,
  offlineLimitBytes,
  offlineLimitGb,
  onOfflineLimitChanged,
  recordOfflineEvent,
  setOfflineLimitGb,
  setOfflineOwner,
} from '../lib/offlineAudit';

function makeStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() { return map.size; },
    clear: () => map.clear(),
    getItem: (k: string) => map.get(k) ?? null,
    key: (i: number) => [...map.keys()][i] ?? null,
    removeItem: (k: string) => { map.delete(k); },
    setItem: (k: string, v: string) => { map.set(k, String(v)); },
  };
}

describe('offlineAudit: storage limit, owner binding, and deletion black-box log', () => {
  beforeEach(() => {
    vi.stubGlobal('localStorage', makeStorage());
    clearOfflineAudit();
    setOfflineLimitGb(0);
    setOfflineOwner(null);
  });

  it('persists offline GB cap and notifies listeners on change', () => {
    expect(offlineLimitGb()).toBe(0);
    expect(offlineLimitBytes()).toBeNull();

    const seen: number[] = [];
    const off = onOfflineLimitChanged((gb) => seen.push(gb));
    setOfflineLimitGb(10);
    expect(offlineLimitGb()).toBe(10);
    expect(offlineLimitBytes()).toBe(10 * 2 ** 30);
    expect(seen).toEqual([10]);

    setOfflineLimitGb(0);
    expect(offlineLimitBytes()).toBeNull();
    expect(seen).toEqual([10, 0]);
    off();
  });

  it('tracks offline owner id cleanly to preserve cache across 401 re-logins', () => {
    expect(getOfflineOwner()).toBeNull();
    setOfflineOwner(42);
    expect(getOfflineOwner()).toBe(42);
    setOfflineOwner(null);
    expect(getOfflineOwner()).toBeNull();
  });

  it('records newest-first audit events and caps history at 30 entries', () => {
    vi.spyOn(Date, 'now').mockReturnValue(1_700_000_000_000);
    for (let i = 1; i <= 35; i++) {
      recordOfflineEvent('ios_evicted', i, `${i}/100 МБ`);
    }
    const events = getOfflineAudit();
    expect(events).toHaveLength(30);
    expect(events[0]).toMatchObject({ reason: 'ios_evicted', count: 35, detail: '35/100 МБ' });
    expect(events[29]).toMatchObject({ reason: 'ios_evicted', count: 6 });

    clearOfflineAudit();
    expect(getOfflineAudit()).toEqual([]);
    vi.restoreAllMocks();
  });
});
