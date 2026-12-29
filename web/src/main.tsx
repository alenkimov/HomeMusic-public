import { startupStep } from './lib/startup';
import './lib/pageTiming';
import { QueryClientProvider } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { ErrorBoundary } from './components/ErrorBoundary';
import { queryClient } from './lib/queryClient';
import '@fontsource-variable/inter';
import './lib/noZoom';
import './lib/pwaWindow';
import './lib/scrollTrap';
import './lib/smartShuffle';
import './lib/artistShuffle';
import './lib/netNotice';
import { initBootAppHandoff } from './lib/appHandoff';
import { startUpdateWatcher } from './lib/update';
import './index.css';

// Show focus rings only during actual keyboard navigation (Tab / menu arrows), never after clicks, taps, or window switches.
const rootEl = document.documentElement;
window.addEventListener(
  'keydown',
  (e) => {
    if (
      e.key === 'Tab' ||
      ((e.key === 'ArrowUp' || e.key === 'ArrowDown' || e.key === 'ArrowLeft' || e.key === 'ArrowRight') &&
        e.target instanceof Element &&
        e.target.closest('[role="menu"], [role="tablist"], [role="radiogroup"]'))
    ) {
      rootEl.dataset.kbd = '1';
    }
  },
  { capture: true, passive: true },
);
window.addEventListener(
  'pointerdown',
  () => {
    delete rootEl.dataset.kbd;
  },
  { capture: true, passive: true },
);

// Convert clean deep-link URLs (`/invite/CODE`, `/open?...`) into hash routes while keeping root `/`.
const bootPathname = window.location.pathname;
const bootSearch = window.location.search;
const bootHash = window.location.hash;
if (!window.location.hash) {
  const { pathname, search } = window.location;
  if (pathname !== '/' && pathname !== '/index.html') {
    window.history.replaceState(window.history.state, '', `/#${pathname}${search}`);
  } else if (search) {
    const invite = new URLSearchParams(search).get('invite')?.trim();
    if (invite) window.history.replaceState(window.history.state, '', `/#/invite/${encodeURIComponent(invite)}`);
  }
}
initBootAppHandoff({
  pathname: bootPathname,
  search: bootSearch,
  hash: bootHash,
  origin: window.location.origin,
});

// Every entry gets an index so the in-app "back" button knows when to stop (see lib/router).
if (!window.history.state || typeof (window.history.state as { idx?: unknown }).idx !== 'number') {
  window.history.replaceState({ idx: 0 }, '');
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <App />
      </QueryClientProvider>
    </ErrorBoundary>
  </StrictMode>,
);

startUpdateWatcher();
startupStep('rendered');

if ('serviceWorker' in navigator && (import.meta.env.PROD || import.meta.env.VITE_SW === '1')) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch((e) => console.warn('service worker registration failed', e));
  });
}
