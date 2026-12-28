import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';
import type { DockTopSlotInput, resolveDockTopSlot as ResolveDockTopSlotFn, resolveStepPreview as ResolveStepPreviewFn } from '../components/DesktopPlayer';
import type { resolveDockKaraokeSlot as ResolveDockKaraokeSlotFn } from '../components/SeekLine';
import type { LyricsLine } from '../lib/lyrics';

function makeStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() {
      return map.size;
    },
    clear() {
      map.clear();
    },
    getItem(k: string) {
      return map.get(k) ?? null;
    },
    key(i: number) {
      return [...map.keys()][i] ?? null;
    },
    removeItem(k: string) {
      map.delete(k);
    },
    setItem(k: string, v: string) {
      map.set(k, String(v));
    },
  };
}

let resolveDockTopSlot: typeof ResolveDockTopSlotFn;
let resolveStepPreview: typeof ResolveStepPreviewFn;
let resolveDockKaraokeSlot: typeof ResolveDockKaraokeSlotFn;
let dockWordHoldMs: number;

beforeAll(async () => {
  vi.stubGlobal('__HM_BUILD__', 'dev');
  vi.stubGlobal('localStorage', makeStorage());
  vi.stubGlobal('sessionStorage', makeStorage());
  vi.stubGlobal('navigator', { userAgent: 'vitest', onLine: true });
  vi.stubGlobal('document', {
    documentElement: { dataset: {} },
    visibilityState: 'visible',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    querySelector: vi.fn(() => null),
    querySelectorAll: vi.fn(() => []),
  });
  vi.stubGlobal('window', {
    location: { hash: '#/home', origin: 'http://localhost', pathname: '/' },
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    matchMedia: vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
    setInterval: vi.fn(),
    clearInterval: vi.fn(),
    setTimeout,
    clearTimeout,
  });

  const [dockMod, seekLineMod] = await Promise.all([
    import('../components/DesktopPlayer'),
    import('../components/SeekLine'),
  ]);
  resolveDockTopSlot = dockMod.resolveDockTopSlot;
  resolveStepPreview = dockMod.resolveStepPreview;
  resolveDockKaraokeSlot = seekLineMod.resolveDockKaraokeSlot;
  dockWordHoldMs = seekLineMod.DOCK_WORD_HOLD_MS;
});

afterAll(() => {
  vi.unstubAllGlobals();
});

function baseTopInput(overrides: Partial<DockTopSlotInput> = {}): DockTopSlotInput {
  return {
    aim: null,
    hasTimedLyrics: true,
    dockLyricEnabled: true,
    playing: true,
    topHovered: false,
    topFocused: false,
    touchRevealed: false,
    noHoverDevice: false,
    ...overrides,
  };
}

describe('resolveDockTopSlot', () => {
  it('prioritizes seek_lyric over hover, focus, pause, and karaoke toggle when timed lyrics exist', () => {
    expect(resolveDockTopSlot(baseTopInput({ aim: 42 }))).toBe('seek_lyric');
    expect(
      resolveDockTopSlot(
        baseTopInput({
          aim: 0,
          topHovered: true,
          topFocused: true,
          touchRevealed: true,
          noHoverDevice: true,
          playing: false,
          dockLyricEnabled: false,
        }),
      ),
    ).toBe('seek_lyric');
  });

  it('keeps buttons visible when seeking on a track without timed lyrics', () => {
    expect(resolveDockTopSlot(baseTopInput({ aim: 15, hasTimedLyrics: false }))).toBe('buttons');
  });

  it('shows buttons when hovered, focused, touch-revealed, no-hover device, paused, disabled, or no lyrics', () => {
    expect(resolveDockTopSlot(baseTopInput({ topHovered: true }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ topFocused: true }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ touchRevealed: true }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ noHoverDevice: true }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ playing: false }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ dockLyricEnabled: false }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ hasTimedLyrics: false }))).toBe('buttons');
  });

  it('activates karaoke mode only when playing with timed lyrics, enabled setting, no aim, and inactive controls', () => {
    expect(resolveDockTopSlot(baseTopInput())).toBe('karaoke');
  });
});

