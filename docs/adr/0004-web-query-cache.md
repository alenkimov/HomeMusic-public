# Use TanStack Query for Web server state and cache invalidation

Status — Accepted

## Context

The Web frontend fetches Hub endpoints through a custom `useAsync` hook (`web/src/lib/hooks.ts`, 141 call sites) paired with a 3-minute `Map` cache in `web/src/api/http.ts` and an IndexedDB snapshot store (`web/src/lib/lastStore.ts`) that paints lists immediately on cold start before the Hub responds.

Cross-screen refreshes rely on ad-hoc `window` events (`hm:track-edited`, `hm:hub-favorite`, `hm:for-you-seen`, `hm:selections-changed`, `hm:telegram-link`) and per-component `useCoalesced` / `useHubEvent` wiring. Because each `useAsync` instance owns independent React state:

- Mounting the same endpoint in multiple components (for example, `Sidebar` and `LikedPage` reading `/api/navidrome/liked`) duplicates network requests and diverges on local updates.
- Every page manually re-implements SSE invalidation, 3-second quiet-refresh throttling, abort handling, and `setData` optimistic patches.
- Data invalidation events are untyped strings on `window`, making it hard to trace which mutations refresh which screens.

## Decision

Adopt `@tanstack/react-query` (v5) as the single server-state cache for the Web app:

1. **Hierarchical query keys (`web/src/lib/queryKeys.ts`)**: define typed key factories per domain (`['library', 'liked']`, `['library', 'playlists']`, `['catalog', 'album', ref]`, `['tidy', 'proposals', tab, fix]`, etc.). Request deduplication, `AbortSignal` forwarding, background refetching, and `staleTime` / `gcTime` replace both `useAsync` and the `Map` cache in `web/src/api/http.ts`.
2. **Replace data `window` events with cache invalidation**: replace `hm:track-edited`, `hm:hub-favorite`, `hm:for-you-seen`, `hm:selections-changed`, and `hm:telegram-link` with targeted `queryClient.invalidateQueries({ queryKey })` calls (and `setQueryData` where instant optimistic patches are needed). Keep the four non-cache UI/lifecycle signals (`hm:route`, `hm:focus-search`, `hm:resume`, `hm:unauthorized`) as lightweight navigation/session hooks.
3. **Central SSE invalidation bridge**: route `hubEvents` (`library`, `import`, `tidy`, `recording`, `search_history`, `reconnect`) through one coalescing bridge into `queryClient.invalidateQueries` (preserving the 3-second burst coalescing during bulk transfers so a thousand-track import triggers one refetch instead of a thousand).
4. **Preserve instant cold-start snapshots (`lastStore.ts`)**: keep the account-scoped, `__HM_BUILD__`-stamped IndexedDB store for heavy lists (`liked`, `playlists`, `selections`, etc.) via a thin helper that seeds query cache entries asynchronously on cold start and persists fresh responses without dumping the whole cache into a single `localStorage` blob.
5. **Account switch isolation**: call `queryClient.cancelQueries()` and `queryClient.clear()` in `App.tsx` alongside `setApiAccount` and `forgetLast` so data never leaks across accounts.

### Alternatives considered

- **SWR**: smaller bundle (~4 kB vs ~13 kB gzipped), but lacks native `AbortSignal` cancellation per query, requires custom key-matcher functions for hierarchical prefix invalidation, and has weaker mutation / optimistic-update / multi-observer cache primitives.
- **Keep and extend `useAsync`**: zero new dependency, but requires re-implementing request deduplication, shared observer cache, garbage collection, and typed prefix invalidation — duplicating what TanStack Query already solves and maintains.

## Consequences

- Adds `@tanstack/react-query` (~13 kB gzipped) to `web/package.json`.
- Duplicate concurrent requests across `Sidebar`, `App`, and pages collapse into a single in-flight request; optimistic updates (`setQueryData`) become consistent across all mounted observers.
- `useAsync` and the 5 data-invalidation `window` events can be removed once all call sites migrate (migrated incrementally domain-by-domain with unit tests for query keys, SSE coalescing, and account-switch clearing).
- NDJSON streaming endpoints with live per-source progress (`useLiveSearch`, `useSourceRequest`) keep their streaming state hook on top of `progressRequest` while writing their final snapshot into the query cache for instant back-navigation.

[Async hooks](../../web/src/lib/hooks.ts) · [Cold-start snapshots](../../web/src/lib/lastStore.ts) · [HTTP transport](../../web/src/api/http.ts)
