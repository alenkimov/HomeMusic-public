// A tiny hash router: FastAPI only has to serve index.html, everything after "#" is client side.
import { useRef, createContext, useContext, useEffect, useMemo, useSyncExternalStore, type AnchorHTMLAttributes, type MouseEvent } from 'react';
import { isDesktop } from './desktop';
import { isDismissEntry } from './backDismiss';

/** Fired by `navigate()` (pushState does not fire `hashchange`). */
export const ROUTE_EVENT = 'hm:route';

function subscribe(cb: () => void) {
  window.addEventListener('hashchange', cb);
  window.addEventListener(ROUTE_EVENT, cb);
  return () => {
    window.removeEventListener('hashchange', cb);
    window.removeEventListener(ROUTE_EVENT, cb);
  };
}

const getHash = () => window.location.hash;

export interface Route {
  /** Path without the leading "#", e.g. "/album/dz:123". */
  path: string;
  query: URLSearchParams;
  /** Full hash target ("/search?q=x"), usable as `navigate()` argument. */
  full: string;
}

export function parseHash(hash: string): Route {
  const raw = hash.replace(/^#/, '') || '/';
  const qi = raw.indexOf('?');
  const path = (qi >= 0 ? raw.slice(0, qi) : raw) || '/';
  const query = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : '');
  return { path, query, full: raw };
}

export function useRoute(): Route {
  const background = useContext(RouteBackground);
  const hash = useSyncExternalStore(subscribe, getHash, getHash);
  return useMemo(() => background ?? parseHash(hash), [background, hash]);
}

export const RouteBackground = createContext<Route | null>(null);

// history.state.idx counts in-app entries so "back" never leaves the app.
type HistoryEntry = { idx?: number; background?: string };
const idx = (): number => {
  if (typeof window === 'undefined' || !window.history) return 0;
  const st = window.history.state as HistoryEntry | null;
  return typeof st?.idx === 'number' ? st.idx : 0;
};

let maxIdx = idx();
const syncMaxIdx = () => {
  const cur = idx();
  if (cur > maxIdx) maxIdx = cur;
};

const scrollByIdx = new Map<number, number>();
if (typeof window !== 'undefined') {
  window.addEventListener('popstate', syncMaxIdx);
  window.addEventListener('hashchange', () => {
    syncMaxIdx();
    const saved = scrollByIdx.get(idx());
    if (saved !== undefined) {
      requestAnimationFrame(() => window.scrollTo(0, saved));
    }
  });
}

export interface HistoryNavSnapshot {
  canBack: boolean;
  canForward: boolean;
}

const SERVER_NAV: HistoryNavSnapshot = { canBack: false, canForward: false };
let cachedNav: HistoryNavSnapshot = SERVER_NAV;

export function historyNavSnapshot(): HistoryNavSnapshot {
  const cur = typeof window !== 'undefined' ? idx() : 0;
  if (cur > maxIdx) maxIdx = cur;
  const canBack = cur > 0;
  const canForward = cur < maxIdx;
  if (cachedNav.canBack !== canBack || cachedNav.canForward !== canForward) {
    cachedNav = { canBack, canForward };
  }
  return cachedNav;
}

function subscribeNav(cb: () => void) {
  window.addEventListener('hashchange', cb);
  window.addEventListener('popstate', cb);
  window.addEventListener(ROUTE_EVENT, cb);
  return () => {
    window.removeEventListener('hashchange', cb);
    window.removeEventListener('popstate', cb);
    window.removeEventListener(ROUTE_EVENT, cb);
  };
}

export function useHistoryNav() {
  const snap = useSyncExternalStore(subscribeNav, historyNavSnapshot, () => SERVER_NAV);
  return useMemo(
    () => ({
      canBack: snap.canBack,
      canForward: snap.canForward,
      back: () => {
        if (idx() > 0) window.history.back();
      },
      forward: () => {
        if (idx() < maxIdx) window.history.forward();
      },
    }),
    [snap.canBack, snap.canForward],
  );
}

export function resetHistoryNavForTests() {
  maxIdx = typeof window !== 'undefined' ? idx() : 0;
  cachedNav = SERVER_NAV;
}

export function backgroundRoute(): Route | null {
  const background = (window.history.state as HistoryEntry | null)?.background;
  return background ? parseHash(background) : null;
}

