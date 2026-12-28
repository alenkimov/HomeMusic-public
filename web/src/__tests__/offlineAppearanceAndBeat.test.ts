import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const storage = vi.hoisted(() => {
  const data = new Map<string, string>();
  const stub = {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => {
      data.set(k, v);
    },
    removeItem: (k: string) => {
      data.delete(k);
    },
    clear: () => {
      data.clear();
    },
  };
  vi.stubGlobal('localStorage', stub);
  return { data, stub };
});

vi.mock('../lib/reach', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/reach')>();
  return {
    ...actual,
    hubFetch: vi.fn(),
    noteAnswer: vi.fn(),
    suspect: vi.fn(),
  };
});

import { setApiAccount } from '../api/http';
import { PLECTRUM_OUTER, getAppIconSpec, resolveIosAlternateIconName } from '../lib/appIcon';
import {
  DEFAULT_APPEARANCE,
  flushPendingAppearance,
  getAppearanceSnapshot,
  putAppearance,
  readPendingAppearance,
  sanitizeAppearance,
  writeCachedAppearance,
} from '../lib/appearance';
import {
  buildAnimatedBuiltinPath,
  getBeatIconEnabled,
  setBeatIconEnabled,
} from '../lib/beatIcon';
import { setTranslatePrefs, translatePrefs } from '../lib/lyrics';
import { queryClient } from '../lib/queryClient';
import { hubFetch } from '../lib/reach';

