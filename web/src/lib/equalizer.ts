import { useSyncExternalStore } from 'react';
import { EQ_FREQUENCIES, setEqGraphParams } from './audioGraph';
import { rt } from './listenState';

export const EQ_BAND_LABELS = ['32', '64', '125', '250', '500', '1k', '2k', '4k', '8k', '16k'] as const;
export const EQ_MIN_DB = -12;
export const EQ_MAX_DB = 12;

export interface EqPreset {
  id: string;
  name: string;
  gains: readonly number[];
  preamp: number;
  builtin?: boolean;
}

export const BUILTIN_PRESETS: readonly EqPreset[] = [
  { id: 'flat', name: 'Ровно', gains: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0], preamp: 0, builtin: true },
  { id: 'bass', name: 'Бас', gains: [5.5, 4.5, 3, 1.5, 0, 0, 0.5, 1, 1.5, 1], preamp: -2.5, builtin: true },
  { id: 'vocal', name: 'Вокал', gains: [-2, -1.5, 0, 1.5, 3.5, 4, 3, 1.5, 0, -1], preamp: -1.5, builtin: true },
  { id: 'electronic', name: 'Электроника', gains: [4.5, 3.5, 1.5, 0, -1.5, 0.5, 2, 3, 4, 3.5], preamp: -2, builtin: true },
  { id: 'night', name: 'Ночной', gains: [-3, -2, 0, 1, 2, 2, 1, -1, -2.5, -3.5], preamp: 0, builtin: true },
];

export interface EqProfile {
  enabled: boolean;
  presetId: string | null;
  gains: number[];
  preamp: number;
}

interface PersistedEq {
  global: EqProfile;
  perOutput: boolean;
  byOutput: Record<string, EqProfile>;
  customPresets: EqPreset[];
}

export interface EqualizerSnapshot {
  enabled: boolean;
  presetId: string | null;
  gains: readonly number[];
  preamp: number;
  perOutput: boolean;
  outputKey: string;
  outputLabel: string;
  presets: readonly EqPreset[];
}

const STORAGE_KEY = 'hm-equalizer-v1';

function clampDb(v: number): number {
  if (!Number.isFinite(v)) return 0;
  return Math.max(EQ_MIN_DB, Math.min(EQ_MAX_DB, Math.round(v * 2) / 2));
}

function normalizeGains(raw: unknown): number[] {
  const arr = Array.isArray(raw) ? raw : [];
  return EQ_FREQUENCIES.map((_, i) => clampDb(Number(arr[i] ?? 0)));
}

function normalizeProfile(raw: unknown): EqProfile {
  const p = raw && typeof raw === 'object' ? (raw as Partial<EqProfile>) : {};
  return {
    enabled: Boolean(p.enabled),
    presetId: typeof p.presetId === 'string' ? p.presetId : null,
    gains: normalizeGains(p.gains),
    preamp: clampDb(Number(p.preamp ?? 0)),
  };
}

function defaultProfile(): EqProfile {
  return {
    enabled: false,
    presetId: 'flat',
    gains: EQ_FREQUENCIES.map(() => 0),
    preamp: 0,
  };
}

function loadPersisted(): PersistedEq {
  try {
    if (typeof localStorage === 'undefined') {
      return { global: defaultProfile(), perOutput: false, byOutput: {}, customPresets: [] };
    }
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null') as Partial<PersistedEq> | null;
    if (!raw || typeof raw !== 'object') {
      return { global: defaultProfile(), perOutput: false, byOutput: {}, customPresets: [] };
    }
    const byOutput: Record<string, EqProfile> = {};
    if (raw.byOutput && typeof raw.byOutput === 'object') {
      for (const [k, v] of Object.entries(raw.byOutput)) {
        if (k) byOutput[k] = normalizeProfile(v);
      }
    }
    const customPresets: EqPreset[] = Array.isArray(raw.customPresets)
      ? raw.customPresets
          .filter((p): p is EqPreset => !!p && typeof p === 'object' && typeof p.id === 'string' && typeof p.name === 'string')
          .map((p) => ({
            id: p.id,
            name: p.name.trim().slice(0, 32) || 'Пресет',
            gains: normalizeGains(p.gains),
            preamp: clampDb(Number(p.preamp ?? 0)),
          }))
      : [];
    return {
      global: normalizeProfile(raw.global),
      perOutput: Boolean(raw.perOutput),
      byOutput,
      customPresets,
    };
  } catch {
    return { global: defaultProfile(), perOutput: false, byOutput: {}, customPresets: [] };
  }
}

let store: PersistedEq = loadPersisted();
let outputKey = 'default';
let outputLabel = 'По умолчанию';
let sheetOpen = false;
let outputWatcherStarted = false;

const listeners = new Set<() => void>();
const sheetListeners = new Set<() => void>();

function activeProfile(): EqProfile {
  if (store.perOutput) {
    return store.byOutput[outputKey] ?? store.global;
  }
  return store.global;
}

function buildSnapshot(): EqualizerSnapshot {
  const p = activeProfile();
  return {
    enabled: p.enabled,
    presetId: p.presetId,
    gains: p.gains,
    preamp: p.preamp,
    perOutput: store.perOutput,
    outputKey,
    outputLabel,
    presets: [...BUILTIN_PRESETS, ...store.customPresets],
  };
}

let snapshot: EqualizerSnapshot = buildSnapshot();

function saveAndNotify() {
  snapshot = buildSnapshot();
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(STORAGE_KEY, JSON.stringify(store));
  } catch { /* storage optional */ }
  setEqGraphParams(snapshot.enabled, snapshot.gains, snapshot.preamp, [rt.audio, rt.standby]);
  for (const fn of listeners) fn();
}