type NavigationOptions = { replace?: boolean; overlay?: boolean };
export function navigate(to: string, opts: NavigationOptions = {}) {
  const target = '#' + to;
  if (opts.replace) {
    window.history.replaceState({ idx: idx() }, '', target);
    maxIdx = Math.max(maxIdx, idx());
  } else if (isDismissEntry()) {
    // gone to from what was open over the page (a line of a menu): the page takes the place of its entry — its
    // «назад» goes back to the page it was opened on, not to the same page without the menu
    const cur = idx();
    scrollByIdx.set(Math.max(0, cur - 1), window.scrollY);
    const state: HistoryEntry = { idx: cur };
    if (opts.overlay) state.background = getHash();
    window.history.replaceState(state, '', target);
    maxIdx = Math.max(maxIdx, cur);
  } else if (window.location.hash !== target) {
    const cur = idx();
    scrollByIdx.set(cur, window.scrollY);
    for (const key of scrollByIdx.keys()) {
      if (key > cur) scrollByIdx.delete(key);
    }
    const state: HistoryEntry = { idx: cur + 1 };
    if (opts.overlay) state.background = getHash();
    window.history.pushState(state, '', target);
    maxIdx = cur + 1;
  } else {
    return;
  }
  window.dispatchEvent(new Event(ROUTE_EVENT));
  if (!opts.overlay) window.scrollTo(0, 0);
}

/** Steps back through in-app history (Spotify-style), falling back to a logical parent on direct deep links. */
export function goBack(fallback: string) {
  if (idx() > 0) window.history.back();
  else navigate(fallback === '/library' && isDesktop() ? '/home' : fallback, { replace: true });
}

/** Collapsing the player restores the page underneath, including its filters and scroll. */
export function closePlayer(fallback: string) {
  if (idx() > 0) window.history.back();
  else navigate(fallback, { replace: true });
}

/** Match "/album/:ref" against a path. Returns decoded params or null. */
export function matchPath(pattern: string, path: string): Record<string, string> | null {
  const ps = pattern.split('/').filter(Boolean);
  const xs = path.split('/').filter(Boolean);
  if (ps.length !== xs.length) return null;
  const params: Record<string, string> = {};
  for (let i = 0; i < ps.length; i++) {
    const p = ps[i];
    if (p.startsWith(':')) {
      try {
        params[p.slice(1)] = decodeURIComponent(xs[i]);
      } catch {
        params[p.slice(1)] = xs[i];
      }
    } else if (p !== xs[i]) {
      return null;
    }
  }
  return params;
}

type LinkProps = Omit<AnchorHTMLAttributes<HTMLAnchorElement>, 'href'> & NavigationOptions & { to: string };

export function Link({ to, replace, overlay, onClick, ...rest }: LinkProps) {
  const timer = useRef<number | undefined>(undefined);
  const cancel = () => window.clearTimeout(timer.current);
  useEffect(() => cancel, [to]);
  const eligible = /^\/(?:(?:playlist|(?:lib\/)?(?:artist|album))\/[^/?#]+|liked|playlists)$/.test(to);
  const warm = () => {
    cancel();
    void import('./prefetch').then(
      (m) => (eligible ? m.warmRoute(to) : m.warmChunk(to)),
      (e) => console.debug('route prefetch skipped', e),
    );
  };
  const schedule = () => {
    cancel();
    timer.current = window.setTimeout(warm, 110);
  };
  const handle = (e: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(e);
    if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    navigate(to, { replace, overlay });
  };
  return <a href={'#' + to} onClick={handle} {...rest}
    onPointerEnter={(e) => {
      rest.onPointerEnter?.(e);
      if (e.pointerType === 'mouse') schedule();
    }}
    onPointerLeave={(e) => { cancel(); rest.onPointerLeave?.(e); }}
    onFocus={(e) => { rest.onFocus?.(e); if (e.currentTarget.matches(':focus-visible')) schedule(); }}
    onBlur={(e) => { cancel(); rest.onBlur?.(e); }}
    onPointerDown={(e) => {
      rest.onPointerDown?.(e);
      if (e.isPrimary && e.button === 0 && !e.defaultPrevented) warm();
    }}
  />;
}

export const enc = encodeURIComponent;

export const artistPath = (artist: { hub_artist_id?: number | null; ref: string }) =>
  `/artist/${enc(artist.hub_artist_id ?? artist.ref)}`;

export const albumPath = (album: { release_id?: number | null; ref: string }) =>
  `/album/${enc(album.release_id ?? album.ref)}`;

/** Fired right before `useCanonicalPath` replaces a redirecting path (e.g. `/lib/album/:id` -> `/album/:releaseId`),
 *  so tab history never stays pointed at a route that immediately bounces elsewhere. */
export const CANONICAL_EVENT = 'hm:canonical-replace';

export function useCanonicalPath(from: string, path?: string) {
  const background = useContext(RouteBackground);
  useEffect(() => {
    if (background) return;
    const current = parseHash(window.location.hash);
    if (!path || current.path === path) return;
    try {
      // A response can arrive after the user has already followed another link.
      if (decodeURIComponent(current.path) !== decodeURIComponent(from)) return;
    } catch {
      return;
    }
    const query = current.query.toString();
    const target = query ? `${path}?${query}` : path;
    window.dispatchEvent(new CustomEvent(CANONICAL_EVENT, { detail: { from: current.full, to: target } }));
    navigate(target, { replace: true });
  }, [background, from, path]);
}
