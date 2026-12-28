import { afterEach, describe, expect, it, vi } from 'vitest';
import { placeFloatingPanel } from '../components/FloatingPanel';

function rect(left: number, top: number, width: number, height: number): DOMRect {
  return {
    left,
    top,
    right: left + width,
    bottom: top + height,
    width,
    height,
    x: left,
    y: top,
    toJSON: () => ({}),
  };
}

function stubViewport(opts: {
  vw: number;
  vh: number;
  topBarBottom?: number;
  dockHeight?: number;
}) {
  vi.stubGlobal('window', {
    innerWidth: opts.vw,
    innerHeight: opts.vh,
  });
  vi.stubGlobal('document', {
    querySelector: (selector: string) => {
      if (selector === '.hm-topbar' && opts.topBarBottom !== undefined) {
        return { getBoundingClientRect: () => rect(0, 0, opts.vw, opts.topBarBottom ?? 0) };
      }
      if (selector === '.hm-dock' && opts.dockHeight !== undefined) {
        return { getBoundingClientRect: () => rect(0, opts.vh - (opts.dockHeight ?? 0), opts.vw, opts.dockHeight ?? 0) };
      }
      return null;
    },
  });
}

describe('placeFloatingPanel', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('keeps top + maxHeight strictly above the viewport bottom and desktop dock', () => {
    stubViewport({ vw: 1280, vh: 800, topBarBottom: 56, dockHeight: 80 });
    const pos = placeFloatingPanel(rect(280, 140, 88, 30), 384, 440, 'left');
    const bottomPad = 80 + 8;

    expect(pos.top).toBe(176);
    expect(pos.maxHeight).toBeDefined();
    expect(pos.top + (pos.maxHeight ?? 0)).toBeLessThanOrEqual(800 - bottomPad);
  });

  it('uses default bottom padding when dock is absent', () => {
    stubViewport({ vw: 1280, vh: 700 });
    const pos = placeFloatingPanel(rect(100, 120, 80, 30), 384, 440, 'left');

    expect(pos.top).toBe(156);
    expect(pos.maxHeight).toBe(700 - 12 - 156);
    expect(pos.top + (pos.maxHeight ?? 0)).toBeLessThanOrEqual(700 - 12);
  });

  it('flips above the anchor when space below is tight near the bottom of the screen', () => {
    stubViewport({ vw: 1280, vh: 800, topBarBottom: 56, dockHeight: 80 });
    const anchor = rect(300, 620, 90, 32); // bottom = 652; spaceBelow = 712 - 658 = 54
    const pos = placeFloatingPanel(anchor, 384, 440, 'left');
    const topPad = 56 + 6;

    expect(pos.top).toBeGreaterThanOrEqual(topPad);
    expect(pos.top).toBeLessThan(anchor.top);
    expect(pos.maxHeight).toBe(Math.floor(anchor.top - 6 - topPad));
    expect(pos.top + Math.min(440, pos.maxHeight ?? 0)).toBeLessThanOrEqual(anchor.top - 6);
  });

  it('clamps left inside [8, vw - width - 8] for left and right alignment', () => {
    stubViewport({ vw: 1000, vh: 800 });

    const leftOverflow = placeFloatingPanel(rect(2, 100, 40, 30), 384, 300, 'left');
    expect(leftOverflow.left).toBe(8);

    const rightOverflow = placeFloatingPanel(rect(900, 100, 80, 30), 384, 300, 'left');
    expect(rightOverflow.left).toBe(1000 - 384 - 8);

    const rightAlignedNearLeft = placeFloatingPanel(rect(10, 100, 40, 30), 256, 300, 'right');
    expect(rightAlignedNearLeft.left).toBe(8);

    const rightAlignedNearRight = placeFloatingPanel(rect(960, 100, 36, 30), 256, 300, 'right');
    expect(rightAlignedNearRight.left).toBe(1000 - 256 - 8);
  });
});
