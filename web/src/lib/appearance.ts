import { useEffect, useSyncExternalStore } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ApiError, currentApiAccount, request } from '../api/http';
import { queryClient } from './queryClient';

export interface CustomAppIcon {
  id: string;
  label: string;
  tint: boolean;
  data_url: string;
}

export type TranslateMode = 'below' | 'replace';
export const PLAYER_CARD_STYLES = ['solid', 'liquid', 'smoked'] as const;
export type PlayerCardStyle = (typeof PLAYER_CARD_STYLES)[number];
export const FOR_YOU_STYLES = ['cards', 'sleeves'] as const;
export type ForYouStyle = (typeof FOR_YOU_STYLES)[number];
export const SEEK_PREVIEW_STYLES = ['tape', 'drum'] as const;
export type SeekPreviewStyle = (typeof SEEK_PREVIEW_STYLES)[number];
export const FILTER_BAR_STYLES = ['ribbon', 'icon'] as const;
export type FilterBarStyle = (typeof FILTER_BAR_STYLES)[number];
export const QUEUE_SWIPE_STYLES = ['fly', 'stack', 'undo'] as const;
export type QueueSwipeStyle = (typeof QUEUE_SWIPE_STYLES)[number];
export const LIST_RAIL_STYLES = ['off', 'labels', 'tracks'] as const;
export type ListRailStyle = (typeof LIST_RAIL_STYLES)[number];

export interface AppearanceData {
  accent: string;
  custom_accents: string[];
  icon: string;
  custom_icons: CustomAppIcon[];
  translate_lyrics: boolean;
  translate_lang: string;
  translate_mode: TranslateMode;
  translate_skip: string[];
  beat_icon: boolean;
  player_card_style: PlayerCardStyle;
  player_card_unified: boolean;
  for_you_style: ForYouStyle;
  seek_preview_style: SeekPreviewStyle;
  dock_lyric: boolean;
  pill_wave: boolean;
  filter_bar_style: FilterBarStyle;
  queue_swipe_style: QueueSwipeStyle;
  list_rail_style: ListRailStyle;
  ui_prefs_synced: boolean;
}

export interface AppearancePatch {
  accent?: string;
  custom_accents?: string[];
  icon?: string;
  translate_lyrics?: boolean;
  translate_lang?: string;
  translate_mode?: TranslateMode;
  translate_skip?: string[];
  beat_icon?: boolean;
  player_card_style?: PlayerCardStyle;
  player_card_unified?: boolean;
  for_you_style?: ForYouStyle;
  seek_preview_style?: SeekPreviewStyle;
  dock_lyric?: boolean;
  pill_wave?: boolean;
  filter_bar_style?: FilterBarStyle;
  queue_swipe_style?: QueueSwipeStyle;
  list_rail_style?: ListRailStyle;
}

export const PRESET_ACCENTS = {
  green: ['Зелёный', '#42d675'],
  blue: ['Голубой', '#65aeff'],
  orange: ['Мандарин', '#ff914d'],
  lavender: ['Лаванда', '#af91f5'],
  pink: ['Розовый', '#f782ab'],
  mono: ['Монохром', '#f2f2f2'],
} as const;

export type PresetAccent = keyof typeof PRESET_ACCENTS;
export const MAX_CUSTOM_ACCENTS = 12;

export const DEFAULT_APPEARANCE: AppearanceData = {
  accent: 'green',
  custom_accents: [],
  icon: 'plectrum',
  custom_icons: [],
  translate_lyrics: true,
  translate_lang: 'ru',
  translate_mode: 'below',
  translate_skip: [],
  beat_icon: true,
  player_card_style: 'solid',
  player_card_unified: false,
  for_you_style: 'cards',
  seek_preview_style: 'tape',
  dock_lyric: false,
  pill_wave: false,
  filter_bar_style: 'ribbon',
  queue_swipe_style: 'fly',
  list_rail_style: 'tracks',
  ui_prefs_synced: false,
};

