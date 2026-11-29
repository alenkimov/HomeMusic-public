const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const { runInNewContext } = require('node:vm');

const worker = readFileSync(join(__dirname, '../public/sw.js'), 'utf8');
const origin = 'https://hub.test';

function stream(cacheName, contentType) {
  let onFetch;
  const requests = [];
  const cached = () => new Response('cached bytes', { headers: { 'content-type': contentType } });
  runInNewContext(worker, {
    Request, Response, Headers, URL,
    self: {
      location: { origin },
      addEventListener(name, callback) { if (name === 'fetch') onFetch = callback; },
    },
    caches: {
      open: async (name) => ({ match: async () => name === cacheName ? cached() : undefined }),
      match: async (_, options) => options.cacheName === cacheName ? cached() : undefined,
    },
    fetch: async (request) => {
      requests.push(request);
      return new Response('server bytes', { status: 206, headers: { 'content-type': 'audio/mp4' } });
    },
  });
  return async (query) => {
    const request = new Request(`${origin}/api/listen/stream?ref=lib%3A1&${query}`, {
      headers: { range: 'bytes=0-1' },
    });
    let response;
    onFetch({ request, respondWith: (result) => { response = result; } });
    return { response: await response, requests };
  };
}

for (const [cache, mode] of [['hm-audio-v1', ''], ['hm-heard-v1', 'heard=1&'], ['hm-wave-audio-v1', 'wave=1&']]) {
  test(`a playback retry bypasses ${cache} and forwards the requested range`, async () => {
    const play = stream(cache, 'audio/mp4'); // old copies of AAC and Opus in MP4 have the same header
    const normal = await play(`${mode}cant=ogg&can=opus-mp4`);
    assert.equal(normal.response.status, 206);
    assert.equal(await normal.response.text(), 'ca');
    assert.equal(normal.requests.length, 0);

    const retry = await play(`${mode}cant=ogg%2Cwebm%2Cflac&fresh=1`);
    assert.equal(await retry.response.text(), 'server bytes');
    assert.equal(retry.requests.length, 1);
    assert.equal(retry.requests[0].headers.get('range'), 'bytes=0-1');
  });
}

test('a legacy audio/opus cache entry is skipped when the player cannot play Ogg', async () => {
  const { response, requests } = await stream('hm-audio-v1', 'audio/opus')('cant=ogg');
  assert.equal(await response.text(), 'server bytes');
  assert.equal(requests.length, 1);
});
