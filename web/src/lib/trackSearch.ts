import type { TrackOut } from '../api/types';

/** Client-side search engine for track lists (playlists, Liked, For You, Files).
 *
 * Features:
 * - Russian `ё → е`, Latin diacritic stripping (preserving `й`), punctuation folding
 * - Multi-word matching in any word order
 * - Cyrillic ↔ Latin transliteration (`Монеточка` ↔ `Monetochka`)
 * - Keyboard layout conversion (QWERTY ↔ ЙЦУКЕН: `fktyf` → `алена`)
 * - Bounded prefix-aware Damerau-Levenshtein typo tolerance (1 edit for 4–6 chars, 2 for 7+)
 * - Strict tiered relevance ranking (title/artist exact/prefix → multi-word → album → translit → fuzzy → layout)
 */

const TRANSLIT: Record<string, string> = {
  а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ж: 'zh', з: 'z',
  и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p',
  р: 'r', с: 's', т: 't', у: 'u', ф: 'f', х: 'h', ц: 'ts', ч: 'ch',
  ш: 'sh', щ: 'shch', ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya',
};

const EN_LAYOUT = "qwertyuiop[]asdfghjkl;'zxcvbnm,./`";
const RU_LAYOUT = 'йцукенгшщзхъфывапролджэячсмитьбю.ё';
const EN_TO_RU = new Map<string, string>();
const RU_TO_EN = new Map<string, string>();
for (let i = 0; i < EN_LAYOUT.length; i++) {
  EN_TO_RU.set(EN_LAYOUT[i], RU_LAYOUT[i]);
  RU_TO_EN.set(RU_LAYOUT[i], EN_LAYOUT[i]);
}

const LATIN_DIACRITICS = /[\u00C0-\u024F\u1E00-\u1EFF]/g;
const COMBINING_MARKS = /[\u0300-\u036f]/g;
const NON_WORD = /[^\p{L}\p{N}]+/gu;
const HAS_CYRILLIC = /[а-яё]/;
const HAS_LATIN = /[a-z]/;

/** Normalizes text for search: lowercase, `ё → е`, Latin diacritics stripped (keeps `й`), punctuation collapsed. */
export function normalizeSearchText(raw: string): string {
  if (!raw) return '';
  return raw
    .toLowerCase()
    .replace(/ё/g, 'е')
    .replace(LATIN_DIACRITICS, (ch) => ch.normalize('NFD').replace(COMBINING_MARKS, ''))
    .replace(NON_WORD, ' ')
    .trim();
}

/** Transliterates Cyrillic letters into Latin (after normalization). */
export function toLatin(norm: string): string {
  if (!HAS_CYRILLIC.test(norm)) return norm;
  let out = '';
  for (let i = 0; i < norm.length; i++) {
    const ch = norm[i];
    out += TRANSLIT[ch] ?? ch;
  }
  return out;
}

/** Swaps characters between QWERTY and ЙЦУКЕН layouts. */
export function swapKeyboardLayout(raw: string): string | null {
  const lower = raw.toLowerCase();
  const hasLat = HAS_LATIN.test(lower);
  const hasCyr = HAS_CYRILLIC.test(lower);
  if (hasLat === hasCyr) return null; // empty, digits-only, or mixed scripts
  const map = hasLat ? EN_TO_RU : RU_TO_EN;
  let out = '';
  for (let i = 0; i < lower.length; i++) {
    out += map.get(lower[i]) ?? lower[i];
  }
  return out;
}

// Reusable DP rows for zero-allocation bounded Damerau-Levenshtein distance.
let dpPrev2 = new Int32Array(64);
let dpPrev1 = new Int32Array(64);
let dpCurr = new Int32Array(64);

function ensureDp(size: number) {
  if (dpCurr.length < size) {
    const next = Math.max(size, dpCurr.length * 2);
    dpPrev2 = new Int32Array(next);
    dpPrev1 = new Int32Array(next);
    dpCurr = new Int32Array(next);
  }
}