const APPEARANCE_PATH = '/api/auth/appearance';
const USER_CACHE_PREFIX = 'hm-appearance-v3:';
const LAST_CACHE_KEY = 'hm-appearance-last-v3';
const PENDING_PREFIX = 'hm-appearance-pending:';
const UI_PREFS_MIGRATED_PREFIX = 'hm-ui-prefs-migrated-v1:';
const LEGACY_KEYS = {
  beatIcon: 'hm-beat-icon',
  playerCardStyle: 'hm-player-card-style',
  playerCardUnified: 'hm-player-card-unified',
  forYouStyle: 'hm-for-you-style',
  seekPreviewStyle: 'hm-seek-preview-style',
  dockLyric: 'hm-dock-lyric',
  pillWave: 'hm-pill-wave',
  queueSwipeStyle: 'hm_queue_swipe_style',
} as const;
const BUILTIN_ICON_IDS = new Set(['plectrum', 'crystal', 'spirit']);
const LANG_CODE_RE = /^[a-z]{2,8}(?:-[a-z0-9]{2,8})?$/;
const MAX_TRANSLATE_SKIP = 16;

const lastAppearanceEvents = new EventTarget();
let onlineFlushWindow: Window | null = null;

export const appearanceQueryKey = (uid?: number) => ['appearance', uid] as const;

export function normalizeHex(raw: string): string | null {
  const s = raw.trim();
  const short = /^#([0-9a-fA-F]{3})$/.exec(s);
  if (short) {
    const [r, g, b] = short[1].toLowerCase();
    return `#${r}${r}${g}${g}${b}${b}`;
  }
  if (/^#[0-9a-fA-F]{6}$/.test(s)) return s.toLowerCase();
  return null;
}

export function isPresetAccent(accent: string): accent is PresetAccent {
  return Object.hasOwn(PRESET_ACCENTS, accent);
}

export function resolveAccentHex(accent: string): string {
  if (isPresetAccent(accent)) return PRESET_ACCENTS[accent][1];
  return normalizeHex(accent) ?? PRESET_ACCENTS.green[1];
}

function linearizeChannel(channelByte: number): number {
  const c = channelByte / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

export function relativeLuminance(hex: string): number {
  const norm = normalizeHex(hex) ?? PRESET_ACCENTS.green[1];
  const r = linearizeChannel(Number.parseInt(norm.slice(1, 3), 16));
  const g = linearizeChannel(Number.parseInt(norm.slice(3, 5), 16));
  const b = linearizeChannel(Number.parseInt(norm.slice(5, 7), 16));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrastOnAccent(hex: string): '#000000' | '#ffffff' {
  return relativeLuminance(hex) > 0.179 ? '#000000' : '#ffffff';
}

export function dedupeCustomAccents(list: readonly string[]): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const item of list) {
    const hex = normalizeHex(item);
    if (!hex || seen.has(hex)) continue;
    seen.add(hex);
    out.push(hex);
    if (out.length >= MAX_CUSTOM_ACCENTS) break;
  }
  return out;
}

function normalizeTranslateLang(raw: unknown): string | null {
  if (typeof raw !== 'string') return null;
  const clean = raw.trim().toLowerCase();
  return LANG_CODE_RE.test(clean) ? clean : null;
}

function normalizeChoice<T extends string>(raw: unknown, allowed: readonly T[]): T | null {
  if (typeof raw !== 'string') return null;
  const clean = raw.trim().toLowerCase();
  return allowed.find((item) => item === clean) ?? null;
}

const boolOrDefault = (raw: unknown, fallback: boolean): boolean => (typeof raw === 'boolean' ? raw : fallback);

function dedupeTranslateSkip(list: readonly unknown[]): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const item of list) {
    const lang = normalizeTranslateLang(item);
    if (!lang || seen.has(lang)) continue;
    seen.add(lang);
    out.push(lang);
    if (out.length >= MAX_TRANSLATE_SKIP) break;
  }
  return out;
}

function sanitizeCustomIcons(raw: unknown): CustomAppIcon[] {
  if (!Array.isArray(raw)) return [];
  const out: CustomAppIcon[] = [];
  const seen = new Set<string>();
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object') continue;
    const obj = entry as Record<string, unknown>;
    if (typeof obj.id !== 'string' || !obj.id || seen.has(obj.id)) continue;
    if (typeof obj.data_url !== 'string' || !obj.data_url) continue;
    seen.add(obj.id);
    out.push({
      id: obj.id,
      label: typeof obj.label === 'string' && obj.label.trim() ? obj.label.trim().slice(0, 24) : 'Своя иконка',
      tint: Boolean(obj.tint),
      data_url: obj.data_url,
    });
  }
  return out;
}

