import { describe, expect, it } from 'vitest';
import { circleOverlapArea, circleSegmentArea, layoutTwoCircleVenn, solveCircleDistance } from './vennMath';

describe('vennMath', () => {
  it('computes exact segment and circle overlap areas for boundary cases', () => {
    const r = 50;
    expect(circleSegmentArea(r, 0)).toBe(0);
    expect(circleSegmentArea(r, r)).toBeCloseTo(0.5 * Math.PI * r * r, 4);
    expect(circleSegmentArea(r, 2 * r)).toBeCloseTo(Math.PI * r * r, 4);

    // Disjoint circles have 0 overlap
    expect(circleOverlapArea(40, 50, 95)).toBe(0);
    // Fully contained circle has area equal to smaller circle
    expect(circleOverlapArea(30, 60, 20)).toBeCloseTo(Math.PI * 30 * 30, 4);
  });

  it('solves center distance matching target overlap area', () => {
    const r1 = 60;
    const r2 = 50;
    const maxArea = Math.PI * 50 * 50;
    for (const frac of [0.1, 0.35, 0.6, 0.85]) {
      const target = maxArea * frac;
      const d = solveCircleDistance(r1, r2, target);
      expect(circleOverlapArea(r1, r2, d)).toBeCloseTo(target, 3);
    }
    expect(solveCircleDistance(r1, r2, 0)).toBe(r1 + r2);
    expect(solveCircleDistance(r1, r2, maxArea)).toBe(Math.abs(r1 - r2));
  });

  it('produces valid, monotonically closer layouts as compatibility rises', () => {
    const low = layoutTwoCircleVenn({ myCount: 120, theirCount: 120, scorePct: 15 });
    const mid = layoutTwoCircleVenn({ myCount: 120, theirCount: 120, scorePct: 55 });
    const high = layoutTwoCircleVenn({ myCount: 120, theirCount: 120, scorePct: 95 });
    const zero = layoutTwoCircleVenn({ myCount: 120, theirCount: 120, scorePct: 0 });
    const unknown = layoutTwoCircleVenn({ myCount: 0, theirCount: 0, scorePct: null });

    expect(zero.intersects).toBe(false);
    expect(unknown.intersects).toBe(false);
    expect(low.intersects).toBe(true);
    expect(low.cx2 - low.cx1).toBeGreaterThan(mid.cx2 - mid.cx1);
    expect(mid.cx2 - mid.cx1).toBeGreaterThan(high.cx2 - high.cx1);
    // Even at 100%, circles stay distinct and within SVG bounds
    const full = layoutTwoCircleVenn({ myCount: 500, theirCount: 10, scorePct: 100, viewWidth: 360, viewHeight: 190 });
    expect(full.r1).toBeGreaterThan(full.r2);
    expect(full.cx1 - full.r1).toBeGreaterThanOrEqual(19.5);
    expect(full.cx2 + full.r2).toBeLessThanOrEqual(340.5);
  });
});
