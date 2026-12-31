import { useSyncExternalStore } from 'react';
import type { AudioLoudnessFields } from '../api/types';
import type { ListenTrack } from './listenTrack';

export const CROSSFADE_STEPS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12] as const;
export type CrossfadeSec = (typeof CROSSFADE_STEPS)[number];

export interface PlaybackSettings {
  /** EBU R128 loudness normalization to -14 LUFS with -1 dBFS true-peak ceiling. */
  normalizeLoudness: boolean;
  /** Skip leading/trailing silence (> 250 ms at -60 dB) and auto-disable crossfade inside same album. */
  smartTransitions: boolean;
  /** Equal-power crossfade length in seconds (0 = off). */
  crossfadeSec: CrossfadeSec;
}

const STORAGE_KEY = 'hm-playback-settings';
export const LOUDNESS_DEFAULT_MIGRATED_KEY = 'hm-loudness-default-v1';
export const TARGET_LUFS = -14.0;
export const PEAK_CEILING_LINEAR = Math.pow(10, -1.0 / 20); // -1.0 dBFS ≈ 0.89125
const MIN_GAIN_DB = -12.0;
const MAX_GAIN_DB = 9.0;

const DEFAULT_SETTINGS: PlaybackSettings = {
  normalizeLoudness: true,
  smartTransitions: false,
  crossfadeSec: 0,
};

function clampCrossfade(v: unknown): CrossfadeSec {
  if (typeof v === 'boolean' || v === null || v === undefined || v === '') return 0;
  const n = Number(v);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.min(12, Math.round(n)) as CrossfadeSec;
}

export interface SettingsStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

/** Load playback settings and apply the one-time v1 migration that enables `-14 LUFS` loudness normalization once
 * for existing installs without overriding any later manual opt-out. */
export function readStoredPlaybackSettings(
  storage: SettingsStorage | null = typeof localStorage !== 'undefined' ? localStorage : null,
): PlaybackSettings {
  try {
    if (!storage) return { ...DEFAULT_SETTINGS };
    const migrated = storage.getItem(LOUDNESS_DEFAULT_MIGRATED_KEY) === '1';
    const raw = JSON.parse(storage.getItem(STORAGE_KEY) ?? 'null') as Partial<PlaybackSettings> | null;
    if (!raw || typeof raw !== 'object') {
      try {
        storage.setItem(LOUDNESS_DEFAULT_MIGRATED_KEY, '1');
      } catch { /* storage optional */ }
      return { ...DEFAULT_SETTINGS };
    }
    const next: PlaybackSettings = {
      normalizeLoudness: !migrated ? true : (raw.normalizeLoudness !== undefined ? Boolean(raw.normalizeLoudness) : true),
      smartTransitions: Boolean(raw.smartTransitions),
      crossfadeSec: clampCrossfade(raw.crossfadeSec),
    };
    if (!migrated) {
      try {
        storage.setItem(STORAGE_KEY, JSON.stringify(next));
        storage.setItem(LOUDNESS_DEFAULT_MIGRATED_KEY, '1');
      } catch { /* storage optional */ }
    }
    return next;
  } catch {
    return { ...DEFAULT_SETTINGS };
  }
}

let current: PlaybackSettings = readStoredPlaybackSettings();
const listeners = new Set<() => void>();

function emit() {
  for (const fn of listeners) fn();
}

export function getPlaybackSettings(): PlaybackSettings {
  return current;
}

export function updatePlaybackSettings(patch: Partial<PlaybackSettings>): PlaybackSettings {
  const next: PlaybackSettings = {
    normalizeLoudness: patch.normalizeLoudness !== undefined ? Boolean(patch.normalizeLoudness) : current.normalizeLoudness,
    smartTransitions: patch.smartTransitions !== undefined ? Boolean(patch.smartTransitions) : current.smartTransitions,
    crossfadeSec: patch.crossfadeSec !== undefined ? clampCrossfade(patch.crossfadeSec) : current.crossfadeSec,
  };
  if (
    next.normalizeLoudness === current.normalizeLoudness
    && next.smartTransitions === current.smartTransitions
    && next.crossfadeSec === current.crossfadeSec
  ) {
    return current;
  }
  current = next;
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(current));
      localStorage.setItem(LOUDNESS_DEFAULT_MIGRATED_KEY, '1');
    }
  } catch { /* storage optional */ }
  emit();
  return current;
}

export function subscribePlaybackSettings(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function usePlaybackSettings(): PlaybackSettings {
  return useSyncExternalStore(subscribePlaybackSettings, getPlaybackSettings, getPlaybackSettings);
}

/** Pure EBU R128 gain calculator targeting `targetLufs` (-14 LUFS) with -1 dBFS peak ceiling protection. */
export function computeLoudnessGain(
  loudnessLufs: number | null | undefined,
  samplePeak: number | null | undefined,
  targetLufs = TARGET_LUFS,
): number {
  if (loudnessLufs == null || !Number.isFinite(loudnessLufs)) return 1;
  const rawDb = Math.max(MIN_GAIN_DB, Math.min(MAX_GAIN_DB, targetLufs - loudnessLufs));
  let linear = Math.pow(10, rawDb / 20);
  if (samplePeak != null && Number.isFinite(samplePeak) && samplePeak > 0) {
    const safeMax = PEAK_CEILING_LINEAR / samplePeak;
    if (linear > safeMax) linear = safeMax;
  }
  return Math.max(0.05, Math.min(3.0, linear));
}

function normStr(s: string | null | undefined): string {
  return (s ?? '').trim().toLowerCase().replace(/\s+/g, ' ');
}

/** True when two sequential tracks belong to the same album (in natural album order, not shuffled).
 * Smart transitions automatically disable crossfade and silence trimming inside an album to keep gapless flow. */
export function sameAlbumTransition(
  cur: Pick<ListenTrack, 'album_ref' | 'album' | 'artist'> | null | undefined,
  next: Pick<ListenTrack, 'album_ref' | 'album' | 'artist'> | null | undefined,
  shuffled: boolean,
): boolean {
  if (shuffled || !cur || !next) return false;
  if (cur.album_ref && next.album_ref) return cur.album_ref === next.album_ref;
  const a1 = normStr(cur.album);
  const a2 = normStr(next.album);
  if (!a1 || !a2 || a1 !== a2) return false;
  const art1 = normStr(cur.artist);
  const art2 = normStr(next.artist);
  return !art1 || !art2 || art1 === art2;
}

/** Effective start/end music timestamps (in seconds) taking `-60 dB` silence boundaries into account. */
export function effectiveMusicBounds(
  durationSec: number,
  info?: AudioLoudnessFields | null,
  smartEnabled = true,
): { startSec: number; endSec: number } {
  const dur = Number.isFinite(durationSec) && durationSec > 0 ? durationSec : 0;
  if (!smartEnabled || !info || dur <= 4) return { startSec: 0, endSec: dur };
  const maxTrim = dur * 0.35;
  let startSec = 0;
  if (info.music_start_ms != null && Number.isFinite(info.music_start_ms)) {
    const s = info.music_start_ms / 1000;
    if (s >= 0.25 && s <= maxTrim) startSec = s;
  }
  let endSec = dur;
  if (info.music_end_ms != null && Number.isFinite(info.music_end_ms)) {
    const e = info.music_end_ms / 1000;
    if (e > startSec + 3 && e <= dur - 0.25 && dur - e <= maxTrim) endSec = e;
  }
  return { startSec, endSec };
}