export function sanitizeAppearance(raw: unknown): AppearanceData {
  if (!raw || typeof raw !== 'object') return DEFAULT_APPEARANCE;
  const obj = raw as Record<string, unknown>;

  let accent = DEFAULT_APPEARANCE.accent;
  if (typeof obj.accent === 'string') {
    if (isPresetAccent(obj.accent)) accent = obj.accent;
    else {
      const norm = normalizeHex(obj.accent);
      if (norm) accent = norm;
    }
  }

  const customAccents = Array.isArray(obj.custom_accents)
    ? dedupeCustomAccents(obj.custom_accents.filter((x): x is string => typeof x === 'string'))
    : [];

  const customIcons = sanitizeCustomIcons(obj.custom_icons);

  let icon = DEFAULT_APPEARANCE.icon;
  if (typeof obj.icon === 'string') {
    if (BUILTIN_ICON_IDS.has(obj.icon)) {
      icon = obj.icon;
    } else if (obj.icon.startsWith('custom:')) {
      const cid = obj.icon.slice('custom:'.length);
      if (customIcons.some((c) => c.id === cid)) icon = obj.icon;
    }
  }

  return {
    accent,
    custom_accents: customAccents,
    icon,
    custom_icons: customIcons,
    translate_lyrics: boolOrDefault(obj.translate_lyrics, DEFAULT_APPEARANCE.translate_lyrics),
    translate_lang: normalizeTranslateLang(obj.translate_lang) ?? DEFAULT_APPEARANCE.translate_lang,
    translate_mode: normalizeChoice(obj.translate_mode, ['below', 'replace']) ?? DEFAULT_APPEARANCE.translate_mode,
    translate_skip: Array.isArray(obj.translate_skip) ? dedupeTranslateSkip(obj.translate_skip) : [],
    beat_icon: boolOrDefault(obj.beat_icon, DEFAULT_APPEARANCE.beat_icon),
    player_card_style: normalizeChoice(obj.player_card_style, PLAYER_CARD_STYLES) ?? DEFAULT_APPEARANCE.player_card_style,
    player_card_unified: boolOrDefault(obj.player_card_unified, DEFAULT_APPEARANCE.player_card_unified),
    for_you_style: normalizeChoice(obj.for_you_style, FOR_YOU_STYLES) ?? DEFAULT_APPEARANCE.for_you_style,
    seek_preview_style: normalizeChoice(obj.seek_preview_style, SEEK_PREVIEW_STYLES) ?? DEFAULT_APPEARANCE.seek_preview_style,
    dock_lyric: boolOrDefault(obj.dock_lyric, DEFAULT_APPEARANCE.dock_lyric),
    pill_wave: boolOrDefault(obj.pill_wave, DEFAULT_APPEARANCE.pill_wave),
    filter_bar_style: normalizeChoice(obj.filter_bar_style, FILTER_BAR_STYLES) ?? DEFAULT_APPEARANCE.filter_bar_style,
    queue_swipe_style: normalizeChoice(obj.queue_swipe_style, QUEUE_SWIPE_STYLES) ?? DEFAULT_APPEARANCE.queue_swipe_style,
    list_rail_style: normalizeChoice(obj.list_rail_style, LIST_RAIL_STYLES) ?? DEFAULT_APPEARANCE.list_rail_style,
    ui_prefs_synced: boolOrDefault(obj.ui_prefs_synced, DEFAULT_APPEARANCE.ui_prefs_synced),
  };
}

export function hasLastCachedAppearance(): boolean {
  try {
    return typeof localStorage !== 'undefined' && localStorage.getItem(LAST_CACHE_KEY) !== null;
  } catch (err) {
    console.debug('appearance last-cache probe skipped', err);
    return false;
  }
}

export function readCachedAppearance(uid?: number): AppearanceData {
  const key = uid != null ? `${USER_CACHE_PREFIX}${uid}` : LAST_CACHE_KEY;
  try {
    if (typeof localStorage === 'undefined') return DEFAULT_APPEARANCE;
    const raw = localStorage.getItem(key);
    if (!raw) return DEFAULT_APPEARANCE;
    return sanitizeAppearance(JSON.parse(raw));
  } catch (err) {
    console.debug('appearance cache read skipped', err);
    return DEFAULT_APPEARANCE;
  }
}

function notifyLastAppearanceListeners(): void {
  lastAppearanceEvents.dispatchEvent(new Event('change'));
}

