// How long each page takes to fill after it is opened (a tab, a playlist, an artist…), sent to the Hub's log by ten or
// as the app is put away (`/api/system/client-pages`): what to make faster, told by the device itself.
//
// A visit starts as the address names another page (a query typed in the search is the same page): its steps are ms
// from then — what the device kept shown (`kept`), the Hub's first answer (`hub`), its last within the first seconds
// (`settled`) — and the slowest requests asked meanwhile. The pages read through `useHubQuery` say when data came.
import { hubFetch } from './reach';
import { ROUTE_EVENT } from './router';

const WINDOW_MS = 15_000;
const BATCH = 10;
type Visit = { page: string; at: number; kept?: number; hub?: number; settled?: number };

let visit: Visit | null = null;
const done: Record<string, unknown>[] = [];

/** The page an address names, the one of many it is not: `/artist/:id`, `/album/:id`. */
function pageOf(hash: string): string {
  const path = (hash.replace(/^#/, '') || '/').split('?')[0];
  return path.split('/').map((part) => (/\d|:|%3A|^[0-9a-f-]{16,}$/i.test(part) ? ':id' : part)).join('/') || '/';
}

/** What `useHubQuery` got for the page on screen: the device's copy, or the Hub's answer. */
export function pageData(from: 'kept' | 'hub') {
  if (!visit) return;
  const ms = Math.round(performance.now() - visit.at);
  if (ms > WINDOW_MS) return;
  if (from === 'kept') visit.kept ??= ms;
  else {
    visit.hub ??= ms;
    visit.settled = ms;
  }
}

function finish() {
  if (!visit) return;
  const { at, ...steps } = visit;
  const slow = (performance.getEntriesByType('resource') as PerformanceResourceTiming[])
    .filter((r) => r.startTime >= at && r.startTime < at + WINDOW_MS && r.name.includes('/api/'))
    .sort((a, b) => b.duration - a.duration)
    .slice(0, 3)
    .map((r) => {
      const url = new URL(r.name);
      return [pageOf('#' + url.pathname) + (url.search ? '?…' : ''), Math.round(r.duration)];
    });
  done.push({ ...steps, slow });
  visit = null;
  if (done.length >= BATCH) flush();
}

function flush() {
  if (!done.length) return;
  const json = JSON.stringify({ pages: done.splice(0) });
  if (navigator.sendBeacon?.('/api/system/client-pages', new Blob([json], { type: 'application/json' }))) return;
  void hubFetch('/api/system/client-pages', { method: 'POST', headers: { 'content-type': 'application/json' }, body: json, credentials: 'include' }).catch((e) => console.debug('page timing beacon failed', e));
}

function onRoute() {
  const page = pageOf(window.location.hash);
  if (visit?.page === page) return; // the same page, its query rewritten
  finish();
  visit = { page, at: performance.now() };
}

if (__HM_BUILD__ !== 'dev') {
  visit = { page: pageOf(window.location.hash), at: 0 }; // the app's own opening: from the tap
  window.addEventListener('hashchange', onRoute);
  window.addEventListener(ROUTE_EVENT, onRoute);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'hidden') return;
    finish();
    flush();
  });
}
