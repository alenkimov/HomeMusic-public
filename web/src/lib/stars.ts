import { useEffect, useSyncExternalStore } from 'react';
import { ApiError, api } from '../api/client';
import { invalidateFavorite, onFavoriteChanged } from './queryClient';
import type { FavoriteSubject, FavoriteTarget, FavoriteType, StarIn, StarOut, StarredOut } from '../api/types';
import { typedFavoritesSupported } from './capabilities';
import { hubEvents } from './events';
import { readLast, writeLast } from './lastStore';
import { markQueued } from './listen';
import { newEventId, playEvent, routeContext } from './plays';
import { toast, toastError } from './ui';
import { keep as keepChange, onDropped, onSettled, waiting, waits, type Change } from './outbox';

export interface LikeTarget {
  targetType?: FavoriteType;
  /** a track: the Hub's id of it, if the Hub knows it — what a ♥ goes by first */
  trackId?: number | null;
  songId?: string | null;
  ndId?: string | null;
  ref?: string | null;
  data?: Record<string, unknown>;
}

type Decision = { liked: boolean; aliases: string[]; eventId?: string | null; acknowledgedAt?: number };
let snapshot = new Map<string, boolean>();
let own = new Map<string, boolean>();
let linkedAliases = new Map<string, string[]>();
const local = new Map<string, Decision>();
let likedCount: number | undefined;
export function useLikedCount() {
  return useSyncExternalStore(subscribe, () => likedCount);
}

const albumTargets = new Map<string, LikeTarget>();

function rememberAlbum(target: LikeTarget) {
  const keys = aliases(target);
  const old = keys.map((k) => albumTargets.get(k)).find(Boolean);
  const merged: LikeTarget = old
    ? {
        ...old,
        ...target,
        ref: target.ref ?? old.ref,
        ndId: target.ndId ?? old.ndId,
        data: target.data || old.data ? { ...(old.data ?? {}), ...(target.data ?? {}) } : undefined,
      }
    : target;
  for (const key of keys) albumTargets.set(key, merged);
}

/** Link a Navidrome album id with its canonical catalog release id (learned when /lib/album/:id resolves to /album/:releaseId)
 *  so AlbumPage shows the accurate heart state and unliking it also unstars the Navidrome album. */
export function linkAlbumAlias(ndId: string, releaseId: number | string) {
  const ndKey = typedKey('album', `nd:${ndId}`);
  const refKey = typedKey('album', `ref:${releaseId}`);
  const merged = [...new Set([ndKey, refKey, ...(linkedAliases.get(ndKey) ?? []), ...(linkedAliases.get(refKey) ?? [])])];
  if (merged.every((k) => linkedAliases.get(k)?.length === merged.length)) return;
  for (const key of merged) linkedAliases.set(key, merged);
  const existing = albumTargets.get(ndKey) ?? albumTargets.get(refKey);
  if (existing) {
    const updated: LikeTarget = { ...existing, ndId: existing.ndId ?? ndId, ref: existing.ref ?? String(releaseId) };
    for (const key of merged) albumTargets.set(key, updated);
  }
  emit();
}

export function useFavoriteAlbums() {
  useSyncExternalStore(subscribe, () => version);
  const seen = new Set<string>();
  const out: LikeTarget[] = [];
  for (const target of albumTargets.values()) {
    if (!isLiked(target)) continue;
    const keys = aliases(target);
    if (keys.some((k) => seen.has(k))) continue;
    for (const k of keys) seen.add(k);
    out.push(target);
  }
  return out;
}

function downloadAlbum(target: FavoriteTarget) {
  if (target.target_type === 'album' && target.ref && !target.nd_album_id) {
    void api.download({ album_ref: target.ref }).catch(toastError);
  }
}