export function clearLastAppearanceCache(): void {
  try {
    if (typeof localStorage !== 'undefined') localStorage.removeItem(LAST_CACHE_KEY);
  } catch (err) {
    console.debug('appearance last-cache clear skipped', err);
  }
  lastSnapshotRaw = null;
  lastSnapshotValue = DEFAULT_APPEARANCE;
  notifyLastAppearanceListeners();
}

export function writeCachedAppearance(uid: number | undefined, data: AppearanceData): void {
  const clean = sanitizeAppearance(data);
  const serialized = JSON.stringify(clean);
  try {
    if (typeof localStorage === 'undefined') return;
    if (uid != null) localStorage.setItem(`${USER_CACHE_PREFIX}${uid}`, serialized);
    localStorage.setItem(LAST_CACHE_KEY, serialized);
  } catch (err) {
    console.debug('appearance cache write skipped', err);
  }
  notifyLastAppearanceListeners();
}

export function subscribeLastAppearance(cb: () => void): () => void {
  lastAppearanceEvents.addEventListener('change', cb);
  return () => lastAppearanceEvents.removeEventListener('change', cb);
}

let lastSnapshotRaw: string | null = null;
let lastSnapshotValue: AppearanceData = DEFAULT_APPEARANCE;

function readStableLastAppearance(): AppearanceData {
  try {
    if (typeof localStorage === 'undefined') return DEFAULT_APPEARANCE;
    const raw = localStorage.getItem(LAST_CACHE_KEY);
    if (raw === null) {
      lastSnapshotRaw = null;
      lastSnapshotValue = DEFAULT_APPEARANCE;
      return DEFAULT_APPEARANCE;
    }
    if (raw === lastSnapshotRaw) return lastSnapshotValue;
    lastSnapshotRaw = raw;
    lastSnapshotValue = sanitizeAppearance(JSON.parse(raw));
    return lastSnapshotValue;
  } catch (err) {
    console.debug('appearance snapshot read skipped', err);
    return DEFAULT_APPEARANCE;
  }
}

export function subscribeAppearanceSnapshot(cb: () => void): () => void {
  const offLast = subscribeLastAppearance(cb);
  const offQuery = queryClient.getQueryCache().subscribe((event) => {
    if (event.query.queryKey[0] === 'appearance') cb();
  });
  return () => {
    offLast();
    offQuery();
  };
}

function readStorageItem(key: string): string | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage.getItem(key);
  } catch (err) {
    console.debug('appearance storage read skipped', err);
    return null;
  }
}

function writeStorageItem(key: string, value: string): void {
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(key, value);
  } catch (err) {
    console.debug('appearance storage write skipped', err);
  }
}

function resolveLegacyCardValues(): { style?: PlayerCardStyle; unified?: boolean } {
  const rawStyle = readStorageItem(LEGACY_KEYS.playerCardStyle);
  const rawUnified = readStorageItem(LEGACY_KEYS.playerCardUnified);
  let style: PlayerCardStyle | undefined;
  let unified = rawUnified !== null ? rawUnified === '1' || rawUnified === 'true' : undefined;
  if (rawStyle === 'unified' || rawStyle === 'panel') {
    writeStorageItem(LEGACY_KEYS.playerCardStyle, 'liquid');
    style = 'liquid';
    if (rawUnified === null) {
      writeStorageItem(LEGACY_KEYS.playerCardUnified, '1');
      unified = true;
    }
  } else if (rawStyle === 'smoke') {
    writeStorageItem(LEGACY_KEYS.playerCardStyle, 'smoked');
    style = 'smoked';
  } else {
    const valid = normalizeChoice(rawStyle, PLAYER_CARD_STYLES);
    if (valid) style = valid;
  }
  return { style, unified };
}

export const readLegacyPlayerCardStyle = (): PlayerCardStyle =>
  resolveLegacyCardValues().style ?? DEFAULT_APPEARANCE.player_card_style;

export const readLegacyPlayerCardUnified = (): boolean =>
  resolveLegacyCardValues().unified ?? DEFAULT_APPEARANCE.player_card_unified;

const LEGACY_BOOL_FIELDS: ReadonlyArray<['beat_icon' | 'player_card_unified' | 'dock_lyric' | 'pill_wave', string]> = [
  ['beat_icon', LEGACY_KEYS.beatIcon],
  ['player_card_unified', LEGACY_KEYS.playerCardUnified],
  ['dock_lyric', LEGACY_KEYS.dockLyric],
  ['pill_wave', LEGACY_KEYS.pillWave],
];