/** Optimal String Alignment (Damerau-Levenshtein) distance with early cutoff at `maxDist`. */
export function damerauDistance(a: string, b: string, maxDist: number): number {
  const la = a.length;
  const lb = b.length;
  if (Math.abs(la - lb) > maxDist) return maxDist + 1;
  if (a === b) return 0;
  if (la === 0) return lb;
  if (lb === 0) return la;

  ensureDp(lb + 1);
  let prev2 = dpPrev2;
  let prev1 = dpPrev1;
  let curr = dpCurr;

  for (let j = 0; j <= lb; j++) prev1[j] = j;

  for (let i = 1; i <= la; i++) {
    curr[0] = i;
    const ca = a.charCodeAt(i - 1);
    const from = Math.max(1, i - maxDist);
    const to = Math.min(lb, i + maxDist);
    if (from > 1) curr[from - 1] = maxDist + 1;
    let rowMin = maxDist + 1;

    for (let j = from; j <= to; j++) {
      const cb = b.charCodeAt(j - 1);
      const cost = ca === cb ? 0 : 1;
      let val = prev1[j - 1] + cost;
      const del = prev1[j] + 1;
      if (del < val) val = del;
      const ins = curr[j - 1] + 1;
      if (ins < val) val = ins;
      if (i > 1 && j > 1 && ca === b.charCodeAt(j - 2) && a.charCodeAt(i - 2) === cb) {
        const trans = prev2[j - 2] + 1;
        if (trans < val) val = trans;
      }
      curr[j] = val;
      if (val < rowMin) rowMin = val;
    }
    if (to < lb) curr[to + 1] = maxDist + 1;
    if (rowMin > maxDist) return maxDist + 1;

    const tmp = prev2;
    prev2 = prev1;
    prev1 = curr;
    curr = tmp;
  }

  return prev1[lb];
}

function maxTyposFor(token: string): number {
  if (token.length <= 3) return 0;
  if (token.length <= 6) return 1;
  return 2;
}

/** Matches a query token against a target word, supporting exact, prefix, substring, and prefix-aware typos.
 * Returns `{ kind, edits }` where `kind`: 0=exact, 1=prefix, 2=substring, 3=fuzzy; or null if no match. */
function matchToken(query: string, target: string, allowFuzzy: boolean): { kind: number; edits: number } | null {
  if (target === query) return { kind: 0, edits: 0 };
  if (target.startsWith(query)) return { kind: 1, edits: 0 };
  if (query.length >= 2 && target.includes(query)) return { kind: 2, edits: 0 };
  if (!allowFuzzy) return null;

  const limit = maxTyposFor(query);
  if (limit === 0) return null;

  // Check full word first.
  let best = damerauDistance(query, target, limit);
  // Also allow matching an unfinished typed prefix of a longer target word (e.g. "манеточ" → "монеточка").
  if (best > 0 && target.length > query.length) {
    const p0 = damerauDistance(query, target.slice(0, query.length), Math.min(limit, best - 1));
    if (p0 < best) best = p0;
    if (best > 1 && target.length >= query.length + 1) {
      const p1 = damerauDistance(query, target.slice(0, query.length + 1), Math.min(limit, best - 1));
      if (p1 < best) best = p1;
    }
  }
  return best <= limit ? { kind: 3, edits: best } : null;
}

export interface IndexedTrack {
  index: number;
  titleNorm: string;
  artistNorm: string;
  albumNorm: string;
  titleTokens: string[];
  artistTokens: string[];
  albumTokens: string[];
  titleLatin: string;
  artistLatin: string;
  albumLatin: string;
  titleLatinTokens: string[];
  artistLatinTokens: string[];
  albumLatinTokens: string[];
}

function splitTokens(norm: string): string[] {
  return norm ? norm.split(' ') : [];
}

