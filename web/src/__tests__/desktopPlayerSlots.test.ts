import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  DockTopSlotInput,
  isOnScreenLyricsVisible as IsOnScreenLyricsVisibleFn,
  resolveDockTopSlot as ResolveDockTopSlotFn,
  resolveStepPreview as ResolveStepPreviewFn,
  toggleDesktopPlayerCover as ToggleDesktopPlayerCoverFn,
} from '../components/DesktopPlayer';
import type { resolveDockKaraokeLine as ResolveDockKaraokeLineFn } from '../components/SeekLine';
import type { LyricsLine } from '../lib/lyrics';

const mocks = vi.hoisted(() => ({
  claimManual: vi.fn(),
  releaseManual: vi.fn(() => Promise.resolve({ ok: true })),
  confirmManual: vi.fn(() => Promise.resolve({ ok: true })),
  listenApi: vi.fn(),
  warmArtists: vi.fn(() => Promise.resolve()),
  pendingManualQueue: [] as Array<{ key: string; id?: number; track: { ref: string; title: string; artist: string; duration_s?: number } }>,
}));

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      claimManual: mocks.claimManual,
      releaseManual: mocks.releaseManual,
      confirmManual: mocks.confirmManual,
      listen: mocks.listenApi,
      warmArtists: mocks.warmArtists,
    },
  };
});

vi.mock('../lib/events', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/events')>()),
  hubEvents: { on: () => () => {} },
}));

vi.mock('../lib/reach', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/reach')>()),
  hubFetch: vi.fn(() => Promise.resolve(new Response('{}', { status: 200 }))),
  hubReachable: () => true,
  onHubBack: () => () => {},
  onHubReach: () => () => {},
  recheckHub: vi.fn(() => Promise.resolve(true)),
}));

vi.mock('../lib/manualQueue', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/manualQueue')>()),
  onManualQueueChange: () => () => {},
  pendingManualQueue: () => mocks.pendingManualQueue,
  refreshManualQueue: () => Promise.resolve(),
  removeManualQueue: (keys: string[]) => {
    mocks.pendingManualQueue = mocks.pendingManualQueue.filter((e) => !keys.includes(e.key));
    return Promise.resolve(keys.length);
  },
  restoreManualQueue: () => Promise.resolve(),
}));

vi.mock('../lib/listenStore', () => ({
  dropQueue: () => Promise.resolve(),
  loadQueue: () => Promise.resolve(null),
  saveQueue: () => Promise.resolve(),
}));

vi.mock('../lib/offline', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/offline')>()),
  dropKept: () => Promise.resolve(),
  initOffline: () => Promise.resolve(),
  keptAudioUrl: () => undefined,
  keptInfo: () => null,
  keptPlays: () => false,
  keptRef: (t: { ref: string }) => t.ref,
  openKept: () => Promise.resolve(null),
}));

vi.mock('../lib/heard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/heard')>()),
  cancelEarlySkipHeard: () => {},
  commitHeardTrack: () => Promise.resolve(false),
  dropHeard: () => Promise.resolve(),
  fileReplaced: vi.fn(),
  heardAudioUrl: () => undefined,
  heardCacheEnabled: () => true,
  heardInfo: () => null,
  heardPlays: () => false,
  heardRef: () => undefined,
  initHeard: () => Promise.resolve(),
  meetsHeardCommitThreshold: () => false,
  noteHeard: () => {},
  openHeard: () => Promise.resolve(null),
  pauseHeard: vi.fn(),
  prefetchHeardAhead: () => {},
  scheduleEarlySkipHeard: () => {},
  setHeardBufferingProbe: () => {},
}));

vi.mock('../lib/offlineWave', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/offlineWave')>()),
  OFFLINE_WAVE: 'wave:offline',
  dropWaveAudio: () => Promise.resolve(),
  openWaveAudio: () => Promise.resolve(null),
  waveAudio: () => null,
}));

vi.mock('../lib/audioBlobs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/audioBlobs')>()),
  audioBlobId: (kind: string, key: string) => `${kind}:${key}`,
  pinAudioBlob: () => {},
  pinOutgoingAudioBlob: () => {},
}));

vi.mock('../lib/dislikes', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/dislikes')>()),
  ofHiddenArtist: () => false,
}));

vi.mock('../lib/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/ui')>()),
  toast: vi.fn(),
}));

