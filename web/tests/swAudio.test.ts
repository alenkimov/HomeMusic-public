import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';
import { describe, expect, it } from 'vitest';

const here = dirname(fileURLToPath(import.meta.url));
const worker = readFileSync(join(here, '../public/sw.js'), 'utf8');
const origin = 'https://hub.test';

function stream(cacheName: string, contentType: string) {
  let onFetch: ((event: { request: Request; respondWith: (p: Promise<Response>) => void }) => void) | undefined;
  const requests: Request[] = [];
  const cached = () => new Response('cached bytes', { headers: { 'content-type': contentType } });
  runInNewContext(worker, {
    Request,
    Response,
    Headers,
    URL,
    self: {
      location: { origin },
      addEventListener(name: string, callback: typeof onFetch) {
        if (name === 'fetch') onFetch = callback;
      },
    },
    caches: {
      open: async (name: string) => ({ match: async () => (name === cacheName ? cached() : undefined) }),
      match: async (_: unknown, options?: { cacheName?: string }) => (options?.cacheName === cacheName ? cached() : undefined),
    },
    fetch: async (request: Request) => {
      requests.push(request);
      return new Response('server bytes', { status: 206, headers: { 'content-type': 'audio/mp4' } });
    },
  });
  return async (query: string) => {
    const request = new Request(`${origin}/api/listen/stream?ref=lib%3A1&${query}`, {
      headers: { range: 'bytes=0-1' },
    });
    let response: Promise<Response> | undefined;
    onFetch?.({ request, respondWith: (result) => { response = result; } });
    return { response: await response, requests };
  };
}

describe('service worker audio caches', () => {
  for (const [cache, mode] of [
    ['hm-heard-v1', 'heard=1&'],
    ['hm-wave-audio-v1', 'wave=1&'],
  ] as const) {
    it(`serves range from ${cache} and bypasses it on fresh retry`, async () => {
      const play = stream(cache, 'audio/mp4');
      const normal = await play(`${mode}cant=ogg&can=opus-mp4`);
      expect(normal.response?.status).toBe(206);
      expect(await normal.response?.text()).toBe('ca');
      expect(normal.requests).toHaveLength(0);

      const retry = await play(`${mode}cant=ogg%2Cwebm%2Cflac&fresh=1`);
      expect(await retry.response?.text()).toBe('server bytes');
      expect(retry.requests).toHaveLength(1);
      expect(retry.requests[0].headers.get('range')).toBe('bytes=0-1');
    });
  }

  it('skips a legacy audio/opus cache entry when the player cannot play Ogg', async () => {
    const { response, requests } = await stream('hm-heard-v1', 'audio/opus')('heard=1&cant=ogg');
    expect(await response?.text()).toBe('server bytes');
    expect(requests).toHaveLength(1);
  });

  it('does not serve the retired hm-audio-v1 Cache Storage bucket (offline files live in OPFS)', async () => {
    const { response, requests } = await stream('hm-audio-v1', 'audio/mp4')('cant=ogg&can=opus-mp4');
    expect(await response?.text()).toBe('server bytes');
    expect(requests).toHaveLength(1);
  });

  it('falls back to live network for audio and API when Cache Storage throws TypeError Internal error', async () => {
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
        if (request.url.includes('/api/listen/stream')) {
          return new Response('live audio', { status: 206, headers: { 'content-type': 'audio/mp4' } });
        }
        return new Response(JSON.stringify({ songs: [] }), { status: 200, headers: { 'content-type': 'application/json' } });
      },
    });

    const run = async (path: string) => {
      let response: Promise<Response> | undefined;
      onFetch?.({
        request: new Request(`${origin}${path}`),
        respondWith: (p) => { response = p; },
        waitUntil: () => {},
      });
      return await response;
    };

    const audioRes = await run('/api/listen/stream?ref=lib%3A1&heard=1');
    expect(audioRes?.status).toBe(206);
    expect(await audioRes?.text()).toBe('live audio');

    const apiRes = await run('/api/nd/liked');
    expect(apiRes?.status).toBe(200);
    expect(await apiRes?.json()).toEqual({ songs: [] });
    expect(requests).toEqual(['/api/listen/stream', '/api/nd/liked']);
  });
});
