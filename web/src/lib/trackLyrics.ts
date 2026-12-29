import { useEffect, useSyncExternalStore } from 'react';
import { api } from '../api/client';
import { isCleanCachedTranslation, useTranslatePrefs, type LyricsOut, type LyricsTranslation, type TranslatePrefs } from './lyrics';
import { translationKey } from './offlineDb';
import { hubReachable } from './reach';

/** The texts of the tracks that play, kept in memory: the text's own screen (`components/Lyrics.tsx`) and the line
 * shown while the track is sought through (`components/SeekLine.tsx`) read the same one, asked for once — when the
 * track starts, so that it is there by the time it is needed. */

const KEEP = 30;
const texts = new Map<string, LyricsOut>();
const asked = new Map<string, Promise<LyricsOut | null>>();
const translations = new Map<string, LyricsTranslation>();
const askedTranslations = new Map<string, Promise<LyricsTranslation | null>>();
const subs = new Set<() => void>();
let version = 0;
let invalidationEpoch = 0;

const keyOf = (ref: string, songId?: string | null) => `${songId ?? ''}|${ref}`;
const subscribe = (fn: () => void) => {
  subs.add(fn);
  return () => void subs.delete(fn);
};

/** The text as it is now (found anew, another source's, shifted in time): everything that shows it follows. */
export function putLyrics(ref: string, songId: string | null | undefined, text: LyricsOut) {
  const key = keyOf(ref, songId);
  texts.delete(key);
  texts.set(key, text);
  for (const old of texts.keys()) {
    if (texts.size <= KEEP) break;
    texts.delete(old);
  }
  version++;
  subs.forEach((f) => f());
}

/** Clear cached in-memory lyrics so the player refetches updated texts immediately after Lab actions. */
export function invalidateLyrics() {
  invalidationEpoch++;
  texts.clear();
  asked.clear();
  version++;
  subs.forEach((f) => f());
}

// what a list kept on the device has of a track's text (`lib/offline.ts`): shown at once, the Hub asked only to bring
// it up to date — a kept track never waits for «Ищу текст»
type DeviceText = (ref: string, songId?: string | null) => LyricsOut | null | undefined;
type DeviceTranslation = (trackId: number, key: string) => LyricsTranslation | undefined;
type AsyncDeviceText = (ref: string, songId?: string | null) => Promise<LyricsOut | null | undefined>;
type AsyncDeviceTranslation = (trackId: number, key: string) => Promise<LyricsTranslation | undefined>;
let deviceText: DeviceText = () => undefined;
let deviceTranslation: DeviceTranslation = () => undefined;
let asyncDeviceText: AsyncDeviceText = () => Promise.resolve(undefined);
let asyncDeviceTranslation: AsyncDeviceTranslation = () => Promise.resolve(undefined);
let onFreshHubLyrics: ((ref: string, songId: string | null | undefined, text: LyricsOut) => void) | null = null;
let onFreshHubTranslation: ((trackId: number, key: string, value: LyricsTranslation) => void) | null = null;
let onFreshKeptTranslation: ((trackId: number, key: string, value: LyricsTranslation) => void) | null = null;
export function setDeviceLyrics(text: DeviceText, translation: DeviceTranslation) {
  deviceText = text;
  deviceTranslation = translation;
}
export function setKeptTranslationSync(fn: ((trackId: number, key: string, value: LyricsTranslation) => void) | null) {
  onFreshKeptTranslation = fn;
}
export function setFallbackDeviceLyrics(
  text: AsyncDeviceText,
  translation: AsyncDeviceTranslation,
  onFresh?: (ref: string, songId: string | null | undefined, text: LyricsOut) => void,
  onFreshTranslation?: (trackId: number, key: string, value: LyricsTranslation) => void,
) {
  asyncDeviceText = text;
  asyncDeviceTranslation = translation;
  onFreshHubLyrics = onFresh ?? null;
  onFreshHubTranslation = onFreshTranslation ?? null;
}
export const keptTranslation = (trackId: number, key: string) => deviceTranslation(trackId, key);

const NONE_KEPT = { kind: 'none' } as LyricsOut;