/** Pre-normalizes all tracks once when the list changes so every keystroke searches in milliseconds. */
export function buildTrackIndex(tracks: readonly TrackOut[]): IndexedTrack[] {
  return tracks.map((t, index) => {
    const titleNorm = normalizeSearchText(t.title);
    const artistRaw = t.artists?.length ? `${t.artists.join(' ')} ${t.artist}` : t.artist;
    const artistNorm = normalizeSearchText(artistRaw);
    const albumNorm = normalizeSearchText(t.album_title ?? '');

    const titleTokens = splitTokens(titleNorm);
    const artistTokens = [...new Set(splitTokens(artistNorm))];
    const albumTokens = splitTokens(albumNorm);

    const titleLatin = toLatin(titleNorm);
    const artistLatin = toLatin(artistNorm);
    const albumLatin = toLatin(albumNorm);

    return {
      index,
      titleNorm,
      artistNorm,
      albumNorm,
      titleTokens,
      artistTokens,
      albumTokens,
      titleLatin,
      artistLatin,
      albumLatin,
      titleLatinTokens: titleLatin === titleNorm ? titleTokens : splitTokens(titleLatin),
      artistLatinTokens: artistLatin === artistNorm ? artistTokens : [...new Set(splitTokens(artistLatin))],
      albumLatinTokens: albumLatin === albumNorm ? albumTokens : splitTokens(albumLatin),
    };
  });
}

interface FieldMatch {
  /** 0=title/artist, 1=album */
  field: number;
  /** 0=exact, 1=prefix, 2=substring, 3=fuzzy */
  kind: number;
  edits: number;
}

function bestTokenAcrossFields(
  q: string,
  primaryTokens: readonly string[],
  albumTokens: readonly string[],
  allowFuzzy: boolean,
): FieldMatch | null {
  let best: FieldMatch | null = null;
  for (let i = 0; i < primaryTokens.length; i++) {
    const hit = matchToken(q, primaryTokens[i], allowFuzzy);
    if (hit) {
      if (!best || hit.kind < best.kind || (hit.kind === best.kind && hit.edits < best.edits)) {
        best = { field: 0, kind: hit.kind, edits: hit.edits };
        if (best.kind === 0) return best;
      }
    }
  }
  if (best && best.kind <= 2) return best;
  for (let i = 0; i < albumTokens.length; i++) {
    const hit = matchToken(q, albumTokens[i], allowFuzzy);
    if (hit) {
      const candidate: FieldMatch = { field: 1, kind: hit.kind, edits: hit.edits };
      if (
        !best ||
        (best.kind === 3 && candidate.kind < 3) ||
        (best.kind === 3 && candidate.kind === 3 && candidate.edits < best.edits)
      ) {
        best = candidate;
      }
    }
  }
  return best;
}

function scoreVariant(
  normQuery: string,
  tokens: readonly string[],
  titleNorm: string,
  artistNorm: string,
  albumNorm: string,
  titleTokens: readonly string[],
  artistTokens: readonly string[],
  albumTokens: readonly string[],
  allowFuzzy: boolean,
): number | null {
  if (!tokens.length) return null;

  // Fast Tier 0: whole normalized query matches title or artist directly.
  if (titleNorm === normQuery || artistNorm === normQuery) return 0;
  if (titleNorm.startsWith(normQuery) || artistNorm.startsWith(normQuery)) return 10;

  // Token-by-token matching across title+artist (primary) and album (secondary).
  const primary = titleTokens.length && artistTokens.length ? [...titleTokens, ...artistTokens] : titleTokens.length ? titleTokens : artistTokens;

  let usedAlbum = false;
  let maxKind = 0;
  let totalEdits = 0;
  let substringCount = 0;

  for (let i = 0; i < tokens.length; i++) {
    const hit = bestTokenAcrossFields(tokens[i], primary, albumTokens, allowFuzzy);
    if (!hit) return null;
    if (hit.field === 1) usedAlbum = true;
    if (hit.kind > maxKind) maxKind = hit.kind;
    if (hit.kind === 2) substringCount++;
    totalEdits += hit.edits;
  }

  // Exact/prefix/substring phrase in title or artist gets a boost.
  const phraseInPrimary = titleNorm.includes(normQuery) || artistNorm.includes(normQuery);

  if (maxKind <= 2 && !usedAlbum) {
    if (phraseInPrimary && maxKind <= 1) return 20;
    if (maxKind <= 1) return 35;
    if (phraseInPrimary) return 100;
    return 120 + substringCount * 5;
  }

  if (maxKind <= 2 && usedAlbum) {
    if (albumNorm === normQuery || albumNorm.startsWith(normQuery)) return 200;
    return 220 + substringCount * 5;
  }

  // Fuzzy match (typos)
  return 400 + totalEdits * 25 + (usedAlbum ? 40 : 0);
}