function readLegacyUiPrefsPatch(): AppearancePatch {
  const patch: AppearancePatch = {};
  for (const [field, key] of LEGACY_BOOL_FIELDS) {
    const raw = readStorageItem(key);
    if (raw === null) continue;
    patch[field] = field === 'beat_icon' ? raw !== '0' && raw !== 'false' : field === 'dock_lyric' ? raw === '1' : raw === '1' || raw === 'true';
  }
  const card = resolveLegacyCardValues();
  if (card.style) patch.player_card_style = card.style;
  if (card.unified !== undefined) patch.player_card_unified = card.unified;
  const forYouRaw = readStorageItem(LEGACY_KEYS.forYouStyle);
  if (forYouRaw !== null) patch.for_you_style = forYouRaw === 'sleeves' ? 'sleeves' : 'cards';
  const seekValid = normalizeChoice(readStorageItem(LEGACY_KEYS.seekPreviewStyle), SEEK_PREVIEW_STYLES);
  if (seekValid) patch.seek_preview_style = seekValid;
  const queueSwipeValid = normalizeChoice(readStorageItem(LEGACY_KEYS.queueSwipeStyle), QUEUE_SWIPE_STYLES);
  if (queueSwipeValid) patch.queue_swipe_style = queueSwipeValid;
  return patch;
}

function mirrorLegacyUiPrefStorage(patch: AppearancePatch): void {
  for (const [field, key] of LEGACY_BOOL_FIELDS) {
    const val = patch[field];
    if (val !== undefined) writeStorageItem(key, val ? '1' : '0');
  }
  if (patch.player_card_style !== undefined) writeStorageItem(LEGACY_KEYS.playerCardStyle, patch.player_card_style);
  if (patch.for_you_style !== undefined) writeStorageItem(LEGACY_KEYS.forYouStyle, patch.for_you_style);
  if (patch.seek_preview_style !== undefined) writeStorageItem(LEGACY_KEYS.seekPreviewStyle, patch.seek_preview_style);
  if (patch.queue_swipe_style !== undefined) writeStorageItem(LEGACY_KEYS.queueSwipeStyle, patch.queue_swipe_style);
}

function clearLegacyUiPrefStorage(): void {
  try {
    if (typeof localStorage === 'undefined') return;
    for (const key of Object.values(LEGACY_KEYS)) {
      localStorage.removeItem(key);
    }
  } catch (err) {
    console.debug('appearance legacy ui cleanup skipped', err);
  }
}

export type AppearanceUiKey =
  | 'beat_icon'
  | 'player_card_style'
  | 'player_card_unified'
  | 'for_you_style'
  | 'seek_preview_style'
  | 'dock_lyric'
  | 'pill_wave'
  | 'filter_bar_style'
  | 'queue_swipe_style'
  | 'list_rail_style';

export const getAppearanceSnapshot = (uid?: number): AppearanceData =>
  uid != null ? sanitizeAppearance(queryClient.getQueryData<AppearanceData>(appearanceQueryKey(uid)) ?? readCachedAppearance(uid)) : readStableLastAppearance();

export const getAppearanceUiSnapshot = (): AppearanceData => {
  const uid = currentApiAccount() ?? undefined;
  return uid != null || hasLastCachedAppearance() ? getAppearanceSnapshot(uid) : { ...DEFAULT_APPEARANCE, ...readLegacyUiPrefsPatch() };
};

export function useAppearanceField<K extends AppearanceUiKey>(key: K): AppearanceData[K] {
  return useSyncExternalStore(subscribeAppearanceSnapshot, () => getAppearanceUiSnapshot()[key], () => DEFAULT_APPEARANCE[key]);
}

export function updateAppearanceUi(patch: AppearancePatch): void {
  const cleanPatch = extractCleanPatch(patch, false);
  if (Object.keys(cleanPatch).length === 0) return;
  const uid = currentApiAccount();
  if (uid != null) {
    void putAppearance(cleanPatch, uid).catch((err) => console.debug('appearance ui sync failed', err));
    return;
  }
  mirrorLegacyUiPrefStorage(cleanPatch);
  saveAppearanceState(undefined, { ...getAppearanceUiSnapshot(), ...cleanPatch });
}

export const getFilterBarStyle = (): FilterBarStyle => getAppearanceUiSnapshot().filter_bar_style;
export const setFilterBarStyle = (style: FilterBarStyle): void => updateAppearanceUi({ filter_bar_style: style });
export const useFilterBarStyle = (): FilterBarStyle => useAppearanceField('filter_bar_style');

