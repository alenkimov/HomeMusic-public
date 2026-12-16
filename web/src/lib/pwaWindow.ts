/** Enforce Spotify-like minimum window dimensions (800×600) when running as an installed desktop PWA.
 * Regular browser tabs ignore `window.resizeTo`, where the CSS min-width/min-height floor takes over. */
const MIN_WIDTH = 800;
const MIN_HEIGHT = 600;
const DEBOUNCE_MS = 140;

if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
  const isStandaloneDesktop = () =>
    (window.matchMedia('(display-mode: standalone)').matches ||
      window.matchMedia('(display-mode: window-controls-overlay)').matches) &&
    window.matchMedia('(hover: hover) and (pointer: fine)').matches;

  let timer: number | undefined;
  const clamp = () => {
    if (!isStandaloneDesktop()) return;
    const minW = Math.min(MIN_WIDTH, window.screen.availWidth || MIN_WIDTH);
    const minH = Math.min(MIN_HEIGHT, window.screen.availHeight || MIN_HEIGHT);
    const targetW = Math.max(window.outerWidth, minW);
    const targetH = Math.max(window.outerHeight, minH);
    if (targetW !== window.outerWidth || targetH !== window.outerHeight) {
      try {
        window.resizeTo(targetW, targetH);
      } catch (e) {
        console.debug('pwaWindow resizeTo blocked', e);
      }
    }
  };

  const schedule = () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(clamp, DEBOUNCE_MS);
  };

  window.addEventListener('resize', schedule, { passive: true });
  window.addEventListener('load', clamp, { once: true });
}
