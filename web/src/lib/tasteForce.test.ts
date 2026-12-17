import { describe, expect, it } from 'vitest';
import {
  MAX_ZOOM,
  MIN_ZOOM,
  WORLD_CENTER,
  centerOnWorldPoint,
  clampScale,
  createForceNodes,
  stepForce,
  zoomAroundPoint,
} from './tasteForce';

describe('tasteForce', () => {
  it('separates overlapping nodes and settles cleanly to rest', () => {
    const nodes = createForceNodes(
      [
        { id: 1, x: 0, y: 0 },
        { id: 2, x: 0.001, y: 0 },
      ],
      1,
    );
    const edges = [{ source: 1, target: 2, matchPct: 80 }];

    let settled = false;
    for (let i = 0; i < 300; i++) {
      settled = stepForce(nodes, edges, null, 1 / 60);
      if (settled) break;
    }
    const dist = Math.hypot(nodes[1].x - nodes[0].x, nodes[1].y - nodes[0].y);
    expect(dist).toBeGreaterThan(nodes[0].radius + nodes[1].radius);
    expect(settled).toBe(true);
  });

  it('tugs connected neighbors when dragging a node while keeping dragged node pinned', () => {
    const nodes = createForceNodes(
      [
        { id: 1, x: -0.3, y: 0 },
        { id: 2, x: 0.3, y: 0 },
      ],
      1,
    );
    const edges = [{ source: 1, target: 2, matchPct: 90 }];
    const initialX2 = nodes[1].x;

    // Drag node 1 far to the right
    nodes[0].x = WORLD_CENTER + 180;
    nodes[0].y = WORLD_CENTER;
    for (let i = 0; i < 20; i++) {
      const done = stepForce(nodes, edges, 1, 1 / 60);
      expect(done).toBe(false);
    }
    expect(nodes[0].x).toBe(WORLD_CENTER + 180);
    expect(nodes[1].x).not.toBe(initialX2);
  });

  it('keeps pointer world coordinate invariant under zoomAroundPoint and clamps zoom', () => {
    expect(clampScale(0.1)).toBe(MIN_ZOOM);
    expect(clampScale(10)).toBe(MAX_ZOOM);

    const vp = { x: 40, y: -25, scale: 1.2 };
    const px = 210;
    const py = 175;
    const worldBeforeX = (px - vp.x) / vp.scale;
    const worldBeforeY = (py - vp.y) / vp.scale;

    const next = zoomAroundPoint(vp, 2.1, px, py);
    const worldAfterX = (px - next.x) / next.scale;
    const worldAfterY = (py - next.y) / next.scale;

    expect(worldAfterX).toBeCloseTo(worldBeforeX, 6);
    expect(worldAfterY).toBeCloseTo(worldBeforeY, 6);

    const centered = centerOnWorldPoint(400, 300, 1.5, 680);
    expect(400 * centered.scale + centered.x).toBeCloseTo(340, 6);
    expect(300 * centered.scale + centered.y).toBeCloseTo(340, 6);
  });

  it('fans out a dense central cluster with enough clearance for avatars and username labels', () => {
    const raw = Array.from({ length: 8 }, (_, i) => ({
      id: i + 1,
      x: Math.cos(i) * 0.02,
      y: Math.sin(i) * 0.02,
    }));
    const nodes = createForceNodes(raw, 1);
    const edges = raw.slice(1).map((n) => ({ source: 1, target: n.id, matchPct: 60 }));
    for (let i = 0; i < 60; i++) {
      if (stepForce(nodes, edges, null, 1 / 60)) break;
    }
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const d = Math.hypot(nodes[i].x - nodes[j].x, nodes[i].y - nodes[j].y);
        expect(d).toBeGreaterThan(nodes[i].radius + nodes[j].radius + 16);
      }
    }
  });
});
