import { useSyncExternalStore } from 'react';
import { currentApiAccount } from '../api/http';
import type { Schemas } from '../api/types';
import {
  getAppearanceSnapshot,
  putAppearance,
  subscribeLastAppearance,
  type AppearanceData,
  type AppearancePatch,
} from './appearance';
import { queryClient } from './queryClient';

/** Lyrics of a library track as the Hub keeps them (`/api/lyrics`, hub `app/lyrics`). */

export type LyricsWord = Omit<Schemas['LyricsWord'], 'curve'> & {
  curve?: ReadonlyArray<readonly [number, number]> | null;
};

export type LyricsBg = Omit<Schemas['LyricsBg'], 'words'> & {
  words: LyricsWord[] | null;
};

export type LyricsLine = Omit<Schemas['LyricsLine'], 'words' | 'bg'> & {
  words: LyricsWord[] | null;
  bg: LyricsBg[] | null;
};

export type LyricsKind = 'word' | 'synced' | 'plain' | 'none';

export type LyricsOut = Omit<Schemas['LyricsOut'], 'lines' | 'timing_id'> & {
  lines: LyricsLine[] | null;
  timing_id?: number | null;
};

export type LyricsReading = Schemas['Reading'];


export type LyricsVariant = Schemas['VariantOut'];

export type LyricsSettings = Schemas['SettingsOut'];

export type LyricLabOverview = Schemas['LyricLabOverviewOut'];

export type LyricLabItem = Schemas['LyricLabItemOut'];

export type LabTimingOption = Schemas['LabTimingOptionOut'];

export type LabVerdict = NonNullable<LyricLabItem['verdict']>;

export type LabSearchHit = Schemas['LabSearchHitOut'];

export type LyricsPassport = Schemas['LyricsPassportOut'];

export type PassportStep = Schemas['PassportStepOut'];

const ruPlural = new Intl.PluralRules('ru');

export function sourcesCountLabel(n: number): string {
  const cat = ruPlural.select(n);
  const word = cat === 'one' ? 'источник' : cat === 'few' ? 'источника' : 'источников';
  return `${n} ${word}`;
}

export const KIND_LABEL: Record<LyricsKind, string> = { word: 'по словам', synced: 'по строкам', plain: 'без таймингов', none: 'нет текста' };

/** The line that is sung at `ms` (-1: before the first one). */
export function activeLine(lines: readonly LyricsLine[], ms: number): number {
  let lo = 0, hi = lines.length - 1, at = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (lines[mid].t <= ms) {
      at = mid;
      lo = mid + 1;
    } else hi = mid - 1;
  }
  return at;
}

/** Where the singing stops for a while (an intro, a solo): shown as a countdown instead of a line that hangs lit.
 * A line with no end of its own is taken to last as long as its words would take to sing. */
const BREAK_MS = 6000;
const OUTRO_FADE_MS = 2500;
const MAX_EXTRAPOLATE_MS = 600;

/** Estimated end time of a lyric line in ms (explicit `end` or a reading-length estimate). */
export function lineEndMs(line: LyricsLine): number {
  return line.end ?? line.t + Math.min(6000, 1500 + line.text.length * 120);
}

/** True when playback has moved past the last sung line plus its fade grace period. */
export function isAfterLastLine(lines: readonly LyricsLine[], at: number, ms: number): boolean {
  return lines.length > 0 && at === lines.length - 1 && ms >= lineEndMs(lines[at]) + OUTRO_FADE_MS;
}

/** Cap RAF extrapolation between real audio `timeupdate` ticks so captions freeze when audio stalls. */
export function extrapolatedMs(posS: number, reportedAt: number, now: number): number {
  return posS * 1000 + (reportedAt ? Math.min(MAX_EXTRAPOLATE_MS, Math.max(0, now - reportedAt)) : 0);
}

const COMPARE_STRIP = /[\p{P}\p{S}\s]+/gu;

/** Returns trimmed translation when it actually differs from the source line, else null. */
export function meaningfulTranslation(orig: string | null | undefined, trans: string | null | undefined): string | null {
  const clean = trans?.trim() ?? '';
  if (!clean) return null;
  const norm = (s: string) => s.toLocaleLowerCase().replace(COMPARE_STRIP, '');
  const o = norm(orig ?? '');
  const t = norm(clean);
  if (!t || (o && t === o)) return null;
  return clean;
}

export function breakAt(lines: readonly LyricsLine[], at: number, ms: number): { left: number; total: number } | null {
  const next = lines[at + 1];
  if (!next) return null;
  if (at < 0) return next.t >= BREAK_MS && ms < next.t ? { left: next.t - ms, total: next.t } : null;
  const sung = lineEndMs(lines[at]);
  const gap = next.t - sung;
  return gap >= BREAK_MS && ms >= sung ? { left: next.t - ms, total: gap } : null;
}