const pendingRefs = new Set<string>();
const refSongs = new Map<string, string>();
const busy = new Set<string>();
// A failed/ambiguous delivery retries the exact same operation, never a new journal decision.
const retries = new Map<string, { eventId: string; ts: string; liked: boolean }>();
let version = 0;
let loadedAt = 0;
let hydrated = false;
let account: number | null = null;
let loading: Promise<void> | null = null;
let refreshAgain = false;
let acknowledged = 0;
let epoch = 0;
const subscribers = new Set<() => void>();
const REFRESH_MS = 30_000;

const typeOf = (t: LikeTarget) => t.targetType ?? 'track';
const typedKey = (type: FavoriteType, alias: string) => `${type}:${alias}`;
function aliases(t: LikeTarget): string[] {
  const id = t.ndId ?? t.songId ?? (typeOf(t) === 'track' && t.ref ? refSongs.get(t.ref) : undefined);
  const track = typeOf(t) === 'track' && t.trackId ? `t:${t.trackId}` : '';
  const direct = [track, t.ref ? `ref:${t.ref}` : '', id ? `nd:${id}` : ''].filter(Boolean).map((a) => typedKey(typeOf(t), a));
  return [...new Set(direct.flatMap((key) => [key, ...(linkedAliases.get(key) ?? [])]))];
}
function emit() {
  version++;
  for (const fn of subscribers) fn();
}
export function subscribeStars(fn: () => void) {
  subscribers.add(fn);
  return () => { subscribers.delete(fn); };
}
const subscribe = subscribeStars;
function subjectAliases(s: FavoriteSubject): string[] {
  return [...new Set([...(s.aliases ?? []), ...(s.ref ? [`ref:${s.ref}`] : []), ...(s.nd_id ? [`nd:${s.nd_id}`] : [])])]
    .map((a) => typedKey(s.target_type, a));
}

const FORCED_GAP_MS = 3000;
let answeredAt = 0;
let forcedLater: number | undefined;

function applyStarred(r: StarredOut, acknowledgedBeforeRequest?: number) {
  likedCount = r.liked_count ?? ((r.song_ids?.length ?? 0) + (r.refs?.length ?? 0));
  const next = new Map<string, boolean>();
  for (const [type, ids] of [['track', r.song_ids ?? []], ['album', r.album_ids ?? []], ['artist', r.artist_ids ?? []]] as const) {
    for (const id of ids) next.set(typedKey(type, `nd:${id}`), true);
  }
  for (const ref of r.refs ?? []) next.set(typedKey('track', `ref:${ref}`), true);
  const decisions = new Map<string, boolean>();
  const links = new Map<string, string[]>();
  for (const s of r.subjects ?? []) {
    const keys = subjectAliases(s);
    for (const key of keys) links.set(key, keys);
    for (const key of keys) (s.provenance === 'own' ? decisions : next).set(key, s.liked);
    if (acknowledgedBeforeRequest !== undefined && s.provenance === 'own') {
      for (const [key, value] of local) {
        if (!busy.has(key) && value.aliases.some((a) => keys.includes(a)) &&
          (value.eventId === s.event_id || (value.acknowledgedAt !== undefined && value.acknowledgedAt <= acknowledgedBeforeRequest))) local.delete(key);
      }
    }
  }
  snapshot = next;
  own = decisions;
  // Preserve any client-learned alias links (e.g. from NdAlbumPage -> release_id) merged with server links.
  for (const [key, prevGroup] of linkedAliases) {
    if (!key.startsWith('album:')) continue;
    const combined = [...new Set([...prevGroup, ...(links.get(key) ?? [])])];
    if (combined.length > 1) for (const k of combined) links.set(k, combined);
  }
  linkedAliases = links;
  // Rebuild albumTargets from the fresh server snapshot while preserving optimistic local likes.
  const localAlbums = new Map<string, LikeTarget>();
  for (const [k, v] of albumTargets) {
    if ([...local.values()].some((d) => d.liked && d.aliases.includes(k))) localAlbums.set(k, v);
  }
  albumTargets.clear();
  for (const subject of r.subjects ?? []) {
    if (subject.target_type === 'album' && subject.liked) {
      rememberAlbum({ targetType: 'album', ref: subject.ref, ndId: subject.nd_id, data: subject.target_data ?? undefined });
    }
  }
  for (const target of localAlbums.values()) rememberAlbum(target);
  showWaiting();
  emit();
}

