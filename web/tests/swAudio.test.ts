import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';
import { describe, expect, it, vi } from 'vitest';

const here = dirname(fileURLToPath(import.meta.url));
const worker = readFileSync(join(here, '../public/sw.js'), 'utf8');
const origin = 'https://hub.test';

describe('service worker', () => {
  it('passes /api/listen/stream straight through to the browser (all local audio lives in OPFS)', () => {
    let onFetch: ((event: { request: Request; respondWith: (p: Promise<Response>) => void; waitUntil: (p: Promise<unknown>) => void }) => void) | undefined;
    runInNewContext(worker, {
      Request,
      Response,
      Headers,
      URL,
      setTimeout,
      clearTimeout,
      self: {
        location: { origin },
        addEventListener(name: string, callback: typeof onFetch) {
          if (name === 'fetch') onFetch = callback;
        },
      },
      caches: {
        open: vi.fn(),
        match: vi.fn(),
        keys: vi.fn(async () => []),
        delete: vi.fn(async () => true),
      },
      fetch: vi.fn(),
    });

    const respondWith = vi.fn();
    onFetch?.({
      request: new Request(`${origin}/api/listen/stream?ref=lib%3A1`, { headers: { range: 'bytes=0-1023' } }),
      respondWith,
      waitUntil: vi.fn(),
    });
    expect(respondWith).not.toHaveBeenCalled();
  });

  it('falls back to live network for API calls when Cache Storage throws TypeError Internal error', async () => {
    let onFetch: ((event: { request: Request; respondWith: (p: Promise<Response>) => void; waitUntil: (p: Promise<unknown>) => void }) => void) | undefined;
    const requests: string[] = [];
    const broken = async () => { throw new TypeError('Internal error'); };
    runInNewContext(worker, {
      Request,
      Response,
      Headers,
      URL,
      setTimeout,
      clearTimeout,
      self: {
        location: { origin },
        addEventListener(name: string, callback: typeof onFetch) {
          if (name === 'fetch') onFetch = callback;
        },
      },
      caches: {
        open: broken,
        match: broken,
        keys: broken,
        delete: broken,
      },
      fetch: async (request: Request) => {
        requests.push(new URL(request.url).pathname);
        return new Response(JSON.stringify({ songs: [] }), { status: 200, headers: { 'content-type': 'application/json' } });
      },
    });

    let response: Promise<Response> | undefined;
    onFetch?.({
      request: new Request(`${origin}/api/nd/liked`),
      respondWith: (p) => { response = p; },
      waitUntil: () => {},
    });
    const apiRes = await response;
    expect(apiRes?.status).toBe(200);
    expect(await apiRes?.json()).toEqual({ songs: [] });
    expect(requests).toEqual(['/api/nd/liked']);
  });

  it('serves cached API snapshot with x-homemusic-kept when network fails offline', async () => {
    let onFetch: ((event: { request: Request; respondWith: (p: Promise<Response>) => void; waitUntil: (p: Promise<unknown>) => void }) => void) | undefined;
    const stored = new Map<string, Response>([
      [`${origin}/api/nd/liked`, new Response(JSON.stringify({ songs: [{ ref: 'lib:1' }] }), { status: 200, headers: { 'content-type': 'application/json' } })],
    ]);
    runInNewContext(worker, {
      Request,
      Response,
      Headers,
      URL,
      setTimeout,
      clearTimeout,
      self: {
        location: { origin },
        addEventListener(name: string, callback: typeof onFetch) {
          if (name === 'fetch') onFetch = callback;
        },
      },
      caches: {
        open: async () => ({
          match: async (k: string) => stored.get(k)?.clone(),
          put: async (k: string, v: Response) => { stored.set(k, v); },
          keys: async () => [],
          delete: async () => true,
        }),
        keys: async () => ['hm-api-v1'],
        delete: async () => true,
      },
      fetch: async () => { throw new TypeError('Failed to fetch'); },
    });

    let response: Promise<Response> | undefined;
    onFetch?.({
      request: new Request(`${origin}/api/nd/liked`),
      respondWith: (p) => { response = p; },
      waitUntil: () => {},
    });
    const res = await response;
    expect(res?.status).toBe(200);
    expect(res?.headers.get('x-homemusic-kept')).toBe('1');
    expect(await res?.json()).toEqual({ songs: [{ ref: 'lib:1' }] });
  });

  it('purges legacy audio and image Cache Storage buckets during housekeeping', async () => {
    let onFetch: ((event: { request: Request; respondWith: (p: Promise<Response>) => void; waitUntil: (p: Promise<unknown>) => void }) => void) | undefined;
    const deleted: string[] = [];
    const scheduled: (() => void)[] = [];
    runInNewContext(worker, {
      Request,
      Response,
      Headers,
      URL,
      setTimeout: (fn: () => void, ms: number) => {
        if (ms === 15000) scheduled.push(fn);
        return 1;
      },
      clearTimeout: () => {},
      self: {
        location: { origin },
        addEventListener(name: string, callback: typeof onFetch) {
          if (name === 'fetch') onFetch = callback;
        },
      },
      caches: {
        open: async () => ({ match: async () => undefined, put: async () => {}, keys: async () => [], delete: async () => true }),
        keys: async () => ['hm-shell-__BUILD_ID__', 'hm-assets-v1', 'hm-api-v1', 'hm-covers-v1', 'hm-audio-v1', 'hm-heard-v1', 'hm-wave-audio-v1', 'hm-img-v1'],
        delete: async (name: string) => { deleted.push(name); return true; },
      },
      fetch: async () => new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } }),
    });

    const waits: Promise<unknown>[] = [];
    onFetch?.({
      request: new Request(`${origin}/api/ping`),
      respondWith: () => {},
      waitUntil: (p) => { waits.push(p); },
    });
    expect(scheduled).toHaveLength(1);
    scheduled[0]();
    await Promise.all(waits);
    expect(deleted).toEqual(['hm-audio-v1', 'hm-heard-v1', 'hm-wave-audio-v1', 'hm-img-v1']);
  });

  it('caches versioned playlist and navidrome covers in hm-covers-v1 and serves them cache-first', async () => {
    let onFetch: ((event: { request: Request; respondWith: (p: Promise<Response>) => void; waitUntil: (p: Promise<unknown>) => void }) => void) | undefined;
    const stored = new Map<string, Response>();
    let networkCalls = 0;
    runInNewContext(worker, {
      Request,
      Response,
      Headers,
      URL,
      setTimeout: (fn: () => void) => { fn(); return 1; },
      clearTimeout: () => {},
      self: {
        location: { origin },
        addEventListener(name: string, callback: typeof onFetch) {
          if (name === 'fetch') onFetch = callback;
        },
      },
      caches: {
        open: async () => ({
          match: async (k: string) => stored.get(k)?.clone(),
          put: async (k: string, v: Response) => { stored.set(k, v); },
          keys: async () => [...stored.keys()],
          delete: async (k: string) => stored.delete(k),
        }),
        keys: async () => ['hm-covers-v1'],
        delete: async () => true,
      },
      fetch: async () => {
        networkCalls += 1;
        return new Response('jpeg-bytes', { status: 200, headers: { 'content-type': 'image/jpeg' } });
      },
    });

    const ask = async (path: string) => {
      let response: Promise<Response> | undefined;
      const waits: Promise<unknown>[] = [];
      onFetch?.({
        request: new Request(`${origin}${path}`),
        respondWith: (p) => { response = p; },
        waitUntil: (p) => { waits.push(p); },
      });
      const res = await response;
      await Promise.all(waits);
      return res;
    };

    const url = '/api/playlists/11/cover?v=95089bcbe30b&size=160';
    const first = await ask(url);
    expect(first?.status).toBe(200);
    expect(await first?.text()).toBe('jpeg-bytes');
    expect(networkCalls).toBe(1);

    const second = await ask(url);
    expect(second?.status).toBe(200);
    expect(await second?.text()).toBe('jpeg-bytes');
    expect(networkCalls).toBe(1); // served from hm-covers-v1 without hitting the Hub
  });
});
