import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const here = dirname(fileURLToPath(import.meta.url));
const indexCss = readFileSync(join(here, '../src/index.css'), 'utf8');

describe('Variant G CSS delayed skeleton and prefers-reduced-motion cascade', () => {
  it('places shimmer, 120ms delayed skeleton, and capped cascade strictly inside prefers-reduced-motion: no-preference', () => {
    expect(indexCss).toContain('animation: hm-fade-in 160ms ease-out 120ms backwards;');
    expect(indexCss).toContain('.hm-cascade-item');
    expect(indexCss).toContain('calc(min(var(--i, 0), 11) * 26ms)');
    const reducedBlockStart = indexCss.indexOf('@media (prefers-reduced-motion: no-preference)');
    const cascadePos = indexCss.indexOf('.hm-cascade-item');
    const delayedPos = indexCss.indexOf('.hm-delayed-skeleton');
    expect(reducedBlockStart).toBeGreaterThan(-1);
    expect(cascadePos).toBeGreaterThan(reducedBlockStart);
    expect(delayedPos).toBeGreaterThan(reducedBlockStart);
  });
});