/** Hydrate the last known starred snapshot from IndexedDB on cold start, then refresh from the Hub in the background. */
export function setStarsAccount(next: number | null) {
  if (next === account) return;
  account = next;
  if (next == null) return;
  const generation = epoch;
  void readLast(`sticky:${next}:starred`).then((kept) => {
    if (generation !== epoch || loadedAt > 0 || !kept || typeof kept !== 'object') return;
    hydrated = true;
    applyStarred(kept as StarredOut);
  });
  void refreshStars();
}

/** Own decisions (including unlike) override delayed Navidrome/import snapshots. */
function refreshStars(force = false): Promise<void> {
  if (loading) { if (force) refreshAgain = true; return loading; }
  if (!force && Date.now() - loadedAt < REFRESH_MS) return Promise.resolve();
  // asked again by every finished download of a transfer: not sooner than a few seconds after the last answer
  const wait = answeredAt + FORCED_GAP_MS - Date.now();
  if (force && wait > 0) {
    forcedLater ??= window.setTimeout(() => { forcedLater = undefined; void refreshStars(true); }, wait);
    return Promise.resolve();
  }
  const generation = epoch;
  const forAccount = account;
  const acknowledgedBeforeRequest = acknowledged;
  loading = api.starred().then((r) => {
    if (generation !== epoch) return;
    loadedAt = Date.now();
    hydrated = true;
    applyStarred(r, acknowledgedBeforeRequest);
    if (forAccount != null) void writeLast(`sticky:${forAccount}:starred`, r);
  }, () => { /* offline or logged out: keep the last known state */ }).finally(() => {
    loading = null;
    answeredAt = Date.now();
    if (refreshAgain) { refreshAgain = false; void refreshStars(true); }
  });
  return loading;
}

export function isLiked(t: LikeTarget): boolean {
  const keys = aliases(t);
  for (const decision of [...local.values()].reverse()) {
    if (decision.aliases.some((a) => keys.includes(a))) return decision.liked;
  }
  for (const key of keys) if (own.has(key)) return own.get(key)!;
  return keys.some((key) => snapshot.get(key)) || (typeOf(t) === 'track' && !!t.ref && pendingRefs.has(t.ref));
}
/** The likes have been read at least once. Before that «not liked» is not known — only not told yet: a page does
 * not show what it would have to take back a moment later (a «Подписаться» on an artist followed long ago). */
export function useLikesKnown(): boolean {
  useEffect(() => { void refreshStars(); }, []);
  return useSyncExternalStore(subscribe, () => loadedAt > 0 || hydrated);
}

export function useLiked(t: LikeTarget): boolean {
  useEffect(() => { void refreshStars(); }, []);
  return useSyncExternalStore(subscribe, () => isLiked(t));
}

function apiTarget(t: LikeTarget): FavoriteTarget {
  const type = typeOf(t);
  const linkedNd =
    type !== 'track'
      ? aliases(t)
          .find((k) => k.startsWith(`${type}:nd:`))
          ?.slice(`${type}:nd:`.length)
      : undefined;
  const id = t.ndId ?? t.songId ?? (type === 'track' && t.ref ? refSongs.get(t.ref) : undefined) ?? linkedNd;
  return {
    target_type: type, ref: t.ref, target_data: t.data,
    ...(type === 'track' && t.trackId ? { track_id: t.trackId } : {}),
    ...(id ? { [type === 'track' ? 'nd_song_id' : type === 'album' ? 'nd_album_id' : 'nd_artist_id']: id } : {}),
  };
}

/** ♥ on or off for several tracks at once (the selection bar, a drag down the hearts): one request for them all.
 * A request per track, all sent together, queued up at the Hub's single database writer and took every connection
 * it has — the whole service stood still. The hearts still change together, at once. Returns how many changed. */
