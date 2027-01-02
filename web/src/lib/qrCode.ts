// Zero-dependency ISO/IEC 18004 Byte-mode QR Code matrix encoder (versions 1-10, ECC M/L).

type EccLevel = 'M' | 'L';

interface VersionSpec {
  version: number;
  dataCodewords: number;
  ecPerBlock: number;
  blocksG1: number;
  dataPerBlockG1: number;
  blocksG2: number;
  dataPerBlockG2: number;
}

// ISO/IEC 18004 Table 9 capacities (single-table for byte mode, versions 1-10).
const SPECS_M: readonly VersionSpec[] = [
  { version: 1, dataCodewords: 16, ecPerBlock: 10, blocksG1: 1, dataPerBlockG1: 16, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 2, dataCodewords: 28, ecPerBlock: 16, blocksG1: 1, dataPerBlockG1: 28, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 3, dataCodewords: 44, ecPerBlock: 26, blocksG1: 1, dataPerBlockG1: 44, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 4, dataCodewords: 64, ecPerBlock: 18, blocksG1: 2, dataPerBlockG1: 32, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 5, dataCodewords: 86, ecPerBlock: 24, blocksG1: 2, dataPerBlockG1: 43, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 6, dataCodewords: 108, ecPerBlock: 16, blocksG1: 4, dataPerBlockG1: 27, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 7, dataCodewords: 124, ecPerBlock: 18, blocksG1: 4, dataPerBlockG1: 31, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 8, dataCodewords: 154, ecPerBlock: 22, blocksG1: 2, dataPerBlockG1: 38, blocksG2: 2, dataPerBlockG2: 39 },
  { version: 9, dataCodewords: 182, ecPerBlock: 22, blocksG1: 3, dataPerBlockG1: 36, blocksG2: 2, dataPerBlockG2: 37 },
  { version: 10, dataCodewords: 216, ecPerBlock: 26, blocksG1: 4, dataPerBlockG1: 43, blocksG2: 1, dataPerBlockG2: 44 },
];

const SPECS_L: readonly VersionSpec[] = [
  { version: 1, dataCodewords: 19, ecPerBlock: 7, blocksG1: 1, dataPerBlockG1: 19, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 2, dataCodewords: 34, ecPerBlock: 10, blocksG1: 1, dataPerBlockG1: 34, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 3, dataCodewords: 55, ecPerBlock: 15, blocksG1: 1, dataPerBlockG1: 55, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 4, dataCodewords: 80, ecPerBlock: 20, blocksG1: 1, dataPerBlockG1: 80, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 5, dataCodewords: 108, ecPerBlock: 26, blocksG1: 1, dataPerBlockG1: 108, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 6, dataCodewords: 136, ecPerBlock: 18, blocksG1: 2, dataPerBlockG1: 68, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 7, dataCodewords: 156, ecPerBlock: 20, blocksG1: 2, dataPerBlockG1: 78, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 8, dataCodewords: 194, ecPerBlock: 24, blocksG1: 2, dataPerBlockG1: 97, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 9, dataCodewords: 232, ecPerBlock: 30, blocksG1: 2, dataPerBlockG1: 116, blocksG2: 0, dataPerBlockG2: 0 },
  { version: 10, dataCodewords: 274, ecPerBlock: 18, blocksG1: 2, dataPerBlockG1: 68, blocksG2: 2, dataPerBlockG2: 69 },
];

const ALIGNMENT_CENTERS: readonly (readonly number[])[] = [
  [],
  [6, 18],
  [6, 22],
  [6, 26],
  [6, 30],
  [6, 34],
  [6, 22, 38],
  [6, 24, 42],
  [6, 26, 46],
  [6, 28, 50],
];

const GF_EXP = new Uint8Array(512);
const GF_LOG = new Uint8Array(256);
(() => {
  let x = 1;
  for (let i = 0; i < 255; i++) {
    GF_EXP[i] = x;
    GF_LOG[x] = i;
    x <<= 1;
    if (x & 0x100) x ^= 0x11d;
  }
  for (let i = 255; i < 512; i++) GF_EXP[i] = GF_EXP[i - 255];
})();

