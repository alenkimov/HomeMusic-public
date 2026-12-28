import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { LyricsLine } from '../lib/lyrics';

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
  vi.stubGlobal('document', {
    hidden: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    documentElement: { dataset: {}, style: { setProperty: vi.fn() } },
  });
  return { data, stub };
});

let hookUnsub: (() => void) | undefined;
let hookNotifications = 0;
let lastServerSnapshot: (() => unknown) | undefined;

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useSyncExternalStore: <T,>(
      sub: (cb: () => void) => () => void,
      getSnapshot: () => T,
      getServerSnapshot?: () => T,
    ) => {
      lastServerSnapshot = getServerSnapshot;
      hookUnsub?.();
      hookUnsub = sub(() => {
        hookNotifications++;
      });
      return getSnapshot();
    },
  };
});

import {
  MAX_FLIGHT_PX,
  SEEK_PREVIEW_STYLES,
  buildTapeAnchors,
  clampTapeFlight,
  interpolateTapeTargetX,
  readSeekPreviewStyle,
  setSeekPreviewStyle,
  useSeekPreviewStyle,
} from '../components/DockSeekPreview';

describe('seek preview style store', () => {
  beforeEach(() => {
    hookNotifications = 0;
    lastServerSnapshot = undefined;
    storage.data.clear();
    vi.stubGlobal('localStorage', storage.stub);
  });

  afterEach(() => {
    hookUnsub?.();
    hookUnsub = undefined;
    vi.stubGlobal('localStorage', storage.stub);
  });

  it('defaults to tape when unset, legacy instant, invalid, or storage throws', () => {
    expect(readSeekPreviewStyle()).toBe('tape');

    localStorage.setItem('hm-seek-preview-style', 'instant');
    expect(readSeekPreviewStyle()).toBe('tape');

    localStorage.setItem('hm-seek-preview-style', 'bogus');
    expect(readSeekPreviewStyle()).toBe('tape');

    localStorage.setItem('hm-seek-preview-style', '');
    expect(readSeekPreviewStyle()).toBe('tape');

    vi.stubGlobal('localStorage', {
      getItem: () => {
        throw new Error('blocked');
      },
      setItem: () => {
        throw new Error('blocked');
      },
    });
    expect(readSeekPreviewStyle()).toBe('tape');
    expect(() => setSeekPreviewStyle('drum')).not.toThrow();
  });

  it('persists all styles and notifies subscribers reactively', () => {
    expect(SEEK_PREVIEW_STYLES).toEqual(['tape', 'drum']);
    expect(useSeekPreviewStyle()).toBe('tape');
    expect(lastServerSnapshot?.()).toBe('tape');

    for (const style of SEEK_PREVIEW_STYLES) {
      const before = hookNotifications;
      setSeekPreviewStyle(style);
      expect(localStorage.getItem('hm-seek-preview-style')).toBe(style);
      expect(readSeekPreviewStyle()).toBe(style);
      expect(useSeekPreviewStyle()).toBe(style);
      expect(hookNotifications).toBe(before + 1);
    }

    hookUnsub?.();
    hookUnsub = undefined;
    const afterUnsub = hookNotifications;
    setSeekPreviewStyle('drum');
    expect(hookNotifications).toBe(afterUnsub);
  });
});

function makeLine(
  t: number,
  text: string,
  opts?: { end?: number | null; words?: LyricsLine['words'] },
): LyricsLine {
  return {
    t,
    text,
    end: opts?.end ?? null,
    words: opts?.words ?? null,
    opposite: false,
    bg: null,
  };
}

describe('buildTapeAnchors', () => {
  it('groups multi-syllable words on word-timed lines into single anchors', () => {
    const lines: LyricsLine[] = [
      makeLine(1000, 'Синий неон', {
        end: 2600,
        words: [
          { t: 1000, end: 1350, text: 'Си', part: true },
          { t: 1350, end: 1700, text: 'ний', part: false },
          { t: 1800, end: 2150, text: 'не', part: true },
          { t: 2150, end: 2600, text: 'он', part: false },
        ],
      }),
    ];

    const anchors = buildTapeAnchors(lines);
    expect(anchors).toEqual([
      { text: 'Синий', t0: 1000, t1: 1700, lineIdx: 0 },
      { text: 'неон', t0: 1800, t1: 2600, lineIdx: 0 },
    ]);
  });

  it('interpolates line-timed words evenly across line duration and skips empty lines', () => {
    const lines: LyricsLine[] = [
      makeLine(1000, '   '),
      makeLine(2000, 'Первый  второй   третий'),
      makeLine(5000, 'Финал'),
    ];

    const anchors = buildTapeAnchors(lines);
    expect(anchors).toEqual([
      { text: 'Первый', t0: 2000, t1: 3000, lineIdx: 1 },
      { text: 'второй', t0: 3000, t1: 4000, lineIdx: 1 },
      { text: 'третий', t0: 4000, t1: 5000, lineIdx: 1 },
      { text: 'Финал', t0: 5000, t1: 9000, lineIdx: 2 },
    ]);
  });

  it('inserts an interlude marker during long breakAt gaps', () => {
    const lines: LyricsLine[] = [
      makeLine(1000, 'Куплет', { end: 3000 }),
      makeLine(12000, 'Припев'),
    ];

    const anchors = buildTapeAnchors(lines);
    expect(anchors.some((a) => a.text === '♪' && a.t0 >= 3000 && a.t1 === 12000)).toBe(true);
  });
});

describe('interpolateTapeTargetX', () => {
  const anchors = [
    { text: 'раз', t0: 1000, t1: 1500, lineIdx: 0 },
    { text: 'два', t0: 2000, t1: 2500, lineIdx: 0 },
    { text: 'три', t0: 2500, t1: 3000, lineIdx: 0 },
  ];
  const centerPxs = [100, 200, 300];

  it('clamps below the first and above the last anchor', () => {
    expect(interpolateTapeTargetX(anchors, centerPxs, 0)).toBe(100);
    expect(interpolateTapeTargetX(anchors, centerPxs, 1000)).toBe(100);
    expect(interpolateTapeTargetX(anchors, centerPxs, 3000)).toBe(300);
    expect(interpolateTapeTargetX(anchors, centerPxs, 9999)).toBe(300);
  });

  it('interpolates mid-word and stays monotonically non-decreasing across gaps', () => {
    const midFirst = interpolateTapeTargetX(anchors, centerPxs, 1250);
    expect(midFirst).toBeGreaterThan(100);
    expect(midFirst).toBeLessThan(200);

    let prev = interpolateTapeTargetX(anchors, centerPxs, 500);
    for (let ms = 600; ms <= 3500; ms += 50) {
      const cur = interpolateTapeTargetX(anchors, centerPxs, ms);
      expect(cur).toBeGreaterThanOrEqual(prev);
      prev = cur;
    }
  });
});

describe('clampTapeFlight', () => {
  it('bounds huge scrub jumps to maxFlight distance in both directions', () => {
    expect(MAX_FLIGHT_PX).toBe(210);
    expect(clampTapeFlight(0, 1000, 210)).toBe(790);
    expect(Math.abs(1000 - clampTapeFlight(0, 1000, 210))).toBe(210);

    expect(clampTapeFlight(1000, 0, 210)).toBe(210);
    expect(Math.abs(0 - clampTapeFlight(1000, 0, 210))).toBe(210);

    expect(clampTapeFlight(100, 250, 210)).toBe(100);
    expect(clampTapeFlight(250, 40, 210)).toBe(250);
  });
});