export async function setLikes(list: readonly LikeTarget[], liked: boolean): Promise<number> {
  const generation = epoch;
  const todo = list.filter((t) => typeOf(t) === 'track' && isLiked(t) !== liked && aliases(t)[0] && !aliases(t).some((a) => busy.has(a)));
  if (!todo.length) return 0;
  const typed = (await typedFavoritesSupported()) ?? true; // no answer: the Hub is not there — the ♥s wait for it
  if (generation !== epoch) return 0;
  if (!typed) {  // an old Hub: one by one, as before
    let done = 0;
    for (const t of todo) {
      if (generation !== epoch) break;
      await toggleLike(t, true);
      done++;
    }
    return done;
  }
  const before = todo.map((t) => local.get(aliases(t)[0]));
  for (const t of todo) for (const a of aliases(t)) busy.add(a);
  const operation = newEventId();
  const ts = new Date().toISOString();
  for (const t of todo) local.set(aliases(t)[0], { liked, aliases: aliases(t), eventId: operation });
  emit();
  let done = 0;
  try {
    const context = routeContext();
    for (let i = 0; i < todo.length; i += 200) {
      const part = todo.slice(i, i + 200);
      const result = await api.star({ targets: part.map(apiTarget), unstar: !liked, event_id: i ? `${operation}-${i}` : operation, ts, client: 'pwa', context }, AbortSignal.timeout(120_000));
      if (generation !== epoch) return done;
      part.forEach((t, k) => local.set(aliases(t)[0], { liked, aliases: aliases(t), eventId: result.event_ids?.[k] ?? operation, acknowledgedAt: ++acknowledged }));
      if (!liked) for (const t of part) if (t.ref) pendingRefs.delete(t.ref);
      done += part.length;
    }
    invalidateFavorite({ star: liked });
    // the liked ones the library has not got are downloaded, as with a single ♥ — in one batch
    const refs = liked ? todo.filter((t) => !!t.ref && !t.ref.startsWith('nd:') && !apiTarget(t).nd_song_id).map((t) => t.ref!) : [];
    for (let i = 0; i < refs.length; i += 200) {
      if (generation !== epoch) return done;
      const part = refs.slice(i, i + 200);
      const fetching = await api.download({ track_refs: part }).then((r) => r.queued > 0 || r.expanding, () => false);
      if (fetching && generation === epoch) part.forEach(markQueued);
    }
  } catch (e) {
    if (generation !== epoch) return done;
    const rest = todo.slice(done);
    if (waits(e) && keepOffline(rest.map(aliases), liked, { targets: rest.map(apiTarget), unstar: !liked, event_id: `${operation}-w${done}`, ts, client: 'pwa', context: routeContext() })) {
      toast(liked ? 'Нет связи с сервером — добавлю в «Любимое», когда он будет доступен' : 'Нет связи с сервером — уберу из «Любимого», когда он будет доступен');
      return todo.length;
    }
    todo.slice(done).forEach((t, k) => {
      const was = before[done + k];
      if (was) local.set(aliases(t)[0], was);
      else local.delete(aliases(t)[0]);
    });
    toastError(e);
  } finally {
    if (generation === epoch) {
      for (const t of todo) for (const a of aliases(t)) busy.delete(a);
      emit();
      void refreshStars(true);
    }
  }
  return done;
}

/** Track ♥ of a catalog track also downloads it (a browser); album ♥ downloads the release after confirmation without starring its tracks.
 * Downloads run independently once the server accepts the decision. */