class FakeAudio extends EventTarget {
  src = '';
  preload = 'auto';
  volume = 1;
  muted = false;
  paused = true;
  ended = false;
  seeking = false;
  currentTime = 0;
  duration = 180;
  playbackRate = 1;
  readyState = 0;
  networkState = 1;
  error: MediaError | null = null;
  buffered = { length: 0, end: () => 0 };

  getAttribute(name: string) {
    return name === 'src' && this.src ? this.src : null;
  }

  removeAttribute(name: string) {
    if (name === 'src') this.src = '';
  }

  load() {
    this.readyState = 0;
    this.currentTime = 0;
    this.ended = false;
  }

  pause() {
    const wasPlaying = !this.paused;
    this.paused = true;
    if (wasPlaying) this.dispatchEvent(new Event('pause'));
  }

  play() {
    this.paused = false;
    return Promise.resolve();
  }

  emitReadyAndPlay() {
    this.readyState = 4;
    this.paused = false;
    this.ended = false;
    this.dispatchEvent(new Event('playing'));
    this.dispatchEvent(new Event('canplay'));
  }
}

function asFakeAudio(el: HTMLAudioElement | null): FakeAudio {
  if (!(el instanceof FakeAudio)) throw new Error('expected FakeAudio');
  return el;
}

function makeTrack(n: number) {
  return {
    ref: `dz:${n}`,
    title: `Track ${String.fromCharCode(64 + n)}`,
    artist: `Artist ${n}`,
    duration_s: 180,
  };
}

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
let isOnScreenLyricsVisible: typeof IsOnScreenLyricsVisibleFn;
let resolveStepPreview: typeof ResolveStepPreviewFn;
let toggleDesktopPlayerCover: typeof ToggleDesktopPlayerCoverFn;
let resolveDockKaraokeLine: typeof ResolveDockKaraokeLineFn;
let dockWordHoldMs: number;
let querySelectorSpy: ReturnType<typeof vi.fn>;
let mockFullscreenElement: unknown = null;
let exitFullscreenSpy: ReturnType<typeof vi.fn>;
let mockHash = '#/home';
let listenMod: typeof import('../lib/listen');
let stateMod: typeof import('../lib/listenState');

