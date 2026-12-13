import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../lib/reach', () => ({
  hubFetch: vi.fn(),
  noteAnswer: vi.fn(),
  suspect: vi.fn(),
}));

import {
  invalidateCache,
  peekCache,
  searchCacheKey,
  searchLive,
  setApiAccount,
} from '../api/http';
import type { SearchOut, SearchSnapshot, SourceStatus } from '../api/types';
import { queryClient } from '../lib/queryClient';
import { hubFetch } from '../lib/reach';
import { getTrackIndex, searchTrackIndex } from '../lib/trackSearch';
import type { TrackOut } from '../api/types';

function makeSearchOut(label: string, errors: string[] = []): SearchOut {
  return {
    library: [],
    artists: [],
    albums: [],
    tracks: [
      {
        ref: `dz:${label}`,
        source: 'dz',
        title: label,
        artist: 'Artist',
        artists: ['Artist'],
        album_title: null,
        duration_s: 180,
        cover_url: null,
        found_in: ['deezer'],
      } as SearchOut['tracks'][number],
    ],
    playlists: [],
    tracks_next: null,
    errors,
  };
}

function ndjsonResponse(events: Array<{ type: string; data: unknown }>, opts?: { delayMs?: number }) {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    async start(controller) {
      for (const ev of events) {
        if (opts?.delayMs) await new Promise((r) => setTimeout(r, opts.delayMs));
        controller.enqueue(encoder.encode(JSON.stringify(ev) + '\n'));
      }
      controller.close();
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { 'content-type': 'application/x-ndjson' },
  });
}

