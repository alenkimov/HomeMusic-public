import { createContext, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react';
import { api } from '../api/client';
import type { TrackOut } from '../api/types';
import { useDesktop } from '../lib/desktop';
import { isCommittedEnter } from '../lib/keys';
import { getSavedListSearch, setSavedListSearch } from '../lib/listSearchStore';
import { primeMobileSearchFocus } from '../lib/mobileSearch';
import { useRoute } from '../lib/router';
import { getTrackIndex, normalizeSearchText, searchTrackIndex } from '../lib/trackSearch';
import { Icon } from './Icon';
import { MobileSearchDock } from './MobileSearchDock';

/** Provided by `ListBar` on phones so `SearchFieldView` mounts through the unified bottom `MobileSearchDock`
 * (native Swift UIKit Liquid Glass on iPhone, matching bottom dock on Android). */
export const SearchDockContext = createContext(false);

/** A row the search of a list found: its place in the whole list, whether it came from a ranked search query,
 * and (when matched in lyrics) the matching line. */
export interface Found {
  index: number;
  line?: string;
  /** True when produced by a text search (preserve relevance order instead of re-sorting by added/plays). */
  ranked?: boolean;
}

/** Options for `useSearchField` and `useListSearch`. */
export interface SearchFieldOptions {
  /** Keep the typed query active as a filter when closing/submitting the input dock instead of clearing it. */
  keepQueryOnClose?: boolean;
}

/** The search of a list, as its bar (`ListBar`) shows it. */
export interface ListSearch {
  /** the rows to show (null: no search — the whole list) */
  found: Found[] | null;
  open: boolean;
  /** a phone's search takes the whole top of the page: the head of the list steps aside for what is found */
  alone: boolean;
  q?: string;
  keepQueryOnClose?: boolean;
  show: () => void;
  close: () => void;
  clear?: () => void;
  dismiss?: () => void;
  /** the field itself, for the bar */
  field: ReactNode;
  renderField?: (count?: number | null, onTab?: () => boolean) => ReactNode;
}

function SearchFieldView({
  inputRef,
  open,
  focusSeq,
  q,
  setQ,
  placeholder,
  count,
  onClose,
  onSubmit,
  onTab,
}: {
  inputRef: RefObject<HTMLInputElement | null>;
  open: boolean;
  focusSeq: number;
  q: string;
  setQ: (v: string) => void;
  placeholder: string;
  count?: number | null;
  onClose: () => void;
  onSubmit?: () => void;
  onTab?: () => boolean;
}) {
  const inDock = useContext(SearchDockContext);

  useLayoutEffect(() => {
    if (inDock || !open || focusSeq === 0) return;
    const el = inputRef.current;
    if (!el) return;
    el.focus({ preventScroll: true });
    if (el.value) el.select();
  }, [inDock, open, focusSeq, inputRef]);

  if (inDock) {
    return (
      <MobileSearchDock
        open={open}
        value={q}
        onChange={setQ}
        onSubmit={onSubmit}
        placeholder={placeholder}
        count={count}
        focusSeq={focusSeq}
        autoFocus
        onClose={onClose}
      />
    );
  }

  return (
    <search
      className="flex h-10 min-w-0 flex-1 items-center gap-2 rounded-xl bg-fg/10 pl-3 pr-1"
    >
      <Icon name="search" size={18} className="shrink-0 text-muted" />
      <input
        ref={inputRef}
        type="search"
        enterKeyHint="search"
        autoCorrect="off"
        autoCapitalize="none"
        spellCheck={false}
        value={q}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Tab' && !e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey && !e.nativeEvent.isComposing && onTab?.()) {
            e.preventDefault();
            return;
          }
          if (!isCommittedEnter(e)) return;
          e.preventDefault();
          e.currentTarget.blur();
          onSubmit?.();
        }}
        placeholder={placeholder}
        aria-label={placeholder}
        className="min-w-0 flex-1 bg-transparent text-[15px] outline-none placeholder:text-dim [&::-webkit-search-cancel-button]:hidden"
      />
      {q.trim() && count !== null && count !== undefined && (
        <span className="shrink-0 text-xs tabular-nums text-muted">{count}</span>
      )}
      <button
        type="button"
        aria-label={q ? 'Стереть' : 'Закрыть поиск'}
        title={q ? 'Стереть' : 'Закрыть поиск'}
        onClick={() => {
          if (!q) return onClose();
          setQ('');
          inputRef.current?.focus({ preventScroll: true });
        }}
        className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-muted hover:text-fg"
      >
        <Icon name="x" size={16} />
      </button>
    </search>
  );
}

/** The field of a bar's search, and what is typed in it: the magnifier of the bar or Ctrl+F (instead of the browser's
 * own find, which sees only the rows on the page) opens it in the bar itself; Esc closes it and clears it. What is
 * searched, and how, is the page's: a list of tracks looks through its own rows (`useListSearch`), «История» asks the
 * Hub. `field(count)`: the field, with how many were found. */