beforeAll(async () => {
  vi.stubGlobal('__HM_BUILD__', 'dev');
  vi.stubGlobal('localStorage', makeStorage());
  vi.stubGlobal('sessionStorage', makeStorage());
  vi.stubGlobal('Audio', FakeAudio);
  vi.stubGlobal('HTMLMediaElement', { HAVE_NOTHING: 0, HAVE_CURRENT_DATA: 2, HAVE_FUTURE_DATA: 3, HAVE_ENOUGH_DATA: 4 });
  vi.stubGlobal('MediaError', { MEDIA_ERR_NETWORK: 2, MEDIA_ERR_DECODE: 3, MEDIA_ERR_SRC_NOT_SUPPORTED: 4 });
  vi.stubGlobal('MediaMetadata', class { title = ''; constructor(init: { title: string }) { this.title = init.title; } });
  vi.stubGlobal('navigator', {
    userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
    onLine: true,
    maxTouchPoints: 0,
    mediaSession: {
      playbackState: 'none',
      metadata: null,
      setActionHandler: vi.fn(),
      setPositionState: vi.fn(),
    },
  });
  querySelectorSpy = vi.fn(() => null);
  exitFullscreenSpy = vi.fn(() => Promise.resolve());
  vi.stubGlobal('document', {
    documentElement: { dataset: {} },
    hidden: false,
    visibilityState: 'visible',
    get fullscreenElement() {
      return mockFullscreenElement;
    },
    exitFullscreen: exitFullscreenSpy,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    createElement: vi.fn(() => ({ canPlayType: () => 'probably' })),
    querySelector: querySelectorSpy,
    querySelectorAll: vi.fn(() => []),
  });
  const locationMock = {
    get hash() {
      return mockHash;
    },
    set hash(v: string) {
      mockHash = v;
    },
    href: 'http://localhost/#/',
    origin: 'http://localhost',
    pathname: '/',
  };
  vi.stubGlobal('location', locationMock);
  vi.stubGlobal('window', {
    location: locationMock,
    history: { state: null, pushState: vi.fn(), replaceState: vi.fn() },
    matchMedia: vi.fn((query: string) => ({
      matches: query.includes('hover: hover'),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
    setInterval: vi.fn(),
    clearInterval: vi.fn(),
    setTimeout,
    clearTimeout,
  });

  const [dockMod, seekLineMod, loadedListen, loadedState] = await Promise.all([
    import('../components/DesktopPlayer'),
    import('../components/SeekLine'),
    import('../lib/listen'),
    import('../lib/listenState'),
  ]);
  resolveDockTopSlot = dockMod.resolveDockTopSlot;
  isOnScreenLyricsVisible = dockMod.isOnScreenLyricsVisible;
  resolveStepPreview = dockMod.resolveStepPreview;
  toggleDesktopPlayerCover = dockMod.toggleDesktopPlayerCover;
  resolveDockKaraokeLine = seekLineMod.resolveDockKaraokeLine;
  dockWordHoldMs = seekLineMod.DOCK_WORD_HOLD_MS;
  listenMod = loadedListen;
  stateMod = loadedState;
});

afterAll(() => {
  vi.unstubAllGlobals();
});

function baseTopInput(overrides: Partial<DockTopSlotInput> = {}): DockTopSlotInput {
  return {
    aim: null,
    hasTimedLyrics: true,
    dockLyricEnabled: true,
    lyricsOnScreen: false,
    playing: true,
    topHovered: false,
    topFocused: false,
    touchRevealed: false,
    noHoverDevice: false,
    ...overrides,
  };
}

describe('resolveDockTopSlot', () => {
  it('prioritizes seek_lyric over hover, focus, pause, on-screen lyrics, and karaoke toggle when timed lyrics exist', () => {
    expect(resolveDockTopSlot(baseTopInput({ aim: 42 }))).toBe('seek_lyric');
    expect(
      resolveDockTopSlot(
        baseTopInput({
          aim: 0,
          topHovered: true,
          topFocused: true,
          touchRevealed: true,
          noHoverDevice: true,
          lyricsOnScreen: true,
          playing: false,
          dockLyricEnabled: false,
        }),
      ),
    ).toBe('seek_lyric');
  });

  it('keeps buttons visible when seeking on a track without timed lyrics', () => {
    expect(resolveDockTopSlot(baseTopInput({ aim: 15, hasTimedLyrics: false }))).toBe('buttons');
  });

  it('shows buttons when hovered, focused, touch-revealed, no-hover device, lyricsOnScreen, paused, disabled, or no lyrics', () => {
    expect(resolveDockTopSlot(baseTopInput({ topHovered: true }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ topFocused: true }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ touchRevealed: true }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ noHoverDevice: true }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ lyricsOnScreen: true }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ playing: false }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ dockLyricEnabled: false }))).toBe('buttons');
    expect(resolveDockTopSlot(baseTopInput({ hasTimedLyrics: false }))).toBe('buttons');
  });

  it('activates karaoke mode only when playing with timed lyrics, enabled setting, no on-screen lyrics, no aim, and inactive controls', () => {
    expect(resolveDockTopSlot(baseTopInput())).toBe('karaoke');
  });
});

describe('isOnScreenLyricsVisible', () => {
  it('detects on-screen lyrics selectors and /lyrics-lab route', () => {
    mockHash = '#/home';
    querySelectorSpy.mockReturnValueOnce(null);
    expect(isOnScreenLyricsVisible()).toBe(false);

    querySelectorSpy.mockReturnValueOnce({});
    expect(isOnScreenLyricsVisible()).toBe(true);
    expect(querySelectorSpy).toHaveBeenCalledWith('[data-player-panel="lyrics"], [data-focus-lyric], .hm-fs-lyrics');

    querySelectorSpy.mockReturnValueOnce(null);
    mockHash = '#/lyrics-lab?track=1';
    expect(isOnScreenLyricsVisible()).toBe(true);
    mockHash = '#/home';
  });
});

