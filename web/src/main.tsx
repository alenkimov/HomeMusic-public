import { startupStep } from './lib/startup';
import './lib/pageTiming';
import { QueryClientProvider } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { ErrorBoundary, reloadOnStaleChunk } from './components/ErrorBoundary';
import { queryClient } from './lib/queryClient';
import '@fontsource-variable/inter';
import './lib/noZoom';
import './lib/smartShuffle';
import './lib/netNotice';
import { startUpdateWatcher } from './lib/update';
import './index.css';

// When a new server deploy replaces JS chunks while a tab is open, Vite fires `vite:preloadError`.
window.addEventListener('vite:preloadError', (ev) => {
  if (reloadOnStaleChunk(ev.payload)) ev.preventDefault();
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