export function useSearchField(
  placeholder: string,
  persistKey?: string,
  initialOpen = false,
  options?: SearchFieldOptions,
): {
  q: string;
  open: boolean;
  alone: boolean;
  keepQueryOnClose: boolean;
  show: () => void;
  close: () => void;
  clear: () => void;
  dismiss: () => void;
  field: (count?: number | null, onTab?: () => boolean) => ReactNode;
} {
  const keepQueryOnClose = Boolean(options?.keepQueryOnClose);
  const desktop = useDesktop();
  const route = useRoute();
  const storageKey = persistKey ?? route.path;
  const [trackedKey, setTrackedKey] = useState(storageKey);
  const [open, setOpen] = useState(() => initialOpen || (!keepQueryOnClose && Boolean(getSavedListSearch(storageKey))));
  const [q, setQState] = useState(() => getSavedListSearch(storageKey));
  const [focusSeq, setFocusSeq] = useState(() => (initialOpen ? 1 : 0));
  const input = useRef<HTMLInputElement>(null);

  if (trackedKey !== storageKey) {
    setTrackedKey(storageKey);
    const restored = getSavedListSearch(storageKey);
    setQState(restored);
    setOpen(initialOpen || (!keepQueryOnClose && Boolean(restored)));
    setFocusSeq(initialOpen ? 1 : 0);
  }

  const setQ = (next: string) => {
    setQState(next);
    setSavedListSearch(storageKey, next);
  };

  const show = () => {
    if (!desktop) {
      primeMobileSearchFocus();
      window.scrollTo(0, 0); // what is found starts right under the bar
    }
    setOpen(true);
    setFocusSeq((n) => n + 1);
    if (input.current) {
      input.current.focus({ preventScroll: true });
      input.current.select();
    }
  };
  const clear = () => {
    setQ('');
  };
  const dismiss = () => {
    input.current?.blur();
    setOpen(false);
  };
  const close = () => {
    input.current?.blur();
    setOpen(false);
    setQ('');
  };
  const onExit = keepQueryOnClose ? dismiss : close;

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.code === 'KeyF') {
        e.preventDefault();
        show();
      } else if (e.key === 'Escape' && open) onExit();
    };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, desktop, storageKey, keepQueryOnClose]);

  const field = (count?: number | null, onTab?: () => boolean) => (
    <SearchFieldView
      inputRef={input}
      open={open}
      focusSeq={focusSeq}
      q={q}
      setQ={setQ}
      placeholder={placeholder}
      count={count}
      onClose={onExit}
      onSubmit={keepQueryOnClose ? dismiss : undefined}
      onTab={onTab}
    />
  );
  return { q, open, alone: open && !desktop, keepQueryOnClose, show, close, clear, dismiss, field };
}

/** The search inside a list of tracks (a playlist, «Любимое»): instant normalized + fuzzy + translit/layout search
 * over title/artist/album ranked by relevance, plus lyrics matches (`/api/lyrics/search`) appended below so metadata
 * results never jump. */
export function useListSearch(
  tracks: readonly TrackOut[],
  placeholder = 'Название, исполнитель или строчка',
  persistKey?: string,
  options?: SearchFieldOptions,
): ListSearch {
  const f = useSearchField(placeholder, persistKey, false, options);
  const raw = f.q.trim();
  // Build/fetch the search index lazily only when the user actually opens list search.
  const indexed = useMemo(() => (f.open || raw ? getTrackIndex(tracks) : null), [f.open, raw, tracks]);
  const [inLyrics, setInLyrics] = useState<Map<string, string>>(new Map());
  const needle = normalizeSearchText(raw);
  const searchable = needle.length >= 2 || Array.from(needle).some((ch) => ch.charCodeAt(0) >= 0x2e80);
  const [lyricsNeedle, setLyricsNeedle] = useState(needle);
  if (lyricsNeedle !== needle) {
    setLyricsNeedle(needle);
    if (inLyrics.size) setInLyrics(new Map());
  }

  // inside the lyrics: asked of the Hub shortly after typing pauses, aborting stale requests
  useEffect(() => {
    if (!searchable) return;
    const ctl = new AbortController();
    const timer = window.setTimeout(() => {
      api.lyricsSearch(needle, ctl.signal)
        .then((hits) => {
          if (ctl.signal.aborted) return;
          const m = new Map<string, string>();
          for (const h of hits) {
            if (h.nd_song_id) m.set(h.nd_song_id, h.line);
            if (h.ref) m.set(h.ref, h.line);
          }
          setInLyrics(m);
        })
        .catch(() => {
          if (!ctl.signal.aborted) setInLyrics(new Map());
        });
    }, 150);
    return () => {
      window.clearTimeout(timer);
      ctl.abort();
    };
  }, [needle, searchable]);

  const found = useMemo<Found[] | null>(() => {
    if (!raw || !indexed) return null;
    const primary = searchTrackIndex(indexed, raw);
    const seen = new Set<number>();
    const out: Found[] = [];
    for (const hit of primary) {
      seen.add(hit.index);
      out.push({ index: hit.index, ranked: true });
    }
    if (inLyrics.size) {
      tracks.forEach((t, index) => {
        if (seen.has(index)) return;
        const line = (t.nd_song_id && inLyrics.get(t.nd_song_id)) ?? inLyrics.get(t.ref);
        if (line !== undefined && line !== null) out.push({ index, line, ranked: true });
      });
    }
    return out;
  }, [tracks, indexed, raw, inLyrics]);

  return {
    found,
    open: f.open,
    alone: f.alone,
    q: f.q,
    keepQueryOnClose: f.keepQueryOnClose,
    show: f.show,
    close: f.close,
    clear: f.clear,
    dismiss: f.dismiss,
    field: f.field(found?.length),
    renderField: f.field,
  };
}