describe('toggleDesktopPlayerCover', () => {
  it('closes /player with /home fallback and returns true when /player is active', () => {
    const close = vi.fn();
    expect(toggleDesktopPlayerCover('#/player', close)).toBe(true);
    expect(close).toHaveBeenCalledTimes(1);
    expect(close).toHaveBeenCalledWith('/home');

    const closeWithQuery = vi.fn();
    expect(toggleDesktopPlayerCover('#/player?panel=lyrics', closeWithQuery)).toBe(true);
    expect(closeWithQuery).toHaveBeenCalledTimes(1);
    expect(closeWithQuery).toHaveBeenCalledWith('/home');
  });

  it('exits browser fullscreen before closing /player when fullscreenElement is set', () => {
    exitFullscreenSpy.mockClear();
    mockFullscreenElement = {};
    try {
      const close = vi.fn();
      expect(toggleDesktopPlayerCover('#/player', close)).toBe(true);
      expect(exitFullscreenSpy).toHaveBeenCalledTimes(1);
      expect(close).toHaveBeenCalledWith('/home');
    } finally {
      mockFullscreenElement = null;
    }
  });

  it('does not call close and returns false when another route is active', () => {
    const close = vi.fn();
    expect(toggleDesktopPlayerCover('#/home', close)).toBe(false);
    expect(toggleDesktopPlayerCover('#/playlist/12', close)).toBe(false);
    expect(close).not.toHaveBeenCalled();
  });
});