function mutateActiveProfile(fn: (p: EqProfile) => EqProfile) {
  const cur = activeProfile();
  const next = fn({ ...cur, gains: [...cur.gains] });
  if (store.perOutput) {
    store = { ...store, byOutput: { ...store.byOutput, [outputKey]: next } };
  } else {
    store = { ...store, global: next };
  }
  saveAndNotify();
}

export function getEqualizerState(): EqualizerSnapshot {
  return snapshot;
}

export function subscribeEqualizer(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function useEqualizer(): EqualizerSnapshot {
  return useSyncExternalStore(subscribeEqualizer, getEqualizerState, getEqualizerState);
}

export function activeEqLabel(s: EqualizerSnapshot = snapshot): string {
  if (!s.enabled) return 'Выкл';
  const preset = s.presetId ? s.presets.find((p) => p.id === s.presetId) : null;
  return preset ? preset.name : 'Свой';
}

export function setEqEnabled(enabled: boolean) {
  mutateActiveProfile((p) => ({ ...p, enabled }));
}

export function setEqBand(index: number, db: number) {
  if (index < 0 || index >= EQ_FREQUENCIES.length) return;
  mutateActiveProfile((p) => {
    const gains = [...p.gains];
    gains[index] = clampDb(db);
    return { ...p, enabled: true, presetId: null, gains };
  });
}

export function setEqPreamp(db: number) {
  mutateActiveProfile((p) => ({ ...p, preamp: clampDb(db) }));
}

export function selectEqPreset(presetId: string) {
  const all = [...BUILTIN_PRESETS, ...store.customPresets];
  const preset = all.find((p) => p.id === presetId);
  if (!preset) return;
  mutateActiveProfile((p) => ({
    ...p,
    enabled: presetId === 'flat' ? p.enabled : true,
    presetId: preset.id,
    gains: [...preset.gains],
    preamp: preset.preamp,
  }));
}

export function resetEqFlat() {
  mutateActiveProfile((p) => ({
    ...p,
    presetId: 'flat',
    gains: EQ_FREQUENCIES.map(() => 0),
    preamp: 0,
  }));
}

export function saveCustomEqPreset(name: string): EqPreset | null {
  const clean = name.trim().slice(0, 32);
  if (!clean) return null;
  const p = activeProfile();
  const id = `custom:${Date.now().toString(36)}`;
  const preset: EqPreset = {
    id,
    name: clean,
    gains: [...p.gains],
    preamp: p.preamp,
  };
  store = { ...store, customPresets: [...store.customPresets, preset] };
  mutateActiveProfile((cur) => ({ ...cur, presetId: id }));
  return preset;
}

export function deleteCustomEqPreset(id: string) {
  store = {
    ...store,
    customPresets: store.customPresets.filter((p) => p.id !== id),
  };
  if (activeProfile().presetId === id) {
    mutateActiveProfile((cur) => ({ ...cur, presetId: null }));
  } else {
    saveAndNotify();
  }
}

export function setPerOutputEq(enabled: boolean) {
  if (store.perOutput === enabled) return;
  if (enabled) {
    const cur = store.byOutput[outputKey] ?? { ...store.global, gains: [...store.global.gains] };
    store = { ...store, perOutput: true, byOutput: { ...store.byOutput, [outputKey]: cur } };
  } else {
    const cur = activeProfile();
    store = { ...store, perOutput: false, global: { ...cur, gains: [...cur.gains] } };
  }
  saveAndNotify();
}

/** Detect active audio output device so per-output presets switch automatically (e.g. speakers vs headphones). */
export async function refreshAudioOutputDevice(): Promise<void> {
  if (typeof navigator === 'undefined' || !navigator.mediaDevices?.enumerateDevices) return;
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    const outputs = devices.filter((d) => d.kind === 'audiooutput');
    const chosen = outputs.find((d) => d.deviceId === 'default') ?? outputs[0];
    if (!chosen) return;
    const rawLabel = (chosen.label || '').replace(/^Default\s*-\s*/i, '').replace(/^По умолчанию\s*-\s*/i, '').trim();
    const nextLabel = rawLabel || 'По умолчанию';
    const nextKey = rawLabel ? `out:${rawLabel.toLowerCase()}` : chosen.groupId ? `grp:${chosen.groupId}` : 'default';
    if (nextKey !== outputKey || nextLabel !== outputLabel) {
      outputKey = nextKey;
      outputLabel = nextLabel;
      saveAndNotify();
    }
  } catch { /* enumerateDevices may be restricted without permissions */ }
}

/** Called once on app/player startup to apply persisted EQ and listen for output device switches. */
export function initEqualizerSync(): void {
  setEqGraphParams(snapshot.enabled, snapshot.gains, snapshot.preamp, [rt.audio, rt.standby]);
  if (outputWatcherStarted) return;
  outputWatcherStarted = true;
  if (typeof navigator !== 'undefined' && navigator.mediaDevices) {
    void refreshAudioOutputDevice();
    navigator.mediaDevices.addEventListener?.('devicechange', () => {
      void refreshAudioOutputDevice();
    });
  }
}

// --- Modal Sheet state ---

export function openEqualizer() {
  if (sheetOpen) return;
  sheetOpen = true;
  void refreshAudioOutputDevice();
  for (const fn of sheetListeners) fn();
}

export function closeEqualizer() {
  if (!sheetOpen) return;
  sheetOpen = false;
  for (const fn of sheetListeners) fn();
}

export function useEqualizerOpen(): boolean {
  return useSyncExternalStore(
    (fn) => {
      sheetListeners.add(fn);
      return () => sheetListeners.delete(fn);
    },
    () => sheetOpen,
    () => false,
  );
}