const gfMul = (a: number, b: number): number => (a === 0 || b === 0 ? 0 : GF_EXP[GF_LOG[a] + GF_LOG[b]]);

function rsGenerator(degree: number): Uint8Array {
  let poly = new Uint8Array([1]);
  for (let i = 0; i < degree; i++) {
    const next = new Uint8Array(poly.length + 1);
    const root = GF_EXP[i];
    for (let j = 0; j < poly.length; j++) {
      next[j] ^= poly[j];
      next[j + 1] ^= gfMul(poly[j], root);
    }
    poly = next;
  }
  return poly;
}

function rsRemainder(data: Uint8Array, degree: number): Uint8Array {
  const gen = rsGenerator(degree);
  const rem = new Uint8Array(degree);
  for (const byte of data) {
    const factor = byte ^ rem[0];
    rem.copyWithin(0, 1);
    rem[degree - 1] = 0;
    for (let i = 0; i < degree; i++) {
      rem[i] ^= gfMul(gen[i + 1], factor);
    }
  }
  return rem;
}

function selectSpec(byteLen: number): { spec: VersionSpec; level: EccLevel } {
  const fits = (spec: VersionSpec) => {
    const countBits = spec.version <= 9 ? 8 : 16;
    const totalBits = 4 + countBits + byteLen * 8;
    return totalBits <= spec.dataCodewords * 8;
  };
  for (const spec of SPECS_M) {
    if (fits(spec)) return { spec, level: 'M' };
  }
  for (const spec of SPECS_L) {
    if (fits(spec)) return { spec, level: 'L' };
  }
  throw new Error('QR payload exceeds version 10 capacity');
}

function buildCodewords(bytes: Uint8Array, spec: VersionSpec): Uint8Array {
  const bits: number[] = [];
  const pushBits = (val: number, len: number) => {
    for (let i = len - 1; i >= 0; i--) bits.push((val >>> i) & 1);
  };
  const countBits = spec.version <= 9 ? 8 : 16;
  pushBits(0b0100, 4);
  pushBits(bytes.length, countBits);
  for (const b of bytes) pushBits(b, 8);
  const maxBits = spec.dataCodewords * 8;
  for (let i = 0; i < 4 && bits.length < maxBits; i++) bits.push(0);
  while (bits.length % 8 !== 0) bits.push(0);
  const data = new Uint8Array(spec.dataCodewords);
  for (let i = 0; i < bits.length; i += 8) {
    let val = 0;
    for (let j = 0; j < 8; j++) val = (val << 1) | bits[i + j];
    data[i >>> 3] = val;
  }
  let padIdx = bits.length >>> 3;
  for (let toggle = 0; padIdx < spec.dataCodewords; toggle ^= 1, padIdx++) {
    data[padIdx] = toggle === 0 ? 0xec : 0x11;
  }
  const dataBlocks: Uint8Array[] = [];
  const ecBlocks: Uint8Array[] = [];
  let offset = 0;
  for (let i = 0; i < spec.blocksG1; i++) {
    const blk = data.subarray(offset, offset + spec.dataPerBlockG1);
    dataBlocks.push(blk);
    ecBlocks.push(rsRemainder(blk, spec.ecPerBlock));
    offset += spec.dataPerBlockG1;
  }
  for (let i = 0; i < spec.blocksG2; i++) {
    const blk = data.subarray(offset, offset + spec.dataPerBlockG2);
    dataBlocks.push(blk);
    ecBlocks.push(rsRemainder(blk, spec.ecPerBlock));
    offset += spec.dataPerBlockG2;
  }
  const total = spec.dataCodewords + (spec.blocksG1 + spec.blocksG2) * spec.ecPerBlock;
  const out = new Uint8Array(total);
  let pos = 0;
  const maxDataLen = Math.max(spec.dataPerBlockG1, spec.dataPerBlockG2);
  for (let col = 0; col < maxDataLen; col++) {
    for (const blk of dataBlocks) {
      if (col < blk.length) out[pos++] = blk[col];
    }
  }
  for (let col = 0; col < spec.ecPerBlock; col++) {
    for (const blk of ecBlocks) out[pos++] = blk[col];
  }
  return out;
}