describe('resolveDockKaraokeLine', () => {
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
    expect(resolveDockKaraokeLine([], 1000)).toBeNull();
  });

  it('returns interlude state during intro and instrumental gaps', () => {
    expect(resolveDockKaraokeLine(wordTimedLines, 1200)).toEqual({
      kind: 'interlude',
      left: 1800,
      total: 3000,
    });
    expect(resolveDockKaraokeLine(wordTimedLines, 9000)).toEqual({
      kind: 'interlude',
      left: 6000,
      total: 8500,
    });
  });

  it('returns the full word-timed line instead of a single isolated word', () => {
    expect(dockWordHoldMs).toBe(900);
    expect(resolveDockKaraokeLine(wordTimedLines, 3100)).toEqual({
      kind: 'line',
      index: 0,
      line: wordTimedLines[0],
    });
    expect(resolveDockKaraokeLine(wordTimedLines, 4500)).toEqual({
      kind: 'line',
      index: 0,
      line: wordTimedLines[0],
    });
    expect(resolveDockKaraokeLine(wordTimedLines, 5200)).toEqual({
      kind: 'line',
      index: 0,
      line: wordTimedLines[0],
    });
  });

  it('holds line-timed lyrics for 900ms across breaths and transitions to interlude on longer gaps/outro', () => {
    expect(resolveDockKaraokeLine(wordTimedLines, 15500)).toEqual({
      kind: 'line',
      index: 1,
      line: wordTimedLines[1],
    });
    // Ended at 17000ms; still held at 17800ms (+800ms <= 900ms)
    expect(resolveDockKaraokeLine(wordTimedLines, 17800)).toEqual({
      kind: 'line',
      index: 1,
      line: wordTimedLines[1],
    });
    // At 18000ms (+1000ms > 900ms) switches to interlude until next line at 20000ms
    expect(resolveDockKaraokeLine(wordTimedLines, 18000)).toEqual({
      kind: 'interlude',
      left: 2000,
      total: 3000,
    });
    // Line 2 has no explicit end: shown at 20500, transitions to interlude after outro grace period
    expect(resolveDockKaraokeLine(wordTimedLines, 20500)).toEqual({
      kind: 'line',
      index: 2,
      line: wordTimedLines[2],
    });
    expect(resolveDockKaraokeLine(wordTimedLines, 30000)).toEqual({
      kind: 'interlude',
      left: 0,
      total: 0,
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

describe('StepButton preview updates while hover stays latched', () => {
  beforeEach(() => {
    mocks.claimManual.mockReset();
    mocks.claimManual.mockResolvedValue({ ok: true });
    mocks.listenApi.mockReset();
    mocks.listenApi.mockImplementation((ref: string) =>
      Promise.resolve({ kind: 'full', stream_url: `/api/listen/stream?ref=${ref}`, file_uid: `uid-${ref}` }),
    );
    mocks.pendingManualQueue = [];
    stateMod.rt.sessionAccount = 1;
    stateMod.rt.manualOpeningKey = null;
    stateMod.rt.skippedManualKeys.clear();
    stateMod.rt.failedManualEntries.clear();
    stateMod.setState({ manualQueue: [], repeat: 'off', shuffle: false, smart: false, autoplay: false });
  });

  afterEach(() => {
    listenMod.stopListening();
    stateMod.rt.manualOpeningKey = null;
    stateMod.rt.skippedManualKeys.clear();
    stateMod.rt.failedManualEntries.clear();
    stateMod.setState({ manualQueue: [] });
  });

  it('updates previewStep(next) immediately across consecutive Next advances while hoveredStep stays latched', () => {
    const trackA = makeTrack(1);
    const trackB = makeTrack(2);
    const trackC = makeTrack(3);
    listenMod.listen(trackA, [trackA, trackB, trackC], 'playlist', 'playlist');
    asFakeAudio(stateMod.rt.audio).emitReadyAndPlay();

    const hoveredStep = 'next';
    expect(resolveStepPreview(hoveredStep, listenMod.previewStep('next'), false)).toMatchObject({
      kind: 'track',
      label: 'Далее:',
      title: 'Track B',
    });

    listenMod.next();
    expect(hoveredStep).toBe('next');
    expect(listenMod.previewStep('next')?.ref).toBe('dz:3');
    expect(resolveStepPreview(hoveredStep, listenMod.previewStep('next'), false)).toMatchObject({
      kind: 'track',
      label: 'Далее:',
      title: 'Track C',
    });

    listenMod.next();
    expect(hoveredStep).toBe('next');
    expect(listenMod.previewStep('next')).toBeUndefined();
    expect(resolveStepPreview(hoveredStep, listenMod.previewStep('next'), false)).toBeNull();
  });

  it('updates Prev preview immediately from С начала · 2× назад: to Назад: after rewind click without clearing hoveredStep', () => {
    const trackA = makeTrack(1);
    const trackB = makeTrack(2);
    listenMod.listen(trackA, [trackA, trackB], 'playlist', 'playlist');
    asFakeAudio(stateMod.rt.audio).emitReadyAndPlay();

    listenMod.next();
    asFakeAudio(stateMod.rt.standby).emitReadyAndPlay();
    expect(stateMod.getListenState().track?.ref).toBe('dz:2');

    asFakeAudio(stateMod.rt.audio).currentTime = 12;
    stateMod.setState({ position: 12 });

    const hoveredStep = 'prev';
    expect(listenMod.restartsFirst()).toBe(true);
    expect(resolveStepPreview(hoveredStep, listenMod.previewStep('prev'), listenMod.restartsFirst())).toMatchObject({
      kind: 'track',
      label: 'С начала · 2× назад:',
      title: 'Track A',
    });

    listenMod.prev();
    expect(hoveredStep).toBe('prev');
    expect(stateMod.getListenState().position).toBe(0);
    expect(stateMod.getListenState().track?.ref).toBe('dz:2');
    expect(listenMod.restartsFirst()).toBe(false);
    expect(resolveStepPreview(hoveredStep, listenMod.previewStep('prev'), listenMod.restartsFirst())).toMatchObject({
      kind: 'track',
      label: 'Назад:',
      title: 'Track A',
    });
  });

  it('skips manual queue item currently opening (rt.manualOpeningKey) in previewStep(next) while claim is in flight', () => {
    const trackA = makeTrack(1);
    const trackB = makeTrack(2);
    const m1 = makeTrack(101);
    const m2 = makeTrack(102);

    listenMod.listen(trackA, [trackA, trackB], 'playlist', 'playlist');
    asFakeAudio(stateMod.rt.audio).emitReadyAndPlay();

    const entries = [
      { key: 'm1', id: 101, track: m1 },
      { key: 'm2', id: 102, track: m2 },
    ];
    mocks.pendingManualQueue = entries;
    stateMod.setState({ manualQueue: entries });

    let resolveClaim: ((v: { ok: boolean }) => void) | undefined;
    mocks.claimManual.mockImplementationOnce(
      () =>
        new Promise<{ ok: boolean }>((resolve) => {
          resolveClaim = resolve;
        }),
    );

    expect(listenMod.previewStep('next')?.ref).toBe('dz:101');

    listenMod.next();
    expect(stateMod.rt.manualOpeningKey).toBe('m1');
    expect(listenMod.previewStep('next')?.ref).toBe('dz:102');
    expect(resolveStepPreview('next', listenMod.previewStep('next'), false)).toMatchObject({
      kind: 'track',
      label: 'Далее:',
      title: m2.title,
    });

    // When only M1 was in manualQueue, opening M1 falls through to regular queue track B.
    stateMod.setState({ manualQueue: [{ key: 'm1', id: 101, track: m1 }] });
    expect(listenMod.previewStep('next')?.ref).toBe('dz:2');
    expect(resolveStepPreview('next', listenMod.previewStep('next'), false)).toMatchObject({
      kind: 'track',
      label: 'Далее:',
      title: 'Track B',
    });

    resolveClaim?.({ ok: false });
  });
});