describe('resolveDockKaraokeSlot', () => {
  const wordTimedLines: LyricsLine[] = [
    {
      t: 3000,
      end: 6500,
      text: 'Hello world',
      opposite: false,
      bg: null,
      words: [
        { t: 3000, end: 3300, text: 'Hel', part: true },
        { t: 3300, end: 3700, text: 'lo', part: false },
        { t: 5000, end: 5600, text: 'world', part: false },
      ],
    },
    {
      t: 15000,
      end: 17000,
      text: 'Second verse',
      opposite: false,
      bg: null,
      words: null,
    },
    {
      t: 20000,
      end: null,
      text: 'Closing line',
      opposite: false,
      bg: null,
      words: null,
    },
  ];

  it('returns null when there are no lines', () => {
    expect(resolveDockKaraokeSlot([], 1000)).toBeNull();
  });

  it('returns calm music-break symbol during intro and instrumental gaps instead of null', () => {
    expect(resolveDockKaraokeSlot(wordTimedLines, 1200)).toEqual({
      text: '♪',
      word: false,
      muted: true,
      key: 'music-break',
    });
    expect(resolveDockKaraokeSlot(wordTimedLines, 9000)).toEqual({
      text: '♪',
      word: false,
      muted: true,
      key: 'music-break',
    });
  });

  it('joins multi-syllable words and holds the word for 900ms across vocal breaths', () => {
    expect(dockWordHoldMs).toBe(900);
    expect(resolveDockKaraokeSlot(wordTimedLines, 3100)).toEqual({
      text: 'Hello',
      word: true,
      muted: false,
      key: '0:0:Hello',
    });
    // Word ended at 3700ms; still held at 4500ms (+800ms <= 900ms)
    expect(resolveDockKaraokeSlot(wordTimedLines, 4500)).toEqual({
      text: 'Hello',
      word: true,
      muted: false,
      key: '0:0:Hello',
    });
    // At 4700ms (+1000ms > 900ms) switches to calm ♪ until 'world' starts at 5000ms
    expect(resolveDockKaraokeSlot(wordTimedLines, 4700)).toEqual({
      text: '♪',
      word: false,
      muted: true,
      key: 'music-break',
    });
  });

  it('handles line-timed lyrics with 900ms hold and outro break fallback', () => {
    expect(resolveDockKaraokeSlot(wordTimedLines, 15500)).toEqual({
      text: 'Second verse',
      word: false,
      muted: false,
      key: '1:Second verse',
    });
    expect(resolveDockKaraokeSlot(wordTimedLines, 17800)).toEqual({
      text: 'Second verse',
      word: false,
      muted: false,
      key: '1:Second verse',
    });
    expect(resolveDockKaraokeSlot(wordTimedLines, 18000)).toEqual({
      text: '♪',
      word: false,
      muted: true,
      key: 'music-break',
    });
    // Line 2 has no explicit end: shown at 20500, fades to ♪ after outro grace period
    expect(resolveDockKaraokeSlot(wordTimedLines, 20500)).toEqual({
      text: 'Closing line',
      word: false,
      muted: false,
      key: '2:Closing line',
    });
    expect(resolveDockKaraokeSlot(wordTimedLines, 30000)).toEqual({
      text: '♪',
      word: false,
      muted: true,
      key: 'music-break',
    });
  });
});

describe('resolveStepPreview', () => {
  const sampleTrack = {
    title: 'Midnight City',
    artist: 'M83',
    cover_small_url: '/img/small.jpg',
    cover_url: '/img/full.jpg',
    duration_s: 244,
  };

  it('returns null when no step button is hovered or focused', () => {
    expect(resolveStepPreview(null, sampleTrack, false)).toBeNull();
  });

  it('formats next track preview with Далее: label and formatted duration', () => {
    expect(resolveStepPreview('next', sampleTrack, false)).toEqual({
      kind: 'track',
      label: 'Далее:',
      title: 'Midnight City',
      artist: 'M83',
      coverUrl: '/img/small.jpg',
      duration: '4:04',
    });
  });

  it('formats prev track preview with Назад: vs С начала · 2× назад: based on restart state', () => {
    expect(resolveStepPreview('prev', sampleTrack, false)).toEqual({
      kind: 'track',
      label: 'Назад:',
      title: 'Midnight City',
      artist: 'M83',
      coverUrl: '/img/small.jpg',
      duration: '4:04',
    });
    expect(resolveStepPreview('prev', sampleTrack, true)).toEqual({
      kind: 'track',
      label: 'С начала · 2× назад:',
      title: 'Midnight City',
      artist: 'M83',
      coverUrl: '/img/small.jpg',
      duration: '4:04',
    });
  });

  it('omits duration when duration_s is missing or non-positive and falls back to cover_url', () => {
    expect(
      resolveStepPreview(
        'next',
        { title: 'Untitled', artist: '', cover_small_url: null, cover_url: '/img/full.jpg', duration_s: 0 },
        false,
      ),
    ).toEqual({
      kind: 'track',
      label: 'Далее:',
      title: 'Untitled',
      artist: null,
      coverUrl: '/img/full.jpg',
      duration: null,
    });
  });

  it('returns restart-only preview when prev has no previous track and restartsFirst is active', () => {
    expect(resolveStepPreview('prev', undefined, true)).toEqual({
      kind: 'restart',
      label: 'С начала текущего трека',
    });
    expect(resolveStepPreview('prev', undefined, false)).toBeNull();
    expect(resolveStepPreview('next', undefined, true)).toBeNull();
  });
});