export function useQueueSwipeStyle(): QueueSwipeStyle {
  return useAppearanceField('queue_swipe_style');
}
export function setQueueSwipeStyle(style: QueueSwipeStyle): void {
  if (!QUEUE_SWIPE_STYLES.includes(style)) return;
  updateAppearanceUi({ queue_swipe_style: style });
}

export const getListRailStyle = (): ListRailStyle => getAppearanceUiSnapshot().list_rail_style;
export const useListRailStyle = (): ListRailStyle => useAppearanceField('list_rail_style');
export function setListRailStyle(style: ListRailStyle): void {
  if (!LIST_RAIL_STYLES.includes(style)) return;
  updateAppearanceUi({ list_rail_style: style });
}

function migrateLegacyUiPrefsOnce(uid: number, serverData: AppearanceData): void {
  if (serverData.ui_prefs_synced) return;
  try {
    if (typeof localStorage === 'undefined') return;
    const key = `${UI_PREFS_MIGRATED_PREFIX}${uid}`;
    if (localStorage.getItem(key)) return;
    localStorage.setItem(key, '1');
    const patch = readLegacyUiPrefsPatch();
    if (Object.keys(patch).length === 0) return;
    clearLegacyUiPrefStorage();
    void putAppearance(patch, uid).catch((err) => {
      console.debug('appearance legacy ui migration deferred', err);
    });
  } catch (err) {
    console.debug('appearance legacy ui migration skipped', err);
  }
}

export function useAppearance(uid?: number): AppearanceData {
  ensureOnlineFlushListener();
  const last = useSyncExternalStore(
    subscribeLastAppearance,
    readStableLastAppearance,
    () => DEFAULT_APPEARANCE,
  );
  const { data, dataUpdatedAt } = useQuery<AppearanceData>(
    {
      queryKey: appearanceQueryKey(uid),
      enabled: uid != null,
      initialData: () => (uid != null ? readCachedAppearance(uid) : undefined),
      initialDataUpdatedAt: 0,
      staleTime: 60_000,
      queryFn: async ({ signal }) => {
        await flushPendingAppearance(uid);
        const res = await request<AppearanceData>('GET', APPEARANCE_PATH, { signal });
        const pending = readPendingAppearance(uid);
        const clean = sanitizeAppearance(pending ? { ...res, ...pending } : res);
        if (uid != null) writeCachedAppearance(uid, clean);
        return clean;
      },
    },
    queryClient,
  );
  useEffect(() => {
    if (uid == null || !data || dataUpdatedAt === 0 || data.ui_prefs_synced) return;
    migrateLegacyUiPrefsOnce(uid, data);
  }, [uid, data, dataUpdatedAt]);
  return uid != null ? sanitizeAppearance(data) : last;
}

function resolveTargetUid(uid?: number): number | undefined {
  return uid ?? currentApiAccount() ?? undefined;
}

function pendingAppearanceKey(uid: number | undefined): string {
  return `${PENDING_PREFIX}${uid ?? 'last'}`;
}

function pickPatchChoice<
  K extends
    | 'translate_mode'
    | 'player_card_style'
    | 'for_you_style'
    | 'seek_preview_style'
    | 'filter_bar_style'
    | 'queue_swipe_style'
    | 'list_rail_style',
>(
  obj: Record<string, unknown>,
  key: K,
  allowed: readonly NonNullable<AppearancePatch[K]>[],
  fallbackOnInvalid: boolean,
  patch: AppearancePatch,
): void {
  if (obj[key] === undefined) return;
  const val = normalizeChoice(obj[key], allowed);
  if (val) patch[key] = val;
  else if (fallbackOnInvalid) patch[key] = DEFAULT_APPEARANCE[key];
}