/** The text known now: in memory, else kept on the device (a track that has none: `kind` «none»). */
export const knownLyrics = (ref: string, songId?: string | null): LyricsOut | undefined => {
  const have = texts.get(keyOf(ref, songId));
  if (have) return have;
  const kept = deviceText(ref, songId);
  return kept === undefined ? undefined : kept ?? NONE_KEPT;
};

/** The track's text: from memory, or asked of the Hub (once, however many ask). null: the Hub did not answer. */
export function loadLyrics(ref: string, songId?: string | null): Promise<LyricsOut | null> {
  const key = keyOf(ref, songId);
  const have = texts.get(key);
  if (have) return Promise.resolve(have);
  const kept = deviceText(ref, songId);
  let p = asked.get(key);
  if (!p) {
    const epoch = invalidationEpoch;
    let fromHub = false;
    const net = api
      .lyrics({ nd_song_id: songId ?? null, ref })
      .then(
        (r) => {
          fromHub = true;
          putLyrics(ref, songId, r);
          onFreshHubLyrics?.(ref, songId, r);
          return r as LyricsOut | null;
        },
        () => null,
      );
    const local = asyncDeviceText(ref, songId).then(
      (saved) => {
        if (saved === undefined || epoch !== invalidationEpoch) return undefined;
        if (saved && !fromHub && !texts.has(key)) putLyrics(ref, songId, saved);
        return saved ?? NONE_KEPT;
      },
      () => undefined,
    );
    p = net
      .then(async (hubRes) => hubRes ?? (await local) ?? null)
      .finally(() => asked.delete(key));
    asked.set(key, p);
  }
  // kept on the device: shown now, the Hub's answer (asked above) puts it right if it changed meanwhile
  if (kept !== undefined) return Promise.resolve(kept ?? NONE_KEPT);
  return p;
}

/** The text the Hub last gave for the track this session (memory only): a page showing a text kept on the device
 * follows it when the Hub's answer comes. */
export function useRememberedLyrics(ref: string, songId?: string | null): LyricsOut | undefined {
  useSyncExternalStore(subscribe, () => version);
  return texts.get(keyOf(ref, songId));
}

/** Keep a track's translation in memory so switching between full lyrics and focus mode shows it at once. */
export function putTranslation(key: string, tr: LyricsTranslation) {
  if (!isCleanCachedTranslation(tr)) {
    if (translations.delete(key)) {
      version++;
      subs.forEach((f) => f());
    }
    return;
  }
  translations.delete(key);
  translations.set(key, tr);
  for (const old of translations.keys()) {
    if (translations.size <= KEEP) break;
    translations.delete(old);
  }
  version++;
  subs.forEach((f) => f());
}

export function recordFreshHubTranslation(trackId: number, key: string, tr: LyricsTranslation) {
  putTranslation(key, tr);
  if (!isCleanCachedTranslation(tr)) return;
  onFreshHubTranslation?.(trackId, key, tr);
  onFreshKeptTranslation?.(trackId, key, tr);
}

export const knownTranslation = (trackId: number, key: string): LyricsTranslation | undefined => {
  const mem = translations.get(key);
  if (mem) {
    if (isCleanCachedTranslation(mem)) return mem;
    translations.delete(key);
  }
  const kept = keptTranslation(trackId, key);
  return kept && isCleanCachedTranslation(kept) ? kept : undefined;
};

export function loadTranslation(
  trackId: number,
  lang: string,
  skip: readonly string[],
  variantId?: number | null,
): Promise<LyricsTranslation | null> {
  const key = translationKey(trackId, lang, skip, variantId);
  const have = knownTranslation(trackId, key);
  if (have && translations.has(key)) return Promise.resolve(have);
  let p = askedTranslations.get(key);
  if (!p) {
    let fromHub = false;
    const net = hubReachable()
      ? api
          .lyricsTranslation(trackId, lang, [...skip], false, variantId)
          .then(
            (r) => {
              fromHub = true;
              recordFreshHubTranslation(trackId, key, r);
              return isCleanCachedTranslation(r) ? r : null;
            },
            () => null,
          )
      : Promise.resolve(null);
    const local = asyncDeviceTranslation(trackId, key).then(
      (saved) => {
        if (saved && !isCleanCachedTranslation(saved)) return undefined;
        if (saved && !fromHub && !translations.has(key)) putTranslation(key, saved);
        return saved;
      },
      () => undefined,
    );
    p = net
      .then(async (hubRes) => hubRes ?? (await local) ?? null)
      .finally(() => askedTranslations.delete(key));
    askedTranslations.set(key, p);
  }
  if (have !== undefined) return Promise.resolve(have);
  return p;
}