describe('offline appearance, beat icon geometry, and iOS alternate icon resolver', () => {
  beforeEach(() => {
    storage.data.clear();
    queryClient.clear();
    vi.stubGlobal('localStorage', storage.stub);
    vi.mocked(hubFetch).mockReset();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.stubGlobal('localStorage', storage.stub);
  });

  it('keeps optimistic icon & accent offline, persists pending patch, and flushes cleanly on reconnect', async () => {
    const uid = 7;
    writeCachedAppearance(uid, DEFAULT_APPEARANCE);

    // Network error while offline: keeps optimistic state and saves pending patch without throwing.
    vi.mocked(hubFetch).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const afterIcon = await putAppearance({ icon: 'spirit' }, uid);
    expect(afterIcon.icon).toBe('spirit');
    expect(getAppearanceSnapshot(uid).icon).toBe('spirit');
    expect(readPendingAppearance(uid)).toEqual({ icon: 'spirit' });
    expect(storage.data.get(`hm-appearance-pending:${uid}`)).toBe(JSON.stringify({ icon: 'spirit' }));

    // 503 error on subsequent color switch: merges into pending patch and keeps both.
    vi.mocked(hubFetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Unavailable' }), {
        status: 503,
        headers: { 'content-type': 'application/json' },
      }),
    );
    const afterAccent = await putAppearance({ accent: 'lavender' }, uid);
    expect(afterAccent.icon).toBe('spirit');
    expect(afterAccent.accent).toBe('lavender');
    expect(readPendingAppearance(uid)).toEqual({ icon: 'spirit', accent: 'lavender' });

    // Validation error (422) rolls back to previous state and rethrows.
    vi.mocked(hubFetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Invalid icon' }), {
        status: 422,
        headers: { 'content-type': 'application/json' },
      }),
    );
    await expect(putAppearance({ icon: 'plectrum' }, uid)).rejects.toThrow('Invalid icon');
    expect(getAppearanceSnapshot(uid)).toMatchObject({ icon: 'spirit', accent: 'lavender' });

    // Reconnect flush sends merged pending patch and clears storage on success.
    const serverMerged = {
      accent: 'lavender',
      custom_accents: [],
      icon: 'spirit',
      custom_icons: [],
      translate_lyrics: true,
      translate_lang: 'ru',
      translate_mode: 'below' as const,
      translate_skip: [],
    };
    vi.mocked(hubFetch).mockResolvedValueOnce(
      new Response(JSON.stringify(serverMerged), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }),
    );
    await flushPendingAppearance(uid);

    expect(vi.mocked(hubFetch)).toHaveBeenLastCalledWith(
      '/api/auth/appearance',
      expect.objectContaining({
        method: 'PUT',
      }),
    );
    const lastInit = vi.mocked(hubFetch).mock.lastCall?.[1] as { body?: string } | undefined;
    expect(JSON.parse(lastInit?.body ?? '{}')).toEqual({ icon: 'spirit', accent: 'lavender' });
    expect(readPendingAppearance(uid)).toBeNull();
    expect(storage.data.has(`hm-appearance-pending:${uid}`)).toBe(false);
    expect(getAppearanceSnapshot(uid)).toEqual(serverMerged);
  });

  it('builds valid dynamic plectrum cutouts without altering PLECTRUM_OUTER and returns static on silence', () => {
    expect(buildAnimatedBuiltinPath('plectrum', 0, 0)).toBe(getAppIconSpec('plectrum').path);
    expect(buildAnimatedBuiltinPath('plectrum', 0.004, 0.002)).toBe(getAppIconSpec('plectrum').path);

    const animated = buildAnimatedBuiltinPath('plectrum', 0.8, 0.6);
    expect(animated.startsWith(`${PLECTRUM_OUTER} `)).toBe(true);
    expect(animated).not.toContain('NaN');

    // Left capsule half-len = 18 + 0.8 * 42 = 51.6 -> y = 76.4 .. 179.6
    // Right capsule half-len = 8 + 0.6 * 28 = 24.8 -> y = 103.2 .. 152.8
    expect(animated).toContain('M 74 76.4 A 14 14 0 0 1 102 76.4 L 102 179.6 A 14 14 0 0 1 74 179.6 Z');
    expect(animated).toContain('M 126 103.2 A 14 14 0 0 1 154 103.2 L 154 152.8 A 14 14 0 0 1 126 152.8 Z');

    const spirit = buildAnimatedBuiltinPath('spirit', 0.5, 1);
    expect(spirit).not.toContain('NaN');
    expect(spirit).toContain('A 25.0 25.0');
    expect(spirit).toContain('A 28.0 28.0');

    expect(buildAnimatedBuiltinPath('crystal', 0, 0)).toBe(getAppIconSpec('crystal').path);
    expect(getAppIconSpec('crystal').path).toContain('M 47 128 A 19 19');

    const crystalFull = buildAnimatedBuiltinPath('crystal', 1, 1);
    expect(crystalFull).not.toContain('NaN');
    expect(crystalFull).toContain('A 21.0 21.0');
    expect(crystalFull).toContain('M 100.4 38.2 A 21.0 21.0 0 0 1 130.1 67.9');
    expect(crystalFull).toContain('M 175.4 50.9 A 21.0 21.0 0 0 1 205.1 80.6');
    expect(crystalFull).toContain('M 188.1 125.9 A 21.0 21.0 0 0 1 217.8 155.6');

    const crystalMidZero = buildAnimatedBuiltinPath('crystal', 0.5, 0);
    expect(crystalMidZero).not.toContain('NaN');
    expect(crystalMidZero).toContain('A 20.1 20.1 0 1 1');
  });

  it('defaults beat icon preference to true and persists toggles', () => {
    expect(getBeatIconEnabled()).toBe(true);
    setBeatIconEnabled(false);
    expect(getBeatIconEnabled()).toBe(false);
    expect(storage.data.get('hm-beat-icon')).toBe('0');
    setBeatIconEnabled(true);
    expect(getBeatIconEnabled()).toBe(true);
    expect(storage.data.get('hm-beat-icon')).toBe('1');
  });

  it('resolves iOS alternate home screen icon names accurately', () => {
    expect(resolveIosAlternateIconName('plectrum', null, '#42d675')).toBeNull();
    expect(resolveIosAlternateIconName('crystal', null, '#af91f5')).toBe('Alt-crystal-lavender');
    expect(
      resolveIosAlternateIconName(
        'plectrum',
        { id: 'c1', label: 'My', tint: false, data_url: 'data:image/png;base64,AA==' },
        '#ef4444',
      ),
    ).toBe('Alt-plectrum-red');
    expect(resolveIosAlternateIconName('spirit', null, '#888888')).toBe('Alt-spirit-mono');
  });

  it('extracts normalized bass and mid energy from AnalyserNode frequency data', async () => {
    vi.resetModules();
    const fakeBins = new Uint8Array(512);
    // Strong kick in bins 1..4
    fakeBins[1] = 240;
    fakeBins[2] = 220;
    fakeBins[3] = 190;
    fakeBins[4] = 160;
    // Moderate vocal/snare energy in bins 8..76
    for (let i = 8; i <= 76; i++) {
      fakeBins[i] = i % 2 === 0 ? 190 : 120;
    }

    const mockAnalyser = {
      fftSize: 1024,
      frequencyBinCount: 512,
      smoothingTimeConstant: 0,
      connect: vi.fn(),
      getFloatTimeDomainData: vi.fn(),
      getByteFrequencyData: vi.fn((out: Uint8Array) => {
        out.set(fakeBins);
      }),
    };
    const mockNode = {
      connect: vi.fn(),
      gain: { value: 1, setTargetAtTime: vi.fn() },
      frequency: { value: 0 },
      Q: { value: 0 },
      type: 'peaking',
      threshold: { value: 0 },
      knee: { value: 0 },
      ratio: { value: 0 },
      attack: { value: 0 },
      release: { value: 0 },
    };

    class MockAudioContext {
      state: AudioContextState = 'running';
      sampleRate = 48_000;
      currentTime = 0;
      destination = {};
      createGain = () => ({ ...mockNode, gain: { value: 1, setTargetAtTime: vi.fn() } });
      createBiquadFilter = () => ({ ...mockNode, gain: { value: 0, setTargetAtTime: vi.fn() } });
      createDynamicsCompressor = () => ({ ...mockNode });
      createAnalyser = () => mockAnalyser;
      resume = vi.fn(async () => {});
      suspend = vi.fn(async () => {});
    }

    vi.stubGlobal('window', {
      AudioContext: MockAudioContext,
      setTimeout: globalThis.setTimeout,
      clearTimeout: globalThis.clearTimeout,
      setInterval: globalThis.setInterval,
      clearInterval: globalThis.clearInterval,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    vi.stubGlobal('document', {
      visibilityState: 'visible',
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    const audioGraph = await import('../lib/audioGraph');

    // Before context initialization, returns null.
    expect(audioGraph.readAudioBeatBands()).toBeNull();

    // Activate EQ so resumeAudioGraph creates the AudioContext + AnalyserNode.
    audioGraph.setEqGraphParams(true, Array(10).fill(0), 0);
    audioGraph.resumeAudioGraph();

    const bands = audioGraph.readAudioBeatBands();
    expect(bands).not.toBeNull();
    expect(bands!.bass).toBeGreaterThan(0.5);
    expect(bands!.bass).toBeLessThanOrEqual(1);
    expect(bands!.mid).toBeGreaterThan(0.3);
    expect(bands!.mid).toBeLessThanOrEqual(1);
  });

  it('defaults Russian lyrics translation to ON, ignores legacy hm-lyrics-translate, and syncs toggles per account offline-first', async () => {
    setApiAccount(null);
    // Legacy per-client storage with on: false must be ignored.
    storage.data.set('hm-lyrics-translate', JSON.stringify({ on: false, lang: 'en', mode: 'replace', skip: ['ja'] }));
    // Pre-v108 cached appearance snapshot without translate_lyrics must sanitize to true.
    expect(sanitizeAppearance({ accent: 'blue', icon: 'spirit' })).toMatchObject({
      accent: 'blue',
      icon: 'spirit',
      translate_lyrics: true,
      translate_lang: 'ru',
      translate_mode: 'below',
      translate_skip: [],
    });

    expect(translatePrefs()).toEqual({ on: true, lang: 'ru', mode: 'below', skip: [] });

    const uid = 11;
    setApiAccount(uid);
    writeCachedAppearance(uid, DEFAULT_APPEARANCE);
    expect(translatePrefs()).toEqual({ on: true, lang: 'ru', mode: 'below', skip: [] });

    // Toggle off while offline: updates account snapshot, translatePrefs(), and pending patch.
    vi.mocked(hubFetch).mockRejectedValueOnce(new TypeError('Offline'));
    setTranslatePrefs({ on: false, lang: 'EN', mode: 'replace', skip: ['JA', 'en-US', 'ja'] });

    expect(translatePrefs()).toEqual({
      on: false,
      lang: 'en',
      mode: 'replace',
      skip: ['ja', 'en-us'],
    });
    expect(getAppearanceSnapshot(uid)).toMatchObject({
      translate_lyrics: false,
      translate_lang: 'en',
      translate_mode: 'replace',
      translate_skip: ['ja', 'en-us'],
    });
    await vi.waitFor(() => {
      expect(readPendingAppearance(uid)).toEqual({
        translate_lyrics: false,
        translate_lang: 'en',
        translate_mode: 'replace',
        translate_skip: ['ja', 'en-us'],
      });
    });

    // Reconnect flush persists the translation settings to /api/auth/appearance.
    vi.mocked(hubFetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          ...DEFAULT_APPEARANCE,
          translate_lyrics: false,
          translate_lang: 'en',
          translate_mode: 'replace',
          translate_skip: ['ja', 'en-us'],
        }),
        { status: 200, headers: { 'content-type': 'application/json' } },
      ),
    );
    await flushPendingAppearance(uid);
    expect(readPendingAppearance(uid)).toBeNull();
    expect(translatePrefs().on).toBe(false);
    setApiAccount(null);
  });
});
