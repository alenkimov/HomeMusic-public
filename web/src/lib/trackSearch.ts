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

/** Optimal String Alignment (Damerau-Levenshtein) distance with early cutoff at `maxDist` and optional prefix length `lenB`. */
export function damerauDistance(a: string, b: string, maxDist: number, lenB = b.length): number {
  const la = a.length;
  const lb = lenB;
  if (Math.abs(la - lb) > maxDist) return maxDist + 1;
  if (la === lb && lb === b.length && a === b) return 0;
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

// Packed token match: (kind << 4) | edits, or -1 for no match.
// kind: 0=exact, 1=prefix, 2=substring, 3=fuzzy.
const NO_MATCH = -1;
const KIND_EXACT = 0;
const KIND_PREFIX = 1;
const KIND_SUBSTRING = 2;
const KIND_FUZZY = 3;

function matchTokenPacked(query: string, target: string, allowFuzzy: boolean): number {
  if (target === query) return KIND_EXACT << 4;
  if (target.startsWith(query)) return KIND_PREFIX << 4;
  if (query.length >= 2 && target.includes(query)) return KIND_SUBSTRING << 4;
  if (!allowFuzzy) return NO_MATCH;

  const limit = maxTyposFor(query);
  if (limit === 0) return NO_MATCH;

  // Check full word first.
  let best = damerauDistance(query, target, limit);
  // Also allow matching an unfinished typed prefix of a longer target word (e.g. "манеточ" → "монеточка").
  if (best > 0 && target.length > query.length) {
    const p0 = damerauDistance(query, target, Math.min(limit, best - 1), query.length);
    if (p0 < best) best = p0;
    if (best > 1 && target.length >= query.length + 1) {
      const p1 = damerauDistance(query, target, Math.min(limit, best - 1), query.length + 1);
      if (p1 < best) best = p1;
    }
  }
  return best <= limit ? (KIND_FUZZY << 4) | best : NO_MATCH;
}

export interface IndexedTrack {
  index: number;
  titleNorm: string;
  artistNorm: string;
  albumNorm: string;
  titleTokens: string[];
  artistTokens: string[];
  primaryTokens: string[];
  albumTokens: string[];
  titleLatin: string;
  artistLatin: string;
  albumLatin: string;
  titleLatinTokens: string[];
  artistLatinTokens: string[];
  primaryLatinTokens: string[];
  albumLatinTokens: string[];
  hasLatinDiff: boolean;
}

function splitTokens(norm: string): string[] {
  return norm ? norm.split(' ') : [];
}

function combineTokens(a: string[], b: string[]): string[] {
  if (!a.length) return b;
  if (!b.length) return a;
  return [...a, ...b];
}

export type SearchableTrack = {
  ref: string;
  title: string;
  artist: string;
  artists?: readonly string[];
  album_title?: string | null;
  nd_song_id?: string | null;
};

/** Pre-normalizes all tracks once when the list changes so every keystroke searches in milliseconds. */
export function buildTrackIndex(tracks: readonly SearchableTrack[]): IndexedTrack[] {
  return tracks.map((t, index) => {
    const titleNorm = normalizeSearchText(t.title);
    const artistRaw = t.artists?.length ? `${t.artists.join(' ')} ${t.artist}` : t.artist;
    const artistNorm = normalizeSearchText(artistRaw);
    const albumNorm = normalizeSearchText(t.album_title ?? '');

    const titleTokens = splitTokens(titleNorm);
    const artistTokens = [...new Set(splitTokens(artistNorm))];
    const primaryTokens = combineTokens(titleTokens, artistTokens);
    const albumTokens = splitTokens(albumNorm);

    const titleLatin = toLatin(titleNorm);
    const artistLatin = toLatin(artistNorm);
    const albumLatin = toLatin(albumNorm);

    const titleLatinTokens = titleLatin === titleNorm ? titleTokens : splitTokens(titleLatin);
    const artistLatinTokens = artistLatin === artistNorm ? artistTokens : [...new Set(splitTokens(artistLatin))];
    const albumLatinTokens = albumLatin === albumNorm ? albumTokens : splitTokens(albumLatin);
    const hasLatinDiff = titleLatin !== titleNorm || artistLatin !== artistNorm || albumLatin !== albumNorm;
    const primaryLatinTokens = hasLatinDiff ? combineTokens(titleLatinTokens, artistLatinTokens) : primaryTokens;

    return {
      index,
      titleNorm,
      artistNorm,
      albumNorm,
      titleTokens,
      artistTokens,
      primaryTokens,
      albumTokens,
      titleLatin,
      artistLatin,
      albumLatin,
      titleLatinTokens,
      artistLatinTokens,
      primaryLatinTokens,
      albumLatinTokens,
      hasLatinDiff,
    };
  });
}

const indexCache = new WeakMap<readonly SearchableTrack[], IndexedTrack[]>();

/** Returns a cached index for `tracks`, building it on first access. */
export function getTrackIndex(tracks: readonly SearchableTrack[]): IndexedTrack[] {
  let cached = indexCache.get(tracks);
  if (!cached) {
    cached = buildTrackIndex(tracks);
    indexCache.set(tracks, cached);
  }
  return cached;
}

// Packed field match: (field << 8) | (kind << 4) | edits, or -1 for no match.
// field: 0=title/artist, 1=album.
function bestTokenAcrossFields(
  q: string,
  primaryTokens: readonly string[],
  albumTokens: readonly string[],
  allowFuzzy: boolean,
): number {
  let best = NO_MATCH;
  let bestKind = 4;
  let bestEdits = 99;

  for (let i = 0; i < primaryTokens.length; i++) {
    // Once we already have an exact/prefix/substring hit, fuzzy can never beat it.
    const hit = matchTokenPacked(q, primaryTokens[i], allowFuzzy && bestKind >= KIND_FUZZY);
    if (hit !== NO_MATCH) {
      const kind = hit >> 4;
      const edits = hit & 0xf;
      if (kind < bestKind || (kind === bestKind && edits < bestEdits)) {
        best = hit; // field 0
        bestKind = kind;
        bestEdits = edits;
        if (bestKind === KIND_EXACT) return best;
      }
    }
  }
  if (best !== NO_MATCH && bestKind <= KIND_SUBSTRING) return best;

  for (let i = 0; i < albumTokens.length; i++) {
    const hit = matchTokenPacked(q, albumTokens[i], allowFuzzy && bestKind >= KIND_FUZZY);
    if (hit !== NO_MATCH) {
      const kind = hit >> 4;
      const edits = hit & 0xf;
      if (
        best === NO_MATCH ||
        (bestKind === KIND_FUZZY && kind < KIND_FUZZY) ||
        (bestKind === KIND_FUZZY && kind === KIND_FUZZY && edits < bestEdits)
      ) {
        best = (1 << 8) | hit; // field 1
        bestKind = kind;
        bestEdits = edits;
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
  primaryTokens: readonly string[],
  albumTokens: readonly string[],
  allowFuzzy: boolean,
): number | null {
  if (!tokens.length) return null;

  // Fast Tier 0: whole normalized query matches title or artist directly.
  if (titleNorm === normQuery || artistNorm === normQuery) return 0;
  if (titleNorm.startsWith(normQuery) || artistNorm.startsWith(normQuery)) return 10;

  let usedAlbum = false;
  let maxKind = 0;
  let totalEdits = 0;
  let substringCount = 0;

  for (let i = 0; i < tokens.length; i++) {
    const hit = bestTokenAcrossFields(tokens[i], primaryTokens, albumTokens, allowFuzzy);
    if (hit === NO_MATCH) return null;
    const field = hit >> 8;
    const kind = (hit >> 4) & 0xf;
    const edits = hit & 0xf;
    if (field === 1) usedAlbum = true;
    if (kind > maxKind) maxKind = kind;
    if (kind === KIND_SUBSTRING) substringCount++;
    totalEdits += edits;
  }

  // Exact/prefix/substring phrase in title or artist gets a boost.
  const phraseInPrimary = titleNorm.includes(normQuery) || artistNorm.includes(normQuery);

  if (maxKind <= KIND_SUBSTRING && !usedAlbum) {
    if (phraseInPrimary && maxKind <= KIND_PREFIX) return 20;
    if (maxKind <= KIND_PREFIX) return 35;
    if (phraseInPrimary) return 100;
    return 120 + substringCount * 5;
  }

  if (maxKind <= KIND_SUBSTRING && usedAlbum) {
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
      item.primaryTokens,
      item.albumTokens,
      true,
    );

    // Transliterated matching (e.g. "монеточка" ↔ "Monetochka", "фараон" ↔ "Faraon")
    if (best === null || best >= 300) {
      const qLat = hasLatinVariant ? latin : norm;
      const tLat = hasLatinVariant ? latinTokens : tokens;
      if (qLat && (hasLatinVariant || item.hasLatinDiff)) {
        const latScore = scoreVariant(
          qLat,
          tLat,
          item.titleLatin,
          item.artistLatin,
          item.albumLatin,
          item.primaryLatinTokens,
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
        item.primaryTokens,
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