describe('live search cache, deduplication and isolation', () => {
  const mockFetch = vi.mocked(hubFetch);

  beforeEach(() => {
    mockFetch.mockReset();
    setApiAccount(1);
    invalidateCache();
    queryClient.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('canonicalizes whitespace and case for cache hits', async () => {
    const out = makeSearchOut('Кино');
    const sources: SourceStatus[] = [{ service: 'deezer', state: 'ready' }];
    mockFetch.mockResolvedValueOnce(
      ndjsonResponse([
        { type: 'sources', data: sources },
        { type: 'done', data: out },
      ]),
    );

    const updates1: SearchSnapshot[] = [];
    await searchLive('Кино', 'catalog', (s) => updates1.push(s), new AbortController().signal);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(updates1.at(-1)?.data).toEqual(out);

    const updates2: SearchSnapshot[] = [];
    await searchLive('  кино   ', 'catalog', (s) => updates2.push(s), new AbortController().signal);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(updates2).toHaveLength(1);
    expect(updates2[0].data).toEqual(out);
  });

  it('deduplicates concurrent identical streams and aborts only when all subscribers abort', async () => {
    const out = makeSearchOut('Radiohead');
    let releaseSecond!: () => void;
    const waitSecond = new Promise<void>((r) => {
      releaseSecond = r;
    });
    let aborted = false;

    mockFetch.mockImplementationOnce((_url, init) => {
      const signal = init?.signal as AbortSignal | undefined;
      signal?.addEventListener('abort', () => {
        aborted = true;
      });
      const encoder = new TextEncoder();
      const stream = new ReadableStream<Uint8Array>({
        async start(controller) {
          controller.enqueue(encoder.encode(JSON.stringify({ type: 'sources', data: [{ service: 'deezer', state: 'searching' }] }) + '\n'));
          await waitSecond;
          if (!signal?.aborted) {
            controller.enqueue(encoder.encode(JSON.stringify({ type: 'source', data: { service: 'deezer', state: 'ready' } }) + '\n'));
            controller.enqueue(encoder.encode(JSON.stringify({ type: 'done', data: out }) + '\n'));
            controller.close();
          }
        },
      });
      return Promise.resolve(new Response(stream, { status: 200, headers: { 'content-type': 'application/x-ndjson' } }));
    });

    const ctl1 = new AbortController();
    const ctl2 = new AbortController();
    const s1: SearchSnapshot[] = [];
    const s2: SearchSnapshot[] = [];

    const p1 = searchLive('radiohead', 'catalog', (s) => s1.push(s), ctl1.signal);
    const p2 = searchLive('RADIOHEAD', 'catalog', (s) => s2.push(s), ctl2.signal);
    expect(mockFetch).toHaveBeenCalledTimes(1);

    // Aborting first subscriber must NOT abort the shared stream while second is active.
    ctl1.abort();
    await expect(p1).rejects.toThrow();
    expect(aborted).toBe(false);

    releaseSecond();
    await p2;
    expect(s2.at(-1)?.data).toEqual(out);
  });

  it('isolates cache across accounts and provider settings changes', async () => {
    const out1 = makeSearchOut('Account 1');
    const out2 = makeSearchOut('Account 2');
    const out3 = makeSearchOut('After Settings');

    mockFetch
      .mockResolvedValueOnce(ndjsonResponse([{ type: 'sources', data: [{ service: 'deezer', state: 'ready' }] }, { type: 'done', data: out1 }]))
      .mockResolvedValueOnce(ndjsonResponse([{ type: 'sources', data: [{ service: 'deezer', state: 'ready' }] }, { type: 'done', data: out2 }]))
      .mockResolvedValueOnce(ndjsonResponse([{ type: 'sources', data: [{ service: 'spotify', state: 'ready' }] }, { type: 'done', data: out3 }]));

    setApiAccount(10);
    await searchLive('muse', 'catalog', () => {}, new AbortController().signal);
    expect(peekCache<SearchSnapshot>(searchCacheKey('muse', 'catalog'))?.data).toEqual(out1);

    // Account switch must never serve Account 1's cached result.
    setApiAccount(20);
    expect(peekCache<SearchSnapshot>(searchCacheKey('muse', 'catalog'))).toBeUndefined();
    const acc2: SearchSnapshot[] = [];
    await searchLive('muse', 'catalog', (s) => acc2.push(s), new AbortController().signal);
    expect(acc2.at(-1)?.data).toEqual(out2);

    // Changing search/provider settings invalidates cache immediately.
    invalidateCache('/api/search');
    expect(peekCache<SearchSnapshot>(searchCacheKey('muse', 'catalog'))).toBeUndefined();
    const afterSettings: SearchSnapshot[] = [];
    await searchLive('muse', 'catalog', (s) => afterSettings.push(s), new AbortController().signal);
    expect(afterSettings.at(-1)?.data).toEqual(out3);
    expect(mockFetch).toHaveBeenCalledTimes(3);
  });

  it('does not return invalidated http cache entries from peekCache', async () => {
    const out = makeSearchOut('Before invalidate');
    mockFetch.mockResolvedValueOnce(
      ndjsonResponse([{ type: 'sources', data: [{ service: 'deezer', state: 'ready' }] }, { type: 'done', data: out }]),
    );
    await searchLive('linkin park', 'catalog', () => {}, new AbortController().signal);
    const key = searchCacheKey('linkin park', 'catalog');
    expect(peekCache(key)).toBeDefined();

    // Mark stale via TanStack invalidateQueries (as invalidateTrackEdited does).
    await queryClient.invalidateQueries({ queryKey: ['http'] });
    expect(peekCache(key)).toBeUndefined();
  });

  it('bypasses cache when fresh=true and shortens TTL for degraded provider errors', async () => {
    vi.useFakeTimers();
    const degraded = makeSearchOut('Partial', ['Spotify недоступен']);
    const freshOut = makeSearchOut('Fresh');
    mockFetch
      .mockResolvedValueOnce(
        ndjsonResponse([
          { type: 'sources', data: [{ service: 'deezer', state: 'ready' }, { service: 'spotify', state: 'error' }] },
          { type: 'done', data: degraded },
        ]),
      )
      .mockResolvedValueOnce(
        ndjsonResponse([
          { type: 'sources', data: [{ service: 'deezer', state: 'ready' }, { service: 'spotify', state: 'ready' }] },
          { type: 'done', data: freshOut },
        ]),
      );

    await searchLive('degraded', 'catalog', () => {}, new AbortController().signal);
    const key = searchCacheKey('degraded', 'catalog');
    expect(peekCache(key)).toBeDefined();

    // Degraded result expires after 15s (not 3 min).
    vi.advanceTimersByTime(16_000);
    expect(peekCache(key)).toBeUndefined();

    // Fresh reload bypasses cache immediately.
    const updates: SearchSnapshot[] = [];
    await searchLive('degraded', 'catalog', (s) => updates.push(s), new AbortController().signal, { fresh: true });
    expect(updates.at(-1)?.data).toEqual(freshOut);
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it('keeps local track index cached via WeakMap and searches 5000 tracks quickly', () => {
    const tracks: TrackOut[] = Array.from({ length: 5000 }, (_, i) => ({
      ref: `dz:${i}`,
      title: i === 2500 ? 'Группа крови' : `Track Title ${i}`,
      artist: i === 2500 ? 'Кино' : `Artist ${i % 200}`,
      artists: [i === 2500 ? 'Кино' : `Artist ${i % 200}`],
      album_title: `Album ${i % 50}`,
      duration_s: 180,
      cover_url: null,
    } as TrackOut));

    const idx1 = getTrackIndex(tracks);
    const idx2 = getTrackIndex(tracks);
    expect(idx1).toBe(idx2);

    const t0 = performance.now();
    const hits = searchTrackIndex(idx1, 'Группа кровы');
    const dt = performance.now() - t0;
    expect(hits[0]?.index).toBe(2500);
    expect(dt).toBeLessThan(100);
  });
});
