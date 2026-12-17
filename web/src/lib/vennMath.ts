/**
 * Exact 2-circle Euler / Venn geometry derived from `benfred/venn.js` (`src/circleintersection.js`):
 * circle radii scale gently with each listener's collection size, and center separation `d` is solved
 * via binary search so the geometric lens overlap area matches the target compatibility ratio.
 */

export interface TwoCircleVennLayout {
  cx1: number;
  cx2: number;
  cy: number;
  r1: number;
  r2: number;
  /** X coordinate optically centered inside the overlap lens (or midpoint when disjoint). */
  lensCenterX: number;
  /** True when the two circles geometrically intersect. */
  intersects: boolean;
}

/** Circular segment area of radius `r` and sagitta width `w` (Wolfram / `venn.js`). */
export function circleSegmentArea(r: number, w: number): number {
  if (r <= 0 || w <= 0) return 0;
  if (w >= 2 * r) return Math.PI * r * r;
  const clamped = Math.min(1, Math.max(-1, 1 - w / r));
  return r * r * Math.acos(clamped) - (r - w) * Math.sqrt(Math.max(0, w * (2 * r - w)));
}

/** Exact overlap area of two circles `(r1, r2)` separated by center distance `d`. */
export function circleOverlapArea(r1: number, r2: number, d: number): number {
  if (r1 <= 0 || r2 <= 0) return 0;
  if (d >= r1 + r2) return 0;
  if (d <= Math.abs(r1 - r2)) {
    const small = Math.min(r1, r2);
    return Math.PI * small * small;
  }
  const w1 = r1 - (d * d - r2 * r2 + r1 * r1) / (2 * d);
  const w2 = r2 - (d * d - r1 * r1 + r2 * r2) / (2 * d);
  return circleSegmentArea(r1, w1) + circleSegmentArea(r2, w2);
}

/**
 * Solve center distance `d` such that `circleOverlapArea(r1, r2, d) ≈ targetArea`.
 * Since overlap area is strictly monotonically decreasing on `[|r1 - r2|, r1 + r2]`,
 * 40 iterations of bisection yield sub-1e-9 accuracy with zero divergence risk.
 */
export function solveCircleDistance(r1: number, r2: number, targetArea: number): number {
  const minR = Math.min(r1, r2);
  const maxOverlap = Math.PI * minR * minR;
  if (targetArea <= 0) return r1 + r2;
  if (targetArea >= maxOverlap) return Math.abs(r1 - r2);

  let lo = Math.abs(r1 - r2);
  let hi = r1 + r2;
  for (let i = 0; i < 40; i++) {
    const mid = (lo + hi) * 0.5;
    if (circleOverlapArea(r1, r2, mid) > targetArea) {
      lo = mid;
    } else {
      hi = mid;
    }
  }
  return (lo + hi) * 0.5;
}

/**
 * Compute proportional 2-circle Euler/Venn layout centered inside a `viewWidth × viewHeight` SVG.
 * Uses soft logarithmic/square-root radius scaling clamped to `[minR, maxR]` so huge vs tiny
 * libraries visibly convey relative scale while staying comfortably tappable.
 */
export function layoutTwoCircleVenn(opts: {
  myCount: number;
  theirCount: number;
  scorePct: number | null;
  viewWidth?: number;
  viewHeight?: number;
}): TwoCircleVennLayout {
  const viewWidth = opts.viewWidth ?? 360;
  const viewHeight = opts.viewHeight ?? 190;
  const cy = viewHeight * 0.5;

  const baseR = Math.min(viewHeight * 0.37, 70);
  const minR = baseR * 0.76;
  const maxR = baseR * 1.08;

  const a = Math.max(1, opts.myCount);
  const b = Math.max(1, opts.theirCount);
  // Square-root area proportionality softly compressed toward 1:1 so small profiles stay legible
  const rawRatio = Math.sqrt(a / b);
  const compressed = Math.pow(rawRatio, 0.35);
  const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

  let r1 = clamp(baseR * compressed, minR, maxR);
  let r2 = clamp(baseR / compressed, minR, maxR);

  // Target overlap ratio relative to the smaller circle's area:
  // clamp 100% -> 0.86 so both rings remain visually distinct & clickable even at 100% match.
  const pct = opts.scorePct == null ? null : clamp(opts.scorePct, 0, 100);
  const minArea = Math.PI * Math.min(r1, r2) ** 2;
  let dist: number;
  if (pct == null || pct === 0) {
    // Disjoint with a subtle breathing gap
    dist = r1 + r2 + (pct === 0 ? 10 : 14);
  } else {
    const overlapFrac = 0.06 + (pct / 100) * 0.80;
    dist = solveCircleDistance(r1, r2, minArea * overlapFrac);
  }

  // Ensure the combined span fits comfortably inside `viewWidth` with horizontal padding
  const padX = 20;
  const totalSpan = r1 + dist + r2;
  const maxSpan = viewWidth - padX * 2;
  if (totalSpan > maxSpan && totalSpan > 0) {
    const s = maxSpan / totalSpan;
    r1 *= s;
    r2 *= s;
    dist *= s;
  }

  const leftEdge = (viewWidth - (r1 + dist + r2)) * 0.5;
  const cx1 = leftEdge + r1;
  const cx2 = cx1 + dist;
  const intersects = dist < r1 + r2 - 0.5;
  // Optical center of the overlap lens: midpoint between inner overlap bounds
  const lensLeft = Math.max(cx1 - r1, cx2 - r2);
  const lensRight = Math.min(cx1 + r1, cx2 + r2);
  const lensCenterX = intersects ? (lensLeft + lensRight) * 0.5 : (cx1 + cx2) * 0.5;

  return { cx1, cx2, cy, r1, r2, lensCenterX, intersects };
}