function formatBits(level: EccLevel, mask: number): number {
  const ec = level === 'M' ? 0b00 : 0b01;
  const data = (ec << 3) | mask;
  let rem = data << 10;
  for (let i = 14; i >= 10; i--) {
    if ((rem >>> i) & 1) rem ^= 0x537 << (i - 10);
  }
  return ((data << 10) | rem) ^ 0x5412;
}

function versionBits(version: number): number {
  let rem = version << 12;
  for (let i = 17; i >= 12; i--) {
    if ((rem >>> i) & 1) rem ^= 0x1f25 << (i - 12);
  }
  return (version << 12) | rem;
}

function initMatrix(version: number): { grid: boolean[][]; fixed: boolean[][] } {
  const size = 17 + 4 * version;
  const grid = Array.from({ length: size }, () => Array<boolean>(size).fill(false));
  const fixed = Array.from({ length: size }, () => Array<boolean>(size).fill(false));
  const set = (r: number, c: number, dark: boolean) => {
    if (r >= 0 && r < size && c >= 0 && c < size) {
      grid[r][c] = dark;
      fixed[r][c] = true;
    }
  };
  const placeFinder = (tr: number, tc: number) => {
    for (let dr = -1; dr <= 7; dr++) {
      for (let dc = -1; dc <= 7; dc++) {
        const inBox = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6;
        const onBorder = dr === 0 || dr === 6 || dc === 0 || dc === 6;
        const inCore = dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4;
        set(tr + dr, tc + dc, inBox && (onBorder || inCore));
      }
    }
  };
  placeFinder(0, 0);
  placeFinder(0, size - 7);
  placeFinder(size - 7, 0);
  for (let i = 8; i < size - 8; i++) {
    set(6, i, i % 2 === 0);
    set(i, 6, i % 2 === 0);
  }
  const centers = ALIGNMENT_CENTERS[version - 1];
  for (const cr of centers) {
    for (const cc of centers) {
      if ((cr === 6 && cc === 6) || (cr === 6 && cc === size - 7) || (cr === size - 7 && cc === 6)) continue;
      for (let dr = -2; dr <= 2; dr++) {
        for (let dc = -2; dc <= 2; dc++) {
          const dark = Math.max(Math.abs(dr), Math.abs(dc)) !== 1;
          set(cr + dr, cc + dc, dark);
        }
      }
    }
  }
  set(size - 8, 8, true);
  for (let i = 0; i <= 8; i++) {
    if (i !== 6) {
      fixed[8][i] = true;
      fixed[i][8] = true;
    }
  }
  for (let i = 0; i < 8; i++) fixed[8][size - 1 - i] = true;
  for (let i = 0; i < 7; i++) fixed[size - 1 - i][8] = true;
  if (version >= 7) {
    const vb = versionBits(version);
    for (let i = 0; i < 18; i++) {
      const dark = ((vb >>> i) & 1) === 1;
      const a = size - 11 + (i % 3);
      const b = Math.floor(i / 3);
      set(a, b, dark);
      set(b, a, dark);
    }
  }
  return { grid, fixed };
}

function writeFormat(grid: boolean[][], level: EccLevel, mask: number): void {
  const size = grid.length;
  const fb = formatBits(level, mask);
  const bit = (idx: number) => ((fb >>> idx) & 1) === 1;
  for (let i = 0; i <= 5; i++) grid[8][i] = bit(14 - i);
  grid[8][7] = bit(8);
  grid[8][8] = bit(7);
  grid[7][8] = bit(6);
  for (let i = 0; i <= 5; i++) grid[5 - i][8] = bit(5 - i);
  for (let i = 0; i < 7; i++) grid[size - 1 - i][8] = bit(14 - i);
  for (let i = 0; i < 8; i++) grid[8][size - 8 + i] = bit(7 - i);
}