export function loadLyricsTranslationWithFallback(
  trackId: number,
  lang: string,
  skip: readonly string[],
  variantId: number | null | undefined,
  force: boolean,
): Promise<{ translation: LyricsTranslation | null; error?: unknown }> {
  const cacheKey = translationKey(trackId, lang, skip, variantId);
  const mem = force ? undefined : knownTranslation(trackId, cacheKey);
  if (!hubReachable()) {
    if (mem) return Promise.resolve({ translation: mem });
    return asyncDeviceTranslation(trackId, cacheKey)
      .then((saved) => {
        if (saved && isCleanCachedTranslation(saved)) {
          putTranslation(cacheKey, saved);
          return { translation: saved };
        }
        return { translation: null, error: new Error('Нет сети — перевод не сохранён на устройстве') };
      })
      .catch((e) => {
        console.debug('device translation read failed', trackId, e);
        return { translation: null, error: e };
      });
  }
  if (!force) {
    if (mem) return Promise.resolve({ translation: mem });
    const inflight = askedTranslations.get(cacheKey);
    if (inflight) {
      return inflight.then((translation) =>
        translation
          ? { translation }
          : { translation: null, error: new Error('Перевод недоступен') },
      );
    }
  }
  const task = (async (): Promise<{ translation: LyricsTranslation | null; error?: unknown }> => {
    try {
      const fresh = await api.lyricsTranslation(trackId, lang, [...skip], force, variantId);
      recordFreshHubTranslation(trackId, cacheKey, fresh);
      return isCleanCachedTranslation(fresh)
        ? { translation: fresh }
        : { translation: null, error: new Error('Перевод обновляется') };
    } catch (e) {
      if (mem) return { translation: mem };
      const saved = await asyncDeviceTranslation(trackId, cacheKey).catch((err) => {
        console.debug('device translation fallback failed', trackId, err);
        return undefined;
      });
      if (saved && isCleanCachedTranslation(saved)) {
        putTranslation(cacheKey, saved);
        return { translation: saved };
      }
      return { translation: null, error: e };
    }
  })();
  if (!force) {
    const shared = task
      .then((r) => r.translation)
      .finally(() => {
        if (askedTranslations.get(cacheKey) === shared) askedTranslations.delete(cacheKey);
      });
    askedTranslations.set(cacheKey, shared);
  }
  return task;
}

/** The translation of a track's lyrics, once known, following the listener's translation settings. */
export function useTrackTranslation(lyrics?: LyricsOut | null): {
  translation: LyricsTranslation | null;
  prefs: TranslatePrefs;
} {
  const prefs = useTranslatePrefs();
  const trackId = lyrics?.track_id ?? null;
  const variantId = lyrics?.variant_id;
  const skipKey = prefs.skip.join(',');
  const enabled = prefs.on && trackId !== null && !!lyrics && lyrics.kind !== 'none';
  const key = enabled ? translationKey(trackId, prefs.lang, prefs.skip, variantId) : null;
  useEffect(() => {
    if (!enabled || trackId === null) return;
    void loadTranslation(trackId, prefs.lang, skipKey ? skipKey.split(',') : [], variantId);
  }, [enabled, trackId, prefs.lang, skipKey, variantId]);
  useSyncExternalStore(subscribe, () => version);
  return {
    translation: enabled && trackId !== null && key ? (knownTranslation(trackId, key) ?? null) : null,
    prefs,
  };
}

/** The text of a track, once it is known (asked for when the track is first seen). */
export function useTrackLyrics(ref?: string | null, songId?: string | null): LyricsOut | undefined {
  useEffect(() => {
    if (ref) void loadLyrics(ref, songId);
  }, [ref, songId]);
  useSyncExternalStore(subscribe, () => version);
  return ref ? knownLyrics(ref, songId) : undefined;
}