function extractCleanPatch(raw: unknown, fallbackOnInvalid: boolean): AppearancePatch {
  if (!raw || typeof raw !== 'object') return {};
  const obj = raw as Record<string, unknown>;
  const patch: AppearancePatch = {};
  if (typeof obj.accent === 'string') {
    patch.accent = isPresetAccent(obj.accent) ? obj.accent : (normalizeHex(obj.accent) ?? PRESET_ACCENTS.green[1]);
  }
  if (Array.isArray(obj.custom_accents)) {
    patch.custom_accents = dedupeCustomAccents(obj.custom_accents.filter((x): x is string => typeof x === 'string'));
  }
  if (typeof obj.icon === 'string' && obj.icon) patch.icon = obj.icon;
  if (obj.translate_lang !== undefined) {
    const lang = normalizeTranslateLang(obj.translate_lang);
    if (lang) patch.translate_lang = lang;
    else if (fallbackOnInvalid) patch.translate_lang = DEFAULT_APPEARANCE.translate_lang;
  }
  if (Array.isArray(obj.translate_skip)) patch.translate_skip = dedupeTranslateSkip(obj.translate_skip);
  for (const key of ['translate_lyrics', 'beat_icon', 'player_card_unified', 'dock_lyric', 'pill_wave'] as const) {
    if (typeof obj[key] === 'boolean') patch[key] = obj[key];
  }
  pickPatchChoice(obj, 'translate_mode', ['below', 'replace'], fallbackOnInvalid, patch);
  pickPatchChoice(obj, 'player_card_style', PLAYER_CARD_STYLES, fallbackOnInvalid, patch);
  pickPatchChoice(obj, 'for_you_style', FOR_YOU_STYLES, fallbackOnInvalid, patch);
  pickPatchChoice(obj, 'seek_preview_style', SEEK_PREVIEW_STYLES, fallbackOnInvalid, patch);
  pickPatchChoice(obj, 'filter_bar_style', FILTER_BAR_STYLES, fallbackOnInvalid, patch);
  pickPatchChoice(obj, 'queue_swipe_style', QUEUE_SWIPE_STYLES, fallbackOnInvalid, patch);
  pickPatchChoice(obj, 'list_rail_style', LIST_RAIL_STYLES, fallbackOnInvalid, patch);
  return patch;
}

function sanitizePendingPatch(raw: unknown): AppearancePatch | null {
  const patch = extractCleanPatch(raw, false);
  return Object.keys(patch).length > 0 ? patch : null;
}

export function readPendingAppearance(uid?: number): AppearancePatch | null {
  const targetUid = resolveTargetUid(uid);
  try {
    if (typeof localStorage === 'undefined') return null;
    const raw = localStorage.getItem(pendingAppearanceKey(targetUid));
    if (!raw) return null;
    return sanitizePendingPatch(JSON.parse(raw));
  } catch (err) {
    console.debug('appearance pending read skipped', err);
    return null;
  }
}

function writePendingAppearance(uid: number | undefined, patch: AppearancePatch | null): void {
  const key = pendingAppearanceKey(uid);
  try {
    if (typeof localStorage === 'undefined') return;
    if (!patch || Object.keys(patch).length === 0) {
      localStorage.removeItem(key);
    } else {
      localStorage.setItem(key, JSON.stringify(patch));
    }
  } catch (err) {
    console.debug('appearance pending write skipped', err);
  }
}

function mergePendingAppearance(uid: number | undefined, cleanPatch: AppearancePatch): void {
  const existing = readPendingAppearance(uid);
  const merged = sanitizePendingPatch({ ...existing, ...cleanPatch });
  writePendingAppearance(uid, merged);
}

function isValidationError(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 400 || err.status === 422);
}

export async function flushPendingAppearance(uid?: number): Promise<void> {
  const targetUid = resolveTargetUid(uid);
  const pending = readPendingAppearance(targetUid);
  if (!pending) return;

  try {
    const res = await request<AppearanceData | undefined>('PUT', APPEARANCE_PATH, { json: pending });
    const latest = readPendingAppearance(targetUid);
    if (latest && JSON.stringify(latest) === JSON.stringify(pending)) {
      writePendingAppearance(targetUid, null);
    }
    const base = getAppearanceSnapshot(targetUid);
    saveAppearanceState(targetUid, res ?? { ...base, ...pending });
  } catch (err) {
    if (isValidationError(err)) {
      writePendingAppearance(targetUid, null);
      return;
    }
    console.debug('appearance pending flush deferred', err);
  }
}

function ensureOnlineFlushListener(): void {
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
  if (onlineFlushWindow === window) return;
  onlineFlushWindow = window;
  window.addEventListener('online', () => {
    void flushPendingAppearance();
  });
}

ensureOnlineFlushListener();

function saveAppearanceState(uid: number | undefined, next: AppearanceData): AppearanceData {
  const clean = sanitizeAppearance(next);
  if (uid != null) queryClient.setQueryData(appearanceQueryKey(uid), clean);
  writeCachedAppearance(uid, clean);
  return clean;
}

