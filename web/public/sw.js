/* HomeMusic service worker: app shell cache, Web Share Target, and what plays and shows without
   the network (`src/lib/offline.ts`): the audio kept for offline, the lists and covers read lately.
   BUILD_ID is stamped by vite.config.ts at build time. */
const BUILD_ID = '__BUILD_ID__';
// when this worker woke, and how long its last opening of the app took, step by step (epoch ms): the page asks for
// it and tells the Hub's log (`src/lib/startup.ts`) — on a phone the app's page waited seconds for the worker
const WOKE = Date.now();
/* The app's page, this build's, written into the worker as it is built (`vite.config.ts`): given at once, without
   opening the worker's store — on a phone Safari took a second and more to open it on waking, however little was in
   it. Not built (the dev server): the page kept in the store. */
const SHELL_HTML = '__SHELL_HTML__';
const BUILT = !SHELL_HTML.startsWith('__');
let opened = null;
const SHELL = `hm-shell-${BUILD_ID}`;
const ASSETS = 'hm-assets-v1'; // hashed file names: safe to keep across builds
// Kept across builds, and filled by the page (`src/lib/offline.ts`) as well as here:
const AUDIO = 'hm-audio-v1'; // tracks kept for offline before they were files: left for the page to move (`src/lib/offline.ts`)
const WAVE_AUDIO = 'hm-wave-audio-v1'; // separate from manually saved lists
const HEARD = 'hm-heard-v1'; // tracks heard lately (`src/lib/heard.ts`): played from here when the page says so (`heard=1`)
const API = 'hm-api-v1'; // the last answer of the Hub to what a page reads: shown when the Hub cannot be reached
/* Covers are not kept here: the Hub gives them for a year as they are (`immutable`), the browser's own cache keeps
   them. Kept here they came to ten thousand on a phone, and a worker woken with that many waited seconds on Safari
   before it gave the app its page. The old store goes (`housekeeping`). */
const IMG_GONE = 'hm-img-v1';
/* A network that is there but does not carry (a VPN that does not connect, a train): what a page lists is shown as it
   was last answered after this long, the network's answer still taken when it comes. */
const SLOW_NETWORK_MS = 3000;
/* The answers of the Hub kept, at the most: the newest (a copy is put anew each time it is read). */
const API_MAX = 400;
/* What a page reads to draw the library: kept as last answered, for when there is no network. Not what must be live
   (downloads, the search of the catalog, events) nor what is asked once (the admin's pages). */
const KEPT = ['/api/auth/me', '/api/playlists', '/api/nd/', '/api/for-you', '/api/tags', '/api/starred', '/api/stats/counts',
  '/api/lyrics', '/api/mixes/today', '/api/plays/history', '/api/library/version-labels'];
const NOT_KEPT = ['/api/lyrics/candidates', '/api/lyrics/search', '/api/lyrics/probe', '/api/lyrics/sources', '/api/lyrics/settings', '/api/lyrics/translators'];
const audioKey = (ref) => `${self.location.origin}/api/listen/stream?ref=${encodeURIComponent(ref)}`;
/* Caddy on the VPS answers for a Hub it cannot reach (the computer or the tunnel is down) with 502/503/504 and
   without the Hub's mark: that is no answer. The Hub's own 502 (a catalog behind it did not answer) is one. */
const UNREACHABLE = new Set([502, 503, 504]);
const fromGateway = (res) => UNREACHABLE.has(res.status) && !res.headers.has('x-homemusic-hub');
const SHELL_URLS = ['/', '/manifest.webmanifest', '/icons/icon.svg', '/icons/icon-192.png'];

/* Cache Storage on iOS WebKit can enter a broken state (`TypeError: Internal error`) after heavy storage pressure.
   Every cache access goes through these guards so audio streaming and API requests still fall back to live network. */
async function safeOpen(name) {
  try {
    return await caches.open(name);
  } catch (e) {
    return null;
  }
}

async function safeMatch(cacheName, key) {
  try {
    const cache = await caches.open(cacheName);
    return (await cache.match(key)) || null;
  } catch (e) {
    return null;
  }
}