export async function toggleLike(t: LikeTarget, quiet = false, notifyDownload = true): Promise<void> {
  const keys = aliases(t);
  const key = keys[0];
  if (!key || keys.some((a) => busy.has(a))) return;
  for (const a of keys) busy.add(a);
  const generation = epoch;
  const liked = !isLiked(t);
  const previous = local.get(key);
  const retry = retries.get(key);
  const operation = retry?.liked === liked ? retry : { eventId: newEventId(), ts: new Date().toISOString(), liked };
  retries.set(key, operation);
  if (liked && typeOf(t) === 'album') rememberAlbum(t);
  local.set(key, { liked, aliases: keys, eventId: operation.eventId });
  emit();
  try {
    const typed = await typedFavoritesSupported();
    if (typed === null) throw new ApiError(0, 'Нет связи с сервером');
    if (!typed && typeOf(t) !== 'track') throw new Error('Обновите Хаб, чтобы отмечать альбомы и исполнителей');
    if (generation !== epoch) return;
    const target = apiTarget(t);
    const context = routeContext();
    const signal = AbortSignal.timeout(15_000);
    if (typed) {
      const result = await api.star({ targets: [target], unstar: !liked, event_id: operation.eventId, ts: operation.ts, client: 'pwa', context }, signal);
      if (!result.event_ids?.[0]) throw new Error('Хаб не подтвердил изменение отметки');
      if (generation !== epoch) return;
      local.set(key, { liked, aliases: keys, eventId: result.event_ids[0], acknowledgedAt: ++acknowledged });
      // Same journal id and target: the wave/batch delivery is a duplicate, not another like.
      if (typeOf(t) === 'track') playEvent(liked ? 'like' : 'unlike', target, { event_id: result.event_ids[0], ts: operation.ts, context });
    } else {
      if (target.nd_song_id) await api.star({ song_ids: [target.nd_song_id], unstar: !liked }, signal);
      else if (!liked && t.ref) await api.star({ refs: [t.ref], unstar: true }, signal);
      if (generation !== epoch) return;
      playEvent(liked ? 'like' : 'unlike', target, { event_id: operation.eventId, ts: operation.ts, context });
    }
    retries.delete(key);
    const trackRef = typeOf(t) === 'track' ? t.ref ?? undefined : undefined;
    if (!liked && trackRef) pendingRefs.delete(trackRef);
    if (liked) downloadAlbum(target);
    invalidateFavorite({ ref: trackRef, star: liked, artistsChanged: typeOf(t) === 'artist' });
    if (typed && liked && trackRef && !trackRef.startsWith('nd:') && !target.nd_song_id) {
      void api.download({ track_refs: [trackRef] }).then((result) => {
        if (generation !== epoch || !(result.queued > 0 || result.expanding)) return;
        markQueued(trackRef);
        if (!quiet && notifyDownload && isLiked(t)) {
          toast('Добавлено в «Любимое» — сохраняю в библиотеку', 'success', { label: 'Загрузки', to: '/downloads' });
        }
      }, () => {
        if (generation === epoch && !quiet && isLiked(t)) toast('Трек в «Любимом», но скачать его не удалось', 'error');
      });
    }
    if (!quiet && typeOf(t) === 'artist') toast(liked ? 'Вы подписаны. Новые релизы появятся в «Релизах»' : 'Вы отписались', liked ? 'success' : 'info');
  } catch (e) {
    if (generation !== epoch) return;
    // no Hub now: the ♥ stays and waits on the device (`lib/outbox.ts`) — the same decision, its id and time
    if (waits(e) && keepOffline([keys], liked, { targets: [apiTarget(t)], unstar: !liked, event_id: operation.eventId, ts: operation.ts, client: 'pwa', context: routeContext() })) {
      retries.delete(key);
      if (!quiet) toast(liked ? 'Нет связи с сервером — добавлю в «Любимое», когда он будет доступен' : 'Нет связи с сервером — уберу из «Любимого», когда он будет доступен');
      return;
    }
    if (previous) local.set(key, previous);
    else local.delete(key);
    emit();
    toastError(e);
  } finally {
    if (generation === epoch) {
      for (const a of keys) busy.delete(a);
      emit();
      void refreshStars(true);
    }
  }
}

/** A ♥ (or its taking back) made without the Hub: shown as done, kept to be sent (`lib/outbox.ts`). False: the
 * device could not keep it. */
