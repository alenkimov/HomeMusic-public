import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, api } from '../api/client';
import { flushOutbox, keep, onDropped, onSettled, waiting, waits } from '../lib/outbox';
import { setListeningAccount } from '../lib/plays';

function makeStorage() {
  const data = new Map<string, string>();
  return {
    get length() { return data.size; },
    key: (i: number) => [...data.keys()][i] ?? null,
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => { data.set(k, v); },
    removeItem: (k: string) => { data.delete(k); },
    clear: () => { data.clear(); },
  };
}

describe('outbox offline queue', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal('localStorage', makeStorage());
    setListeningAccount(42);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('distinguishes transient retryable errors from permanent 4xx rejections', () => {
    expect(waits(new ApiError(0, 'offline'))).toBe(true);
    expect(waits(new ApiError(401, 'auth'))).toBe(true);
    expect(waits(new ApiError(429, 'rate limit'))).toBe(true);
    expect(waits(new ApiError(503, 'gateway'))).toBe(true);
    expect(waits(new TypeError('Failed to fetch'))).toBe(true);
    expect(waits(new DOMException('timeout', 'TimeoutError'))).toBe(true);

    expect(waits(new ApiError(400, 'bad request'))).toBe(false);
    expect(waits(new ApiError(404, 'not found'))).toBe(false);
    expect(waits(new ApiError(422, 'invalid'))).toBe(false);
  });

  it('deduplicates star toggles and merges playlist membership changes for the same key', async () => {
    const starSpy = vi.spyOn(api, 'star').mockResolvedValue({ ok: true, results: [] } as never);
    const plSpy = vi.spyOn(api, 'playlistMembership').mockResolvedValue({ ok: true } as never);

    keep({ kind: 'star', key: 'dz:1', aliases: [['dz:1']], liked: true, body: { targets: [], star: true } as never });
    keep({ kind: 'star', key: 'dz:1', aliases: [['dz:1']], liked: false, body: { targets: [], star: false } as never });

    keep({ kind: 'membership', key: 't1', tracks: ['t1'], add: ['p1', 'p2'], remove: ['p3'] });
    keep({ kind: 'membership', key: 't1', tracks: ['t1'], add: ['p3'], remove: ['p2'] });

    const pending = waiting();
    expect(pending).toHaveLength(2);
    expect(pending[0]).toMatchObject({ kind: 'star', key: 'dz:1', liked: false });
    expect(pending[1]).toMatchObject({ kind: 'membership', key: 't1', add: ['p3', 'p1'], remove: ['p2'] });

    const settled: string[] = [];
    const off = onSettled((c) => settled.push(`${c.kind}:${c.key}`));
    await flushOutbox();
    off();

    expect(starSpy).toHaveBeenCalledTimes(1);
    expect(plSpy).toHaveBeenCalledTimes(1);
    expect(settled).toEqual(['star:dz:1', 'membership:t1']);
    expect(waiting()).toEqual([]);
  });

  it('retains entries on 503 and drops entries on permanent 404', async () => {
    const starSpy = vi.spyOn(api, 'star')
      .mockRejectedValueOnce(new ApiError(503, 'hub unavailable'))
      .mockRejectedValueOnce(new ApiError(404, 'track deleted'));

    keep({ kind: 'star', key: 'dz:9', aliases: [['dz:9']], liked: true, body: { targets: [], star: true } as never });
    const droppedKeys: string[] = [];
    const off = onDropped((c) => droppedKeys.push(c.key));

    await flushOutbox();
    expect(waiting()).toHaveLength(1);
    expect(droppedKeys).toEqual([]);

    await flushOutbox();
    off();
    expect(waiting()).toEqual([]);
    expect(droppedKeys).toEqual(['dz:9']);
    expect(starSpy).toHaveBeenCalledTimes(2);
  });
});