// Same layout as src/lib/shareStore.ts
const SHARE_DB = 'homemusic-share';
const SHARE_STORE = 'shares';
const SHARE_KEY = 'pending';

self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const shell = await caches.open(SHELL);
      await shell.addAll(SHELL_URLS);
      // Precache the hashed bundles referenced by index.html so the shell works offline right away.
      try {
        const html = await (await shell.match('/')).text();
        const urls = [...new Set([...html.matchAll(/(?:src|href)="(\/assets\/[^"]+)"/g)].map((m) => m[1]))];
        const assets = await caches.open(ASSETS);
        await assets.addAll(urls);
      } catch (e) {
        /* best effort */
      }
      await self.skipWaiting();
    })(),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      // only the old builds' shells here: what is big goes later (`housekeeping`) — fetches wait for the activation
      for (const key of await caches.keys()) if (key.startsWith('hm-shell-') && key !== SHELL) await caches.delete(key);
      await self.clients.claim();
    })(),
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return; // the catalogs' pictures come through the Hub (`/api/covers`)

  if (req.method === 'POST' && url.pathname === '/share-target') {
    event.respondWith(handleShare(req));
    return;
  }
  if (req.method !== 'GET') return;
  if (url.pathname === '/api/listen/stream') {
    event.respondWith(audio(req, url));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    housekeeping(event);
    // covers: the browser's own cache (see `IMG_GONE`)
    if (url.pathname === '/api/covers' || /\/cover(\/|$)/.test(url.pathname)) return;
    if (KEPT.some((x) => url.pathname.startsWith(x)) && !NOT_KEPT.some((x) => url.pathname.startsWith(x)))
      networkFirst(event, API, req.url, (res) => (res.headers.get('content-type') || '').includes('json'), SLOW_NETWORK_MS);
    return;
  }
  if (url.pathname === '/healthz') return;

  if (url.pathname.startsWith('/assets/')) {
    event.respondWith(asset(req));
    return;
  }
  if (req.mode === 'navigate' || url.pathname === '/' || url.pathname === '/index.html') {
    event.respondWith(shell(req));
    return;
  }
  if (SHELL_URLS.includes(url.pathname) || url.pathname.startsWith('/icons/')) {
    event.respondWith(staleWhileRevalidate(req, SHELL));
  }
});

/* What makes the worker slow to wake on a phone goes, once a waking, some seconds after the app opened — never while
   it opens: the old store of covers, the Hub's answers past `API_MAX` (the oldest first), stores of names no longer
   used. */
let housekept = false;
function housekeeping(event) {
  if (housekept) return;
  housekept = true;
  event.waitUntil(new Promise((resolve) => setTimeout(resolve, 15000)).then(async () => {
    const used = new Set([SHELL, ASSETS, AUDIO, WAVE_AUDIO, HEARD, API]);
    for (const key of await caches.keys()) if (!used.has(key)) await caches.delete(key);
    const api = await caches.open(API);
    const keys = await api.keys();
    for (const req of keys.slice(0, Math.max(0, keys.length - API_MAX))) await api.delete(req);
  }).catch(() => {}));
}

/* Every page of the app is the same index.html, kept as '/' by this worker's build: opened from the device at once,
   without asking the network — on a phone without it a request often does not fail but hangs (Wi-Fi without the
   internet, a weak signal), and the app stayed a black screen for as long. The shell kept is never another build's:
   its scripts are this build's, kept with it (`install`); a new build comes with its own worker, which the page
   waits for before it reloads into it (`src/lib/update.ts`). Nothing kept yet (the first visit): the network. */
async function shell(req) {
  const asked = Date.now();
  if (BUILT) {
    opened = { woke: WOKE, asked, open: asked, found: Date.now(), hit: true };
    return new Response(SHELL_HTML, { headers: { 'content-type': 'text/html; charset=utf-8' } });
  }
  let hit = null;
  let open = Date.now();
  try {
    const cache = await caches.open(SHELL);
    open = Date.now();
    hit = await cache.match('/');
  } catch (e) {
    hit = null;
  }
  opened = { woke: WOKE, asked, open, found: Date.now(), hit: !!hit };
  return hit || fetch(req);
}

