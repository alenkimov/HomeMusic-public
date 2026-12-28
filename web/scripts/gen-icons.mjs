// Generates the PWA icons (PNG) and canonical icon.svg with Node built-ins only.
// Usage: node scripts/gen-icons.mjs  → public/icons/*.png and icon.svg
import { mkdirSync, writeFileSync } from 'node:fs';
import { deflateSync } from 'node:zlib';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const out = join(dirname(fileURLToPath(import.meta.url)), '..', 'public', 'icons');
mkdirSync(out, { recursive: true });

const BG = [19, 19, 22]; // #131316 Obsidian
const EMERALD = [66, 214, 117]; // #42D675 Emerald
const RIM_ALPHA = 0.24;

const MARK_PATH =
  'M 240 128 C 240 154, 168 224, 98 224 C 50 224, 28 186, 28 128 C 28 70, 50 32, 98 32 C 168 32, 240 102, 240 128 Z ' +
  'M 74 94 A 14 14 0 0 1 102 94 L 102 162 A 14 14 0 0 1 74 162 Z ' +
  'M 126 115 A 14 14 0 0 1 154 115 L 154 141 A 14 14 0 0 1 126 141 Z';

// --- PNG encoder ---------------------------------------------------------------------------------
const crcTable = new Uint32Array(256).map((_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});
function crc32(buf) {
  let c = 0xffffffff;
  for (const b of buf) c = crcTable[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}
function chunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const td = Buffer.concat([Buffer.from(type, 'ascii'), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(td));
  return Buffer.concat([len, td, crc]);
}
function png(size, rgba) {
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // RGBA
  const raw = Buffer.alloc((size * 4 + 1) * size);
  for (let y = 0; y < size; y++) {
    raw[y * (size * 4 + 1)] = 0;
    rgba.copy(raw, y * (size * 4 + 1) + 1, y * size * 4, (y + 1) * size * 4);
  }
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr),
    chunk('IDAT', deflateSync(raw, { level: 9 })),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

// --- Geometry in 256×256 master space ------------------------------------------------------------
const PLECTRUM_CURVES = [
  [240, 128, 240, 154, 168, 224, 98, 224],
  [98, 224, 50, 224, 28, 186, 28, 128],
  [28, 128, 28, 70, 50, 32, 98, 32],
  [98, 32, 168, 32, 240, 102, 240, 128],
];

const STEPS_PER_CURVE = 128;
const polyPts = [];
for (const [x0, y0, x1, y1, x2, y2, x3, y3] of PLECTRUM_CURVES) {
  for (let i = 0; i < STEPS_PER_CURVE; i++) {
    const t = i / STEPS_PER_CURVE;
    const mt = 1 - t;
    const px = mt * mt * mt * x0 + 3 * mt * mt * t * x1 + 3 * mt * t * t * x2 + t * t * t * x3;
    const py = mt * mt * mt * y0 + 3 * mt * mt * t * y1 + 3 * mt * t * t * y2 + t * t * t * y3;
    polyPts.push([px, py]);
  }
}

const edges = polyPts.map((p, i) => {
  const q = polyPts[(i + 1) % polyPts.length];
  return [p[0], p[1], q[0], q[1], Math.min(p[1], q[1]), Math.max(p[1], q[1])];
});

function inVerticalCapsule(x, y, cx, yTop, yBot, r) {
  const clampedY = y < yTop ? yTop : y > yBot ? yBot : y;
  const dx = x - cx;
  const dy = y - clampedY;
  return dx * dx + dy * dy <= r * r;
}

function inPlectrumMark(x, y) {
  if (x < 28 || x > 240 || y < 32 || y > 224) return false;
  if (inVerticalCapsule(x, y, 88, 94, 162, 14)) return false;
  if (inVerticalCapsule(x, y, 140, 115, 141, 14)) return false;
  let inside = false;
  for (let i = 0; i < edges.length; i++) {
    const e = edges[i];
    if (y >= e[4] && y < e[5]) {
      const ix = e[0] + ((y - e[1]) * (e[2] - e[0])) / (e[3] - e[1]);
      if (x < ix) inside = !inside;
    }
  }
  return inside;
}

// Signed distance to rect [2, 2, 254, 254] with corner radius 56.
function sdTile(x, y) {
  const dx = Math.abs(x - 128) - (126 - 56);
  const dy = Math.abs(y - 128) - (126 - 56);
  const ox = dx > 0 ? dx : 0;
  const oy = dy > 0 ? dy : 0;
  const inner = dx > dy ? dx : dy;
  return Math.hypot(ox, oy) + (inner < 0 ? inner : 0) - 56;
}

/** kind: 'any' (rounded square + inner rim), 'maskable' (full bleed, 0.60), or 'apple' (full bleed, 0.66). */
function render(size, kind) {
  const SS = 4;
  const scale = kind === 'maskable' ? 0.6 : kind === 'apple' ? 0.66 : 0.68;
  const offset = 128 * (1 - scale);
  const buf = Buffer.alloc(size * size * 4);
  const n = SS * SS;

  for (let py = 0; py < size; py++) {
    for (let px = 0; px < size; px++) {
      let pr = 0;
      let pg = 0;
      let pb = 0;
      let pa = 0;

      for (let sy = 0; sy < SS; sy++) {
        const v = ((py + (sy + 0.5) / SS) / size) * 256;
        const my = (v - offset) / scale;
        for (let sx = 0; sx < SS; sx++) {
          const u = ((px + (sx + 0.5) / SS) / size) * 256;
          const mx = (u - offset) / scale;

          let cr = 0;
          let cg = 0;
          let cb = 0;
          let ca = 0;

          if (kind === 'any') {
            const d = sdTile(u, v);
            if (d <= 0) {
              cr = BG[0];
              cg = BG[1];
              cb = BG[2];
              ca = 1;
              if (inPlectrumMark(mx, my)) {
                cr = EMERALD[0];
                cg = EMERALD[1];
                cb = EMERALD[2];
              } else if (d >= -2) {
                cr = EMERALD[0] * RIM_ALPHA + BG[0] * (1 - RIM_ALPHA);
                cg = EMERALD[1] * RIM_ALPHA + BG[1] * (1 - RIM_ALPHA);
                cb = EMERALD[2] * RIM_ALPHA + BG[2] * (1 - RIM_ALPHA);
              }
            } else if (d <= 2) {
              cr = EMERALD[0];
              cg = EMERALD[1];
              cb = EMERALD[2];
              ca = RIM_ALPHA;
            }
          } else {
            ca = 1;
            if (inPlectrumMark(mx, my)) {
              cr = EMERALD[0];
              cg = EMERALD[1];
              cb = EMERALD[2];
            } else {
              cr = BG[0];
              cg = BG[1];
              cb = BG[2];
            }
          }

          pr += cr * ca;
          pg += cg * ca;
          pb += cb * ca;
          pa += ca;
        }
      }

      const i = (py * size + px) * 4;
      if (pa > 0) {
        buf[i] = Math.round(pr / pa);
        buf[i + 1] = Math.round(pg / pa);
        buf[i + 2] = Math.round(pb / pa);
        buf[i + 3] = Math.round((pa / n) * 255);
      }
    }
  }
  return png(size, buf);
}

const targets = [
  ['icon-192.png', 192, 'any'],
  ['icon-512.png', 512, 'any'],
  ['maskable-192.png', 192, 'maskable'],
  ['maskable-512.png', 512, 'maskable'],
  ['apple-touch-icon.png', 180, 'apple'],
];
for (const [name, size, kind] of targets) {
  writeFileSync(join(out, name), render(size, kind));
  console.log('wrote', name);
}

writeFileSync(
  join(out, 'icon.svg'),
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
  <rect x="2" y="2" width="252" height="252" rx="56" fill="#131316" stroke="#42D675" stroke-opacity="0.24" stroke-width="4"/>
  <g transform="translate(40.96,40.96) scale(0.68)">
    <path d="${MARK_PATH}" fill="#42D675" fill-rule="evenodd"/>
  </g>
</svg>
`,
);
console.log('wrote icon.svg');
