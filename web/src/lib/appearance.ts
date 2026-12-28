import { useSyncExternalStore } from 'react';
import { useQuery } from '@tanstack/react-query';
import { currentApiAccount, request } from '../api/http';
import { queryClient } from './queryClient';

export interface CustomAppIcon {
  id: string;
  label: string;
  tint: boolean;
  data_url: string;
}

export interface AppearanceData {
  accent: string;
  custom_accents: string[];
  icon: string;
  custom_icons: CustomAppIcon[];
}

export interface AppearancePatch {
  accent?: string;
  custom_accents?: string[];
  icon?: string;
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
};

const APPEARANCE_PATH = '/api/auth/appearance';
const USER_CACHE_PREFIX = 'hm-appearance-v2:';
const LAST_CACHE_KEY = 'hm-appearance-last';
const BUILTIN_ICON_IDS = new Set(['plectrum', 'resonance', 'crystal', 'overlap', 'spirit']);

const lastAppearanceEvents = new EventTarget();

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
  lastAppearanceEvents.dispatchEvent(new Event('change'));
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
    if (raw === lastSnapshotRaw) return lastSnapshotValue;
    lastSnapshotRaw = raw;
    lastSnapshotValue = raw ? sanitizeAppearance(JSON.parse(raw)) : DEFAULT_APPEARANCE;
    return lastSnapshotValue;
  } catch (err) {
    console.debug('appearance snapshot read skipped', err);
    return DEFAULT_APPEARANCE;
  }
}

export function getAppearanceSnapshot(uid?: number): AppearanceData {
  if (uid != null) {
    const cached = queryClient.getQueryData<AppearanceData>(appearanceQueryKey(uid));
    if (cached) return sanitizeAppearance(cached);
    return readCachedAppearance(uid);
  }
  return readStableLastAppearance();
}

export function useAppearance(uid?: number): AppearanceData {
  const last = useSyncExternalStore(
    subscribeLastAppearance,
    readStableLastAppearance,
    () => DEFAULT_APPEARANCE,
  );
  const { data } = useQuery<AppearanceData>(
    {
      queryKey: appearanceQueryKey(uid),
      enabled: uid != null,
      initialData: () => (uid != null ? readCachedAppearance(uid) : undefined),
      initialDataUpdatedAt: 0,
      staleTime: 60_000,
      queryFn: async ({ signal }) => {
        const res = await request<AppearanceData>('GET', APPEARANCE_PATH, { signal });
        const clean = sanitizeAppearance(res);
        if (uid != null) writeCachedAppearance(uid, clean);
        return clean;
      },
    },
    queryClient,
  );
  return uid != null ? sanitizeAppearance(data) : last;
}

function resolveTargetUid(uid?: number): number | undefined {
  return uid ?? currentApiAccount() ?? undefined;
}

function saveAppearanceState(uid: number | undefined, next: AppearanceData): AppearanceData {
  const clean = sanitizeAppearance(next);
  if (uid != null) queryClient.setQueryData(appearanceQueryKey(uid), clean);
  writeCachedAppearance(uid, clean);
  return clean;
}

export async function putAppearance(patch: AppearancePatch, uid?: number): Promise<AppearanceData> {
  const targetUid = resolveTargetUid(uid);
  const cleanPatch: AppearancePatch = {};
  if (patch.accent !== undefined) {
    cleanPatch.accent = isPresetAccent(patch.accent)
      ? patch.accent
      : (normalizeHex(patch.accent) ?? PRESET_ACCENTS.green[1]);
  }
  if (patch.custom_accents !== undefined) {
    cleanPatch.custom_accents = dedupeCustomAccents(patch.custom_accents);
  }
  if (patch.icon !== undefined) {
    cleanPatch.icon = patch.icon;
  }

  const prev = getAppearanceSnapshot(targetUid);
  if (targetUid != null) {
    await queryClient.cancelQueries({ queryKey: appearanceQueryKey(targetUid) });
  }
  const optimistic = saveAppearanceState(targetUid, { ...prev, ...cleanPatch });

  try {
    const res = await request<AppearanceData | undefined>('PUT', APPEARANCE_PATH, { json: cleanPatch });
    return saveAppearanceState(targetUid, res ?? optimistic);
  } catch (err) {
    saveAppearanceState(targetUid, prev);
    throw err;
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