/* An app's file (hashed: the same name, the same file for good): the browser's own cache first — the Hub gives them
   for a year (`hub/app/main.py`, `ForGood`), so it answers at once, network or not, without the worker's store,
   slow to open on a phone. The store (filled on `install`) where the browser has no copy and the network fails or
   hangs. */
async function asset(req) {
  const net = fetch(req);
  const kept = () => safeMatch(ASSETS, req);
  try {
    const res = await Promise.race([net, new Promise((resolve) => setTimeout(resolve, 2000, null))]);
    if (res && res.ok) return res;
    return (await kept()) || (res ?? (await net));
  } catch (e) {
    const hit = await kept();
    if (hit) return hit;
    throw e;
  }
}

async function staleWhileRevalidate(req, cacheName) {
  const cache = await safeOpen(cacheName);
  let hit = null;
  if (cache) {
    try {
      hit = await cache.match(req);
    } catch (e) {
      hit = null;
    }
  }
  const net = fetch(req)
    .then((res) => {
      if (res.ok && cache) cache.put(req, res.clone()).catch(() => {});
      return res;
    })
    .catch(() => hit);
  return hit || net;
}

/* A track heard lately plays from this device when the page asks for it (`heard=1`: it knows the copy is still the
   track's file), and a wave's reserve; any other goes to the Hub. (A track kept for offline the page plays from its
   file.) A player asks for a part of the file (`Range`): it gets that part (206), cut from the copy kept whole. */
async function audio(req, url) {
  // After a decode error the player needs the Hub's compatible stream, including for every Range request.
  if (url.searchParams.get('fresh') === '1' || req.headers.get('x-homemusic-prefetch') === '1') return fetch(req);
  const ref = url.searchParams.get('ref');
  const expectedAudio = url.searchParams.get('audio_ref');
  const valid = (res) => res && (!expectedAudio || res.headers.get('x-homemusic-audio-ref') === expectedAudio);
  const wave = url.searchParams.get('wave');
  const reserved = wave ? await safeMatch(WAVE_AUDIO, url.href) : null;
  // a track kept for offline the page plays from its file (`src/lib/deviceFiles.ts`), not by this address
  const kept = reserved;
  const heard = !valid(kept) && ref && url.searchParams.get('heard') === '1'
    ? await safeMatch(HEARD, audioKey(ref)) : null;
  const found = valid(kept) ? kept : valid(heard) ? heard : null;
  // a copy in a format the page says it cannot play (`cant`: Ogg Opus kept on an iPhone before the Hub served it
  // otherwise) is not played: the Hub's answer is, in a format it plays
  const hit = found && !cantPlay(found, url) ? found : null;
  if (!hit) return fetch(req);
  let blob;
  try {
    blob = await hit.blob();
  } catch (e) {
    return fetch(req);
  }
  const size = blob.size;
  const type = hit.headers.get('content-type') || 'audio/mpeg';
  const base = { 'content-type': type, 'accept-ranges': 'bytes', 'cache-control': 'no-store', 'x-homemusic-offline': '1' };
  const m = /^bytes=(\d*)-(\d*)$/.exec(req.headers.get('range') || '');
  if (!m || (!m[1] && !m[2])) return new Response(blob, { status: 200, headers: { ...base, 'content-length': String(size) } });
  let start = m[1] ? Number(m[1]) : Math.max(0, size - Number(m[2]));
  let end = m[1] && m[2] ? Math.min(Number(m[2]), size - 1) : size - 1;
  if (start >= size || start > end) return new Response(null, { status: 416, headers: { ...base, 'content-range': `bytes */${size}` } });
  return new Response(blob.slice(start, end + 1, type), {
    status: 206,
    headers: { ...base, 'content-range': `bytes ${start}-${end}/${size}`, 'content-length': String(end - start + 1) },
  });
}