export interface ScoredTrack {
  index: number;
  score: number;
}

/** Searches an indexed track list and returns indices ordered by relevance (stable by original index). */
export function searchTrackIndex(indexed: readonly IndexedTrack[], rawQuery: string): ScoredTrack[] {
  const norm = normalizeSearchText(rawQuery);
  if (!norm) return [];
  const tokens = splitTokens(norm);

  const latin = toLatin(norm);
  const hasLatinVariant = latin !== norm && latin.length > 0;
  const latinTokens = hasLatinVariant ? splitTokens(latin) : [];

  const swappedRaw = swapKeyboardLayout(rawQuery.trim());
  const swapped = swappedRaw ? normalizeSearchText(swappedRaw) : '';
  const hasSwapped = swapped.length >= 2 && swapped !== norm;
  const swappedTokens = hasSwapped ? splitTokens(swapped) : [];

  const results: ScoredTrack[] = [];

  for (let i = 0; i < indexed.length; i++) {
    const item = indexed[i];
    let best = scoreVariant(
      norm,
      tokens,
      item.titleNorm,
      item.artistNorm,
      item.albumNorm,
      item.titleTokens,
      item.artistTokens,
      item.albumTokens,
      true,
    );

    // Transliterated matching (e.g. "монеточка" ↔ "Monetochka", "фараон" ↔ "Faraon")
    if (best === null || best >= 300) {
      const qLat = hasLatinVariant ? latin : norm;
      const tLat = hasLatinVariant ? latinTokens : tokens;
      if (qLat && (hasLatinVariant || item.titleLatin !== item.titleNorm || item.artistLatin !== item.artistNorm || item.albumLatin !== item.albumNorm)) {
        const latScore = scoreVariant(
          qLat,
          tLat,
          item.titleLatin,
          item.artistLatin,
          item.albumLatin,
          item.titleLatinTokens,
          item.artistLatinTokens,
          item.albumLatinTokens,
          true,
        );
        if (latScore !== null) {
          // Tier 3 (300+) for clean translit, Tier 4 (450+) for fuzzy translit
          const adjusted = latScore < 400 ? 300 + Math.floor(latScore / 4) : latScore + 50;
          if (best === null || adjusted < best) best = adjusted;
        }
      }
    }

    // Keyboard layout conversion fallback (e.g. "fktyf" → "алена")
    if (best === null && hasSwapped) {
      const swapScore = scoreVariant(
        swapped,
        swappedTokens,
        item.titleNorm,
        item.artistNorm,
        item.albumNorm,
        item.titleTokens,
        item.artistTokens,
        item.albumTokens,
        false,
      );
      if (swapScore !== null) {
        best = 600 + swapScore;
      }
    }

    if (best !== null) {
      results.push({ index: item.index, score: best });
    }
  }

  results.sort((a, b) => a.score - b.score || a.index - b.index);
  return results;
}