function maskHit(mask: number, r: number, c: number): boolean {
  switch (mask) {
    case 0: return (r + c) % 2 === 0;
    case 1: return r % 2 === 0;
    case 2: return c % 3 === 0;
    case 3: return (r + c) % 3 === 0;
    case 4: return (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0;
    case 5: return ((r * c) % 2) + ((r * c) % 3) === 0;
    case 6: return (((r * c) % 2) + ((r * c) % 3)) % 2 === 0;
    default: return (((r + c) % 2) + ((r * c) % 3)) % 2 === 0;
  }
}

function placeData(grid: boolean[][], fixed: boolean[][], codewords: Uint8Array): void {
  const size = grid.length;
  const totalBits = codewords.length * 8;
  let bitIdx = 0;
  let up = true;
  for (let col = size - 1; col >= 1; col -= 2) {
    if (col === 6) col--;
    for (let step = 0; step < size; step++) {
      const row = up ? size - 1 - step : step;
      for (let dx = 0; dx < 2; dx++) {
        const c = col - dx;
        if (fixed[row][c]) continue;
        const dark = bitIdx < totalBits && ((codewords[bitIdx >>> 3] >>> (7 - (bitIdx & 7))) & 1) === 1;
        grid[row][c] = dark;
        bitIdx++;
      }
    }
    up = !up;
  }
}

function linePenalty(line: readonly boolean[]): number {
  let pen = 0;
  let run = 1;
  for (let i = 1; i < line.length; i++) {
    if (line[i] === line[i - 1]) run++;
    else {
      if (run >= 5) pen += run - 2;
      run = 1;
    }
  }
  if (run >= 5) pen += run - 2;
  for (let i = 0; i <= line.length - 11; i++) {
    const a = line[i] && !line[i + 1] && line[i + 2] && line[i + 3] && line[i + 4] && !line[i + 5] && line[i + 6]
      && !line[i + 7] && !line[i + 8] && !line[i + 9] && !line[i + 10];
    const b = !line[i] && !line[i + 1] && !line[i + 2] && !line[i + 3] && line[i + 4] && !line[i + 5] && line[i + 6]
      && line[i + 7] && line[i + 8] && !line[i + 9] && line[i + 10];
    if (a || b) pen += 40;
  }
  return pen;
}

function scoreMatrix(grid: boolean[][]): number {
  const size = grid.length;
  let pen = 0;
  let darkCount = 0;
  for (let r = 0; r < size; r++) {
    pen += linePenalty(grid[r]);
    for (let c = 0; c < size; c++) {
      if (grid[r][c]) darkCount++;
      if (r < size - 1 && c < size - 1) {
        const v = grid[r][c];
        if (grid[r][c + 1] === v && grid[r + 1][c] === v && grid[r + 1][c + 1] === v) pen += 3;
      }
    }
  }
  const colBuf = Array<boolean>(size);
  for (let c = 0; c < size; c++) {
    for (let r = 0; r < size; r++) colBuf[r] = grid[r][c];
    pen += linePenalty(colBuf);
  }
  const pct = (darkCount * 100) / (size * size);
  const k = Math.floor(Math.abs(pct - 50) / 5);
  return pen + k * 10;
}

export function encodeQrMatrix(text: string): boolean[][] {
  const bytes = new TextEncoder().encode(text);
  const { spec, level } = selectSpec(bytes.length);
  const codewords = buildCodewords(bytes, spec);
  const { grid: base, fixed } = initMatrix(spec.version);
  placeData(base, fixed, codewords);

  let bestGrid: boolean[][] | null = null;
  let bestScore = Infinity;
  for (let mask = 0; mask < 8; mask++) {
    const candidate = base.map((row, r) => row.map((v, c) => (!fixed[r][c] && maskHit(mask, r, c) ? !v : v)));
    writeFormat(candidate, level, mask);
    const sc = scoreMatrix(candidate);
    if (sc < bestScore) {
      bestScore = sc;
      bestGrid = candidate;
    }
  }
  return bestGrid ?? base;
}