function cantPlay(copy, url) {
  const type = (copy.headers.get('content-type') || '').split(';')[0].trim().toLowerCase();
  const format = ({
    'audio/ogg': 'ogg', 'audio/opus': 'ogg', 'audio/webm': 'webm', 'audio/flac': 'flac',
  })[type];
  return !!format && (url.searchParams.get('cant') || '').split(',').includes(format);
}

/* The copy, said to be one (`x-homemusic-kept`): the page learns from it that the Hub did not answer
   (`src/lib/reach.ts`). */
function marked(hit) {
  const headers = new Headers(hit.headers);
  headers.set('x-homemusic-kept', '1');
  return new Response(hit.body, { status: hit.status, statusText: hit.statusText, headers });
}

/* The network's answer, and a copy of it kept under `key`; the copy instead when the network fails, is a gateway
   that cannot reach the Hub, or — given `waitMs` — is late (the answer still goes into the copy when it comes).
   Nothing kept: whatever the network gives. Used for the app shell and for what a page reads of the library. */
function networkFirst(event, cacheName, key, keep, waitMs = Infinity) {
  const cache = safeOpen(cacheName);
  const kept = async () => {
    try {
      const c = await cache;
      const hit = c ? await c.match(key) : null;
      return hit ? marked(hit) : null;
    } catch (e) {
      return null;
    }
  };
  const net = fetch(event.request);
  // registered first: the copy is cloned before the page reads the body
  const stored = net.then(async (res) => {
    if (!res.ok || !keep(res)) return;
    const c = await cache;
    if (c) await c.put(key, res.clone());
  });
  event.waitUntil(stored.catch(() => {}));
  event.respondWith(
    (async () => {
      let timer;
      const late = waitMs === Infinity ? new Promise(() => {}) : new Promise((resolve) => (timer = setTimeout(resolve, waitMs, null)));
      let res;
      try {
        res = await Promise.race([net, late]);
      } catch (e) {
        const hit = await kept();
        if (hit) return hit;
        throw e;
      } finally {
        clearTimeout(timer);
      }
      if (res === null) return (await kept()) || net;
      if (fromGateway(res)) return (await kept()) || res;
      return res;
    })(),
  );
}

// The page says when the account leaves: what was read for it is not shown to the next one.
self.addEventListener('message', (event) => {
  // which build's shell this worker opens: the page waits for the new one before it reloads (`src/lib/update.ts`)
  if (event.data && event.data.type === 'hm-build' && event.ports[0]) event.ports[0].postMessage(BUILD_ID);
  if (event.data && event.data.type === 'hm-opened' && event.ports[0]) event.ports[0].postMessage(opened);
  if (event.data && event.data.type === 'hm-forget') event.waitUntil(Promise.all([caches.delete(API), caches.delete(AUDIO), caches.delete(HEARD)]));
});

// --- Web Share Target ------------------------------------------------------------------------------

function openShareDb() {
  return new Promise((resolve, reject) => {
    const r = indexedDB.open(SHARE_DB, 1);
    r.onupgradeneeded = () => r.result.createObjectStore(SHARE_STORE);
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => reject(r.error);
  });
}

async function handleShare(req) {
  try {
    const form = await req.formData();
    const files = form.getAll('files').filter((f) => f && typeof f === 'object' && 'size' in f && f.size > 0);
    const payload = {
      files,
      title: String(form.get('title') || ''),
      text: String(form.get('text') || ''),
      url: String(form.get('url') || ''),
      ts: Date.now(),
    };
    const db = await openShareDb();
    await new Promise((resolve, reject) => {
      const tx = db.transaction(SHARE_STORE, 'readwrite');
      tx.objectStore(SHARE_STORE).put(payload, SHARE_KEY);
      tx.oncomplete = resolve;
      tx.onerror = () => reject(tx.error);
    });
    db.close();
    return Response.redirect('/#/share', 303);
  } catch (e) {
    // Could not store locally: let the server-side fallback handle it next time.
    return Response.redirect('/#/share', 303);
  }
}