// --- the look of the text -------------------------------------------------------------------------------

/** How this listener wants the text to look (kept in the browser). Things to try on and take off: each is a
 * switch, off until switched on. */
export interface LyricsLook {
  /** Latin letters under a line of a Japanese, Chinese or Korean text */
  reading: boolean;
  /** kana over the kanji of a Japanese text */
  furigana: boolean;
  /** the lines away from the one that is sung are blurred */
  blur: boolean;
}

const LOOK_KEY = 'hm-lyrics-look';
const LOOK_DEFAULT: LyricsLook = { reading: false, furigana: false, blur: false };

function loadLook(): LyricsLook {
  try {
    const v = JSON.parse(localStorage.getItem(LOOK_KEY) ?? '{}') as Partial<LyricsLook>;
    return { reading: v.reading === true, furigana: v.furigana === true, blur: v.blur === true };
  } catch {
    return LOOK_DEFAULT;
  }
}

let look = loadLook();
const lookSubs = new Set<() => void>();

export function setLyricsLook(next: Partial<LyricsLook>) {
  look = { ...look, ...next };
  try {
    localStorage.setItem(LOOK_KEY, JSON.stringify(look));
  } catch {
    /* storage unavailable: the choice lives until the page is closed */
  }
  lookSubs.forEach((f) => f());
}

export const useLyricsLook = (): LyricsLook =>
  useSyncExternalStore(
    (cb) => {
      lookSubs.add(cb);
      return () => void lookSubs.delete(cb);
    },
    () => look,
    () => LOOK_DEFAULT,
  );

// --- translation ----------------------------------------------------------------------------------------

export type LyricsTranslation = Schemas['TranslationOut'];
export type LyricsTranslators = Schemas['TranslatorsOut'];
export type LyricsBgTranslateStatus = Schemas['BgTranslateStatusOut'];

/** Reject legacy machine (`google`, `mymemory`) and local (`gemma*`, `ollama*`, empty `model`) cached translations. */
export function isCleanCachedTranslation(tr: LyricsTranslation | null | undefined): boolean {
  if (!tr) return false;
  if (tr.status !== 'ready') return true;
  if (tr.provider === 'amalgama' || tr.provider === 'genius') return true;
  if (tr.provider === 'llm' || tr.provider === 'llm_human') {
    const model = (tr.model ?? '').trim().toLowerCase();
    return model.length > 0 && !model.includes('gemma') && !model.includes('ollama');
  }
  return false;
}

/** How this listener wants translations (synced per account): on or off, into what language, under each line or
 * in its place, and the languages they read — songs in those are left alone. */
export interface TranslatePrefs {
  on: boolean;
  lang: string;
  mode: 'below' | 'replace';
  skip: string[];
}

const PREFS_DEFAULT: TranslatePrefs = { on: true, lang: 'ru', mode: 'below', skip: [] };

let cachedPrefsKey = '1|ru|below|';
let cachedPrefs: TranslatePrefs = PREFS_DEFAULT;

function prefsFromAppearance(a: AppearanceData): TranslatePrefs {
  const key = `${a.translate_lyrics ? 1 : 0}|${a.translate_lang}|${a.translate_mode}|${a.translate_skip.join(',')}`;
  if (key === cachedPrefsKey) return cachedPrefs;
  cachedPrefsKey = key;
  cachedPrefs = {
    on: a.translate_lyrics,
    lang: a.translate_lang,
    mode: a.translate_mode,
    skip: a.translate_skip,
  };
  return cachedPrefs;
}

function subscribeTranslatePrefs(cb: () => void): () => void {
  const offLast = subscribeLastAppearance(cb);
  const offQuery = queryClient.getQueryCache().subscribe((event) => {
    if (event.query.queryKey[0] === 'appearance') cb();
  });
  return () => {
    offLast();
    offQuery();
  };
}

export function setTranslatePrefs(next: Partial<TranslatePrefs>) {
  const patch: AppearancePatch = {};
  if (next.on !== undefined) patch.translate_lyrics = next.on;
  if (next.lang !== undefined) patch.translate_lang = next.lang;
  if (next.mode !== undefined) patch.translate_mode = next.mode;
  if (next.skip !== undefined) patch.translate_skip = next.skip;
  if (Object.keys(patch).length === 0) return;
  void putAppearance(patch).catch((err) => {
    console.debug('translate prefs sync failed', err);
  });
}

/** The translation as it is set now, outside a component (`lib/offline.ts`: a kept track's text is kept with it). */
export const translatePrefs = (): TranslatePrefs =>
  prefsFromAppearance(getAppearanceSnapshot(currentApiAccount() ?? undefined));

export const useTranslatePrefs = (): TranslatePrefs =>
  useSyncExternalStore(
    subscribeTranslatePrefs,
    translatePrefs,
    () => PREFS_DEFAULT,
  );