export async function putAppearance(patch: AppearancePatch, uid?: number): Promise<AppearanceData> {
  ensureOnlineFlushListener();
  const targetUid = resolveTargetUid(uid);
  const cleanPatch = extractCleanPatch(patch, true);

  const cancelPromise = targetUid != null
    ? queryClient.cancelQueries({ queryKey: appearanceQueryKey(targetUid) })
    : null;
  const prev = getAppearanceSnapshot(targetUid);
  const optimistic = saveAppearanceState(targetUid, { ...prev, ...cleanPatch });
  if (cancelPromise) await cancelPromise;
  const existingPending = readPendingAppearance(targetUid);
  const payload = existingPending ? { ...existingPending, ...cleanPatch } : cleanPatch;

  try {
    const res = await request<AppearanceData | undefined>('PUT', APPEARANCE_PATH, { json: payload });
    if (existingPending) {
      const latestPending = readPendingAppearance(targetUid);
      if (latestPending && JSON.stringify(latestPending) === JSON.stringify(existingPending)) {
        writePendingAppearance(targetUid, null);
      }
    }
    return saveAppearanceState(targetUid, res ?? optimistic);
  } catch (err) {
    if (isValidationError(err)) {
      saveAppearanceState(targetUid, prev);
      throw err;
    }
    mergePendingAppearance(targetUid, cleanPatch);
    return optimistic;
  }
}

function isAppearanceDataPayload(raw: unknown): raw is AppearanceData {
  return Boolean(raw && typeof raw === 'object' && 'accent' in raw && 'icon' in raw);
}

function isCustomIconPayload(raw: unknown): raw is CustomAppIcon {
  return Boolean(raw && typeof raw === 'object' && 'id' in raw && 'data_url' in raw && !('accent' in raw));
}

export async function uploadCustomIconFile(
  blob: Blob,
  label: string,
  tint: boolean,
  uid?: number,
): Promise<AppearanceData> {
  const targetUid = resolveTargetUid(uid);
  const prev = getAppearanceSnapshot(targetUid);
  const prevIds = new Set(prev.custom_icons.map((c) => c.id));

  const form = new FormData();
  form.append('file', blob, 'icon.png');
  form.append('label', label.trim().slice(0, 24));
  form.append('tint', tint ? 'true' : 'false');

  const res = await request<AppearanceData | CustomAppIcon>('POST', `${APPEARANCE_PATH}/icons`, { form });

  if (isAppearanceDataPayload(res)) {
    const clean = saveAppearanceState(targetUid, res);
    const added = clean.custom_icons.find((c) => !prevIds.has(c.id)) ?? clean.custom_icons.at(-1);
    if (added && clean.icon !== `custom:${added.id}` && clean.icon === prev.icon) {
      return putAppearance({ icon: `custom:${added.id}` }, targetUid);
    }
    return clean;
  }

  if (isCustomIconPayload(res)) {
    const nextIcons = [...prev.custom_icons.filter((c) => c.id !== res.id), res];
    saveAppearanceState(targetUid, { ...prev, custom_icons: nextIcons });
    return putAppearance({ icon: `custom:${res.id}` }, targetUid);
  }

  if (targetUid != null) {
    await queryClient.invalidateQueries({ queryKey: appearanceQueryKey(targetUid) });
  }
  return getAppearanceSnapshot(targetUid);
}

export async function removeCustomIcon(iconId: string, uid?: number): Promise<AppearanceData> {
  const targetUid = resolveTargetUid(uid);
  const prev = getAppearanceSnapshot(targetUid);
  if (targetUid != null) {
    await queryClient.cancelQueries({ queryKey: appearanceQueryKey(targetUid) });
  }

  const nextIcons = prev.custom_icons.filter((c) => c.id !== iconId);
  const nextIcon = prev.icon === `custom:${iconId}` ? DEFAULT_APPEARANCE.icon : prev.icon;
  const optimistic = saveAppearanceState(targetUid, {
    ...prev,
    icon: nextIcon,
    custom_icons: nextIcons,
  });

  try {
    const res = await request<AppearanceData | undefined>(
      'DELETE',
      `${APPEARANCE_PATH}/icons/${encodeURIComponent(iconId)}`,
    );
    return saveAppearanceState(targetUid, res ?? optimistic);
  } catch (err) {
    saveAppearanceState(targetUid, prev);
    throw err;
  }
}
