/**
 * Lightweight deterministic spring-physics & pan/zoom viewport engine for the 2D Community Taste Map.
 * Inspired by `vasturiano/react-force-graph` and `shreyasrama/spotify-playlist-graph`:
 * - Nodes start at their backend MDS taste coordinates and stay gently tethered to them
 * - Similarity edges act as soft springs (higher match % = stronger, shorter pull)
 * - Circle collision repulsion keeps avatars readable at every zoom level
 * - Dragging a node interactively tugs its taste neighborhood and settles to zero CPU once calm.
 */

export interface ForceNode {
  id: number;
  /** Target MDS anchor in world coordinates. */
  ax: number;
  ay: number;
  /** Live simulated position in world coordinates. */
  x: number;
  y: number;
  vx: number;
  vy: number;
  radius: number;
}

export interface ForceEdge {
  source: number;
  target: number;
  matchPct: number;
}

export interface ViewportTransform {
  x: number;
  y: number;
  scale: number;
}

export const WORLD_CENTER = 340;
export const WORLD_RADIUS = 250;
export const MIN_ZOOM = 0.6;
export const MAX_ZOOM = 2.8;

export function createForceNodes(
  rawNodes: ReadonlyArray<{ id: number; x: number; y: number }>,
  meId: number,
): ForceNode[] {
  return rawNodes.map((n) => {
    const ax = WORLD_CENTER + n.x * WORLD_RADIUS;
    const ay = WORLD_CENTER + n.y * WORLD_RADIUS;
    return {
      id: n.id,
      ax,
      ay,
      x: ax,
      y: ay,
      vx: 0,
      vy: 0,
      radius: n.id === meId ? 24 : 20,
    };
  });
}

/**
 * Advance the spring-collision simulation by one tick (`dt` in seconds, clamped for stability).
 * Returns `true` when kinetic energy is below rest threshold (simulation settled).
 */
export function stepForce(
  nodes: ForceNode[],
  edges: readonly ForceEdge[],
  draggedId: number | null,
  dt = 1 / 60,
): boolean {
  const step = Math.min(0.033, Math.max(0.005, dt));
  const byId = new Map<number, ForceNode>();
  for (const n of nodes) byId.set(n.id, n);

  // 1. Soft spring tether toward deterministic MDS anchor so taste geography never drifts away
  const kAnchor = 4.2;
  for (const n of nodes) {
    if (n.id === draggedId) {
      n.vx = 0;
      n.vy = 0;
      continue;
    }
    n.vx += (n.ax - n.x) * kAnchor * step;
    n.vy += (n.ay - n.y) * kAnchor * step;
  }

  // 2. Elastic edge springs — dragging a node pulls close taste neighbors slightly
  for (const e of edges) {
    const a = byId.get(e.source);
    const b = byId.get(e.target);
    if (!a || !b) continue;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const dist = Math.hypot(dx, dy) || 0.001;
    const anchorDist = Math.hypot(b.ax - a.ax, b.ay - a.ay);
    const strength = 0.65 + (Math.min(100, Math.max(0, e.matchPct)) / 100) * 1.9;
    const rest = Math.max(a.radius + b.radius + 42, anchorDist * 0.96);
    const force = (dist - rest) * strength * step;
    const fx = (dx / dist) * force;
    const fy = (dy / dist) * force;
    if (a.id !== draggedId) {
      a.vx += fx;
      a.vy += fy;
    }
    if (b.id !== draggedId) {
      b.vx -= fx;
      b.vy -= fy;
    }
  }

  // 3. Pairwise collision repulsion (with extra vertical clearance for username labels below avatars)
  const minGap = 36;
  for (let i = 0; i < nodes.length; i++) {
    const a = nodes[i];
    for (let j = i + 1; j < nodes.length; j++) {
      const b = nodes[j];
      let dx = b.x - a.x;
      let dy = b.y - a.y;
      let dist = Math.hypot(dx, dy);
      // Extra clearance when two nodes are stacked vertically so username labels stay legible
      const verticalBias = dist > 0.001 ? Math.abs(dy) / dist : 0;
      const minDist = a.radius + b.radius + minGap + verticalBias * 14;
      if (dist < minDist) {
        if (dist < 0.001) {
          const ang = (i * 2.39996 + j * 1.1) % (Math.PI * 2);
          dx = Math.cos(ang);
          dy = Math.sin(ang);
          dist = 1;
        }
        const push = (minDist - dist) * 18 * step;
        const px = (dx / dist) * push;
        const py = (dy / dist) * push;
        if (a.id !== draggedId) {
          a.vx -= px;
          a.vy -= py;
        }
        if (b.id !== draggedId) {
          b.vx += px;
          b.vy += py;
        }
      }
    }
  }

  // 4. Integrate velocity with viscous damping and check kinetic energy
  const damping = Math.pow(0.84, step * 60);
  let maxSpeed = 0;
  for (const n of nodes) {
    if (n.id === draggedId) continue;
    n.vx *= damping;
    n.vy *= damping;
    n.x += n.vx * step * 18;
    n.y += n.vy * step * 18;
    const speed = Math.hypot(n.vx, n.vy);
    if (speed > maxSpeed) maxSpeed = speed;
  }

  return draggedId === null && maxSpeed < 0.04;
}

export function clampScale(scale: number): number {
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, scale));
}

/**
 * Zoom around a specific point `(px, py)` in SVG viewBox coordinates so the world point
 * under the pointer stays visually pinned while zooming in or out.
 */
export function zoomAroundPoint(
  vp: ViewportTransform,
  nextScale: number,
  px: number,
  py: number,
): ViewportTransform {
  const clamped = clampScale(nextScale);
  const ratio = clamped / vp.scale;
  return {
    scale: clamped,
    x: px - (px - vp.x) * ratio,
    y: py - (py - vp.y) * ratio,
  };
}

/** Center the viewport on a world coordinate `(wx, wy)` at `scale` inside a `size × size` viewBox. */
export function centerOnWorldPoint(
  wx: number,
  wy: number,
  scale: number,
  viewSize = WORLD_CENTER * 2,
): ViewportTransform {
  const s = clampScale(scale);
  return {
    scale: s,
    x: viewSize * 0.5 - wx * s,
    y: viewSize * 0.5 - wy * s,
  };
}
