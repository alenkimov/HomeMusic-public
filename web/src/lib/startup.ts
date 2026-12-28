// How long the app took to open, step by step, sent to the Hub's log once per opening (`/api/system/client-startup`):
// what a phone shows (the app opening in seconds) and a computer does not, told by the phone itself.
//
// The steps are ms since the tap that opened the app (`performance.timeOrigin`): the page's own answer (from the
// device or the network), its script running, the app on screen, whom it opened for, the first lists — from the
// device and from the Hub; and the requests of the first seconds that took longest.
import { hubFetch } from './reach';

const REPORT_AFTER_MS = 15_000;
const steps: Record<string, number> = {};

/** A step of the opening, the first time it is reached. */
export function startupStep(name: string) {
  if (!(name in steps)) steps[name] = Math.round(performance.now());
}

startupStep('script');

/** What the service worker says of the app's opening: when it woke, was asked for the page, opened its store and
 * found the page there — ms since the tap, as the steps are (`public/sw.js`, `shell`). */
function workerSteps(): Promise<Record<string, number | boolean>> {
  const worker = navigator.serviceWorker?.controller;
  if (!worker) return Promise.resolve({});
  return new Promise((resolve) => {
    const channel = new MessageChannel();
    const timer = window.setTimeout(() => resolve({}), 2000);
    channel.port1.onmessage = (e) => {
      window.clearTimeout(timer);
      const o = e.data as { woke: number; asked: number; open: number; found: number; hit: boolean } | null;
      const at = (t: number) => Math.round(t - performance.timeOrigin);
      resolve(o ? { sw_woke: at(o.woke), sw_asked: at(o.asked), sw_store_open: at(o.open), sw_page_found: at(o.found), sw_hit: o.hit } : {});
    };
    worker.postMessage({ type: 'hm-opened' }, [channel.port2]);
  });
}

/** How many entries each of the app's stores on the device holds (`public/sw.js`): covers, the Hub's answers, the
 * tracks kept. */
async function storeSizes(): Promise<Record<string, number | string>> {
  if (typeof caches === 'undefined') return {};
  const out: Record<string, number | string> = {};
  let names: string[];
  try {
    names = await caches.keys();
  } catch (e) {
    out.stores = e instanceof Error ? `${e.name} ${e.message}`.slice(0, 80) : String(e);
    return out;
  }
  for (const name of names) {
    const key = `store ${name.replace(/^hm-/, '')}`;
    // Listing retired audio Cache Storage buckets can crash iOS WebKit's StorageManager/NetworkProcess,
    // poisoning both Cache Storage and OPFS for the rest of the session — never enumerate them.
    if (name === 'hm-audio-v1' || name === 'hm-heard-v1' || name === 'hm-wave-audio-v1') {
      out[key] = 'skipped';
      continue;
    }
    try {
      out[key] = (await (await caches.open(name)).keys()).length;
    } catch (e) {
      out[key] = e instanceof Error ? `${e.name} ${e.message}`.slice(0, 80) : String(e);
    }
  }
  return out;
}

// the worker's steps read at once — cheap, and the report may be sent as the page is put away, with no time to ask;
// the stores counted apart, and told in a line of their own when done: counting them took longer than the app was
// open on a phone, and the report waited for it in vain
let extra: Record<string, number | boolean | string> = {};
void workerSteps().then((sw) => { extra = { ...extra, ...sw }; });

/** A line of its own in the Hub's log, beside the report (`/api/system/client-startup`). */
function tell(steps: Record<string, number | boolean | string>) {
  const json = JSON.stringify({ steps: { ...steps, build: __HM_BUILD__ }, slow: [] });
  if (!navigator.sendBeacon?.('/api/system/client-startup', new Blob([json], { type: 'application/json' }))) {
    void hubFetch('/api/system/client-startup', { method: 'POST', headers: { 'content-type': 'application/json' }, body: json, credentials: 'include' }).catch((e) => console.debug('startup beacon failed', e));
  }
}

/** What the app found as it opened, told with the steps (what is on the device: `lib/offline.ts`); found after the
 * report was sent (a phone takes its time going through thousands of kept tracks), told in a line of its own. */
export function startupFacts(facts: Record<string, number | boolean | string>) {
  if (sent) tell(facts);
  else extra = { ...extra, ...facts };
}
if (typeof window !== 'undefined' && typeof window.setTimeout === 'function') {
  window.setTimeout(() => {
    const started = performance.now();
    storeSizes().then(
      (sizes) => tell({ ...sizes, stores_counted_in: Math.round(performance.now() - started) }),
      (e: unknown) => tell({ stores_failed: (e instanceof Error ? `${e.name} ${e.message}` : String(e)).slice(0, 200) }),
    );
  }, 8000);
}

function report() {
  const nav = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined;
  const paint = Object.fromEntries(performance.getEntriesByType('paint').map((p) => [p.name, Math.round(p.startTime)]));
  const slow = (performance.getEntriesByType('resource') as PerformanceResourceTiming[])
    .filter((r) => r.startTime < REPORT_AFTER_MS)
    .sort((a, b) => b.duration - a.duration)
    .slice(0, 10)
    .map((r) => [r.name.replace(location.origin, '').slice(0, 80), Math.round(r.startTime), Math.round(r.duration), r.transferSize]);
  const body = {
    steps: {
      ...steps,
      page_answered: nav ? Math.round(nav.responseEnd) : null,
      page_from_device: nav ? nav.transferSize === 0 : null,
      dom_ready: nav ? Math.round(nav.domContentLoadedEventEnd) : null,
      first_paint: paint['first-paint'] ?? null,
      first_content: paint['first-contentful-paint'] ?? null,
      worker: !!navigator.serviceWorker?.controller,
      installed: window.matchMedia('(display-mode: standalone)').matches || (navigator as { standalone?: boolean }).standalone === true,
      online: navigator.onLine,
      build: __HM_BUILD__,
      ...extra,
    },
    slow,
  };
  const json = JSON.stringify(body);
  // a beacon goes even as the page is put away
  if (navigator.sendBeacon?.('/api/system/client-startup', new Blob([json], { type: 'application/json' }))) return;
  void hubFetch('/api/system/client-startup', {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: json, credentials: 'include',
  }).catch((e) => console.debug('startup report failed', e));
}

let sent = false;
function once() {
  if (sent) return;
  sent = true;
  report();
}

// after the first seconds, or when the app is put away sooner (a phone stops a page's timers in the background:
// an app closed in ten seconds never told)
if (__HM_BUILD__ !== 'dev' && typeof window !== 'undefined' && typeof document !== 'undefined') {
  window.setTimeout(once, REPORT_AFTER_MS);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') once(); });
  window.addEventListener('pagehide', once);
}
