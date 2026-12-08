import type { DBSchema, OpenDBCallbacks } from 'idb';
import { describe, expect, it, vi } from 'vitest';
import { createCachedDb } from '../lib/idb';

describe('createCachedDb (idb wrapper)', () => {
  it('reuses a single open connection across multiple runs', async () => {
    const fakeDb = { tag: 'conn-1' };
    const opener = vi.fn(async () => fakeDb);

    const cached = createCachedDb<DBSchema, { tag: string }>('test-db', 1, () => {}, opener);
    const a = await cached.run(async (db) => db);
    const b = await cached.run(async (db) => db);

    expect(a).toBe(fakeDb);
    expect(b).toBe(fakeDb);
    expect(opener).toHaveBeenCalledTimes(1);
  });

  it('resets and retries once on recoverable InvalidStateError / UnknownError', async () => {
    let calls = 0;
    const opener = vi.fn(async () => {
      calls += 1;
      return { attempt: calls };
    });

    const cached = createCachedDb<DBSchema, { attempt: number }>('test-db', 1, () => {}, opener);
    const result = await cached.run(async (db) => {
      if (db.attempt === 1) throw new DOMException('Connection is lost', 'UnknownError');
      return db.attempt;
    });

    expect(result).toBe(2);
    expect(opener).toHaveBeenCalledTimes(2);
  });

  it('does not retry non-recoverable QuotaExceededError', async () => {
    const opener = vi.fn(async () => ({ ok: true }));
    const cached = createCachedDb<DBSchema, { ok: boolean }>('test-db', 1, () => {}, opener);

    await expect(
      cached.run(async () => {
        throw new DOMException('Quota exceeded', 'QuotaExceededError');
      }),
    ).rejects.toThrow('Quota exceeded');
    expect(opener).toHaveBeenCalledTimes(1);
  });

  it('drops the cached connection when WebKit fires terminated()', async () => {
    let onTerminated: (() => void) | undefined;
    let seq = 0;
    const opener = vi.fn(async (_n: string, _v: number, opts: OpenDBCallbacks<DBSchema>) => {
      onTerminated = () => opts.terminated?.();
      return { seq: ++seq };
    });

    const cached = createCachedDb<DBSchema, { seq: number }>('test-db', 1, () => {}, opener);
    const first = await cached.run(async (db) => db.seq);
    expect(first).toBe(1);

    onTerminated?.();
    const second = await cached.run(async (db) => db.seq);
    expect(second).toBe(2);
    expect(opener).toHaveBeenCalledTimes(2);
  });
});