function keepOffline(each: string[][], liked: boolean, body: StarIn): boolean {
  const key = each.length === 1 ? each[0][0] : `many:${body.event_id}`;
  if (!keepChange({ kind: 'star', key, aliases: each, liked, body })) return false;
  for (const keys of each) local.set(keys[0], { liked, aliases: keys, eventId: body.event_id });
  emit();
  return true;
}

/** What waits on the device is shown as done: after the page was opened again too. */
function showWaiting() {
  for (const c of waiting()) {
    if (c.kind !== 'star') continue;
    for (const keys of c.aliases) if (!busy.has(keys[0])) local.set(keys[0], { liked: c.liked, aliases: keys, eventId: c.body.event_id });
  }
}

onSettled((c: Change, result: unknown) => {
  if (c.kind !== 'star') return;
  const ids = (result as StarOut | undefined)?.event_ids ?? [];
  const targets = c.body.targets ?? [];
  c.aliases.forEach((keys, k) => {
    local.set(keys[0], { liked: c.liked, aliases: keys, eventId: ids[k] ?? c.body.event_id, acknowledgedAt: ++acknowledged });
    const target = targets[k];
    if (c.liked && target) downloadAlbum(target);
    if (target && (target.target_type ?? 'track') === 'track' && ids[k]) playEvent(c.liked ? 'like' : 'unlike', target, { event_id: ids[k], ts: c.body.ts, context: c.body.context });
    if (!c.liked && target?.ref && (target.target_type ?? 'track') === 'track') pendingRefs.delete(target.ref);
  });
  // a catalog track liked offline is downloaded now, as a ♥ given online would have been
  const refs = c.liked ? targets.filter((x) => (x.target_type ?? 'track') === 'track' && x.ref && !x.ref.startsWith('nd:') && !x.nd_song_id).map((x) => x.ref as string) : [];
  if (refs.length) void api.download({ track_refs: refs }).then((r) => { if (r.queued > 0 || r.expanding) refs.forEach(markQueued); }, () => undefined);
  invalidateFavorite({ star: c.liked, artistsChanged: targets.some((x) => x.target_type === 'artist') });
});
onDropped((c: Change) => {
  if (c.kind !== 'star') return;
  for (const keys of c.aliases) local.delete(keys[0]);
  emit();
  void refreshStars(true);
});
showWaiting();

export function markLikePending(ref: string) {
  const key = typedKey('track', `ref:${ref}`);
  if (own.get(key) === false || [...local.values()].some((d) => d.aliases.includes(key) && !d.liked) || pendingRefs.has(ref)) return;
  pendingRefs.add(ref);
  emit();
}
onFavoriteChanged((d) => {
  if (d.ref && !d.star) pendingRefs.delete(d.ref);
  emit();
  void refreshStars(true);
});
hubEvents.on('download', (d) => {
  const ref = d.track_ref;
  if (!ref) return;
  if (d.status === 'done' && d.nd_song_id) refSongs.set(ref, d.nd_song_id);
  if (['done', 'failed', 'cancelled', 'needs_review'].includes(d.status)) {
    pendingRefs.delete(ref);
    // Terminal failures are rolled back by the server; never retain a phantom local like.
    if (d.status !== 'done') for (const [key, value] of local) {
      if (value.liked && value.aliases.includes(typedKey('track', `ref:${ref}`))) local.delete(key);
    }
    emit();
    void refreshStars(true);
  }
});
hubEvents.on('library', (e) => {
  if (e.kind === 'starred' || e.kind === 'unstarred') void refreshStars(true);
});
hubEvents.on('reconnect', () => void refreshStars(true));
if (typeof document !== 'undefined') document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') void refreshStars();
});
export function resetStars() {
  epoch++;
  account = null;
  if (loading) refreshAgain = true;
  snapshot = new Map();
  own = new Map();
  linkedAliases.clear();
  albumTargets.clear();
  likedCount = undefined;
  local.clear(); pendingRefs.clear(); refSongs.clear(); busy.clear(); retries.clear();
  loadedAt = 0;
  hydrated = false;
  emit();
}
