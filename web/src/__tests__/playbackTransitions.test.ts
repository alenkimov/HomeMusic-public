import { describe, expect, it } from 'vitest';
import {
  LOUDNESS_DEFAULT_MIGRATED_KEY,
  type SettingsStorage,
  computeLoudnessGain,
  effectiveMusicBounds,
  getPlaybackSettings,
  readStoredPlaybackSettings,
  sameAlbumTransition,
} from '../lib/playbackSettings';

function makeMemoryStorage(initial: Record<string, string> = {}): SettingsStorage & { data: Map<string, string> } {
  const data = new Map<string, string>(Object.entries(initial));
  return {
    data,
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => {
      data.set(key, value);
    },
  };
}

describe('EBU R128 loudness normalization & smart transitions', () => {
  it('enables loudness normalization by default and migrates legacy off settings exactly once', () => {
    expect(getPlaybackSettings().normalizeLoudness).toBe(true);

    // 1. Fresh install: defaults to ON and records migration marker
    const freshStore = makeMemoryStorage();
    const fresh = readStoredPlaybackSettings(freshStore);
    expect(fresh.normalizeLoudness).toBe(true);
    expect(freshStore.getItem(LOUDNESS_DEFAULT_MIGRATED_KEY)).toBe('1');

    // 2. Existing user updating from older build where normalizeLoudness was false: turned ON once, keeping other prefs
    const legacyStore = makeMemoryStorage({
      'hm-playback-settings': JSON.stringify({
        normalizeLoudness: false,
        smartTransitions: true,
        crossfadeSec: 4,
      }),
    });
    const migrated = readStoredPlaybackSettings(legacyStore);
    expect(migrated).toEqual({
      normalizeLoudness: true,
      smartTransitions: true,
      crossfadeSec: 4,
    });
    expect(legacyStore.getItem(LOUDNESS_DEFAULT_MIGRATED_KEY)).toBe('1');

    // 3. User later explicitly disables normalizeLoudness -> future reloads/updates respect their choice
    legacyStore.setItem(
      'hm-playback-settings',
      JSON.stringify({
        normalizeLoudness: false,
        smartTransitions: true,
        crossfadeSec: 4,
      }),
    );
    const afterOptOut = readStoredPlaybackSettings(legacyStore);
    expect(afterOptOut.normalizeLoudness).toBe(false);
    expect(afterOptOut.smartTransitions).toBe(true);
    expect(afterOptOut.crossfadeSec).toBe(4);
  });

  it('computes -14 LUFS gain and protects -1 dBFS sample peak ceiling', () => {
    expect(computeLoudnessGain(null, null)).toBe(1);
    expect(computeLoudnessGain(-14, 0.5)).toBeCloseTo(1, 3);
    // Loud modern master (-8 LUFS) attenuated by ~6 dB (~0.501)
    expect(computeLoudnessGain(-8, 0.99)).toBeCloseTo(Math.pow(10, -6 / 20), 3);
    // Quiet classical track (-22 LUFS, +8 dB = 2.51x), but peak is 0.6 -> capped at 0.89125 / 0.6 ≈ 1.485
    const capped = computeLoudnessGain(-22, 0.6);
    expect(capped).toBeCloseTo(Math.pow(10, -1 / 20) / 0.6, 3);
  });

  it('disables crossfade/silence trim between sequential tracks of the same album', () => {
    const a = { album_ref: 'ym:alb:1', album: 'Voodoo Child', artist: 'GONE.Fludd' };
    const b = { album_ref: 'ym:alb:1', album: 'Voodoo Child', artist: 'GONE.Fludd' };
    const c = { album_ref: 'ym:alb:2', album: 'Lil Chill', artist: 'GONE.Fludd' };

    expect(sameAlbumTransition(a, b, false)).toBe(true);
    expect(sameAlbumTransition(a, b, true)).toBe(false); // shuffled -> allow crossfade
    expect(sameAlbumTransition(a, c, false)).toBe(false);
  });

  it('respects silence boundaries with safety caps', () => {
    expect(effectiveMusicBounds(200, { music_start_ms: 1500, music_end_ms: 194000 }, true)).toEqual({
      startSec: 1.5,
      endSec: 194,
    });
    // Disabled -> full bounds
    expect(effectiveMusicBounds(200, { music_start_ms: 1500, music_end_ms: 194000 }, false)).toEqual({
      startSec: 0,
      endSec: 200,
    });
    // Excessive trim (> 35% of track) ignored
    expect(effectiveMusicBounds(100, { music_start_ms: 45000, music_end_ms: 55000 }, true)).toEqual({
      startSec: 0,
      endSec: 100,
    });
  });
});
