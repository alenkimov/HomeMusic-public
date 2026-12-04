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
    },
    slow,
  };
  const json = JSON.stringify(body);
  // a beacon goes even as the page is put away
  if (navigator.sendBeacon?.('/api/system/client-startup', new Blob([json], { type: 'application/json' }))) return;
  void hubFetch('/api/system/client-startup', {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: json, credentials: 'include',
  }).catch(() => {});
}

let sent = false;
function once() {
  if (sent) return;
  sent = true;
  report();
}

// after the first seconds, or when the app is put away sooner (a phone stops a page's timers in the background:
// an app closed in ten seconds never told)
if (__HM_BUILD__ !== 'dev') {
  window.setTimeout(once, REPORT_AFTER_MS);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') once(); });
  window.addEventListener('pagehide', once);
}
