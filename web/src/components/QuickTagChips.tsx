import { useMemo } from 'react';
import { tracksWord } from '../lib/format';
import {
  filterActive,
  tagLabel,
  UNTAGGED,
  useTags,
  type Tag,
  type TagFilter,
} from '../lib/tags';
import { normalizeSearchText, swapKeyboardLayout } from '../lib/trackSearch';
import { Icon } from './Icon';
import { cx } from './ui';

export interface QuickTagItem {
  key: string;
  label: string;
  count: number;
  group: string;
  mode?: 'yes' | 'no';
}

const QUICK_GROUPS = new Set(['mood', 'context', 'genre', 'own']);

/**
 * Rank immediate Spotify-style filter pills for a track list («Любимое» or a playlist)
 * from the mood, context, genre, and personal tags actually present on its tracks.
 */
export function rankQuickTags(
  songIds: readonly (string | null | undefined)[],
  tagMap: Readonly<Record<string, readonly number[]>>,
  byId: ReadonlyMap<number, Tag>,
  filter: TagFilter,
  limit = 14,
): QuickTagItem[] {
  const counts = new Map<number, number>();
  let totalWithKey = 0;
  for (const rawId of songIds) {
    if (!rawId) continue;
    totalWithKey++;
    const ids = tagMap[rawId];
    if (!ids) continue;
    for (const tid of ids) {
      counts.set(tid, (counts.get(tid) ?? 0) + 1);
    }
  }

  const activeKeys = Object.keys(filter);
  if (totalWithKey < 2 && activeKeys.length === 0) return [];

  const pinned: QuickTagItem[] = [];
  const seen = new Set<string>();
  for (const key of activeKeys) {
    seen.add(key);
    if (key === UNTAGGED) {
      pinned.push({ key, label: 'без своих тегов', count: 0, group: 'own', mode: filter[key] });
      continue;
    }
    const found = byId.get(Number(key));
    pinned.push({
      key,
      label: found ? tagLabel(found) : '?',
      count: found ? (counts.get(found.id) ?? 0) : 0,
      group: found?.group ?? 'own',
      mode: filter[key],
    });
  }
  pinned.sort((a, b) => Number(a.mode === 'no') - Number(b.mode === 'no') || b.count - a.count);

  const minCount = totalWithKey >= 6 ? 2 : 1;
  const moods: QuickTagItem[] = [];
  const own: QuickTagItem[] = [];
  const genres: QuickTagItem[] = [];

  for (const [tid, count] of counts) {
    const key = String(tid);
    if (seen.has(key) || count < minCount) continue;
    if (totalWithKey >= 4 && count >= totalWithKey) continue;
    const tag = byId.get(tid);
    if (!tag || !QUICK_GROUPS.has(tag.group)) continue;
    const item: QuickTagItem = { key, label: tagLabel(tag), count, group: tag.group };
    if (tag.group === 'mood' || tag.group === 'context') moods.push(item);
    else if (tag.group === 'own') own.push(item);
    else if (tag.group === 'genre') genres.push(item);
  }

  const byFreq = (a: QuickTagItem, b: QuickTagItem) =>
    b.count - a.count || a.label.localeCompare(b.label, 'ru');
  moods.sort(byFreq);
  own.sort(byFreq);
  genres.sort(byFreq);

  const candidates: QuickTagItem[] = [
    ...own.slice(0, 3),
    ...moods.slice(0, 6),
    ...genres.slice(0, 7),
  ];

  return [...pinned, ...candidates].slice(0, Math.max(pinned.length, limit));
}

function countTagOccurrences(
  songIds: readonly (string | null | undefined)[],
  tagMap: Readonly<Record<string, readonly number[]>>,
): Map<number, number> {
  const counts = new Map<number, number>();
  for (const rawId of songIds) {
    if (!rawId) continue;
    const ids = tagMap[rawId];
    if (!ids) continue;
    for (const tid of ids) counts.set(tid, (counts.get(tid) ?? 0) + 1);
  }
  return counts;
}

const RAW_TAG_SEARCH_ALIASES: Readonly<Record<string, readonly string[]>> = {
  'мейдкор': ['maidcore', 'мэйдкор'],
  'пост-рок': ['post-rock', 'post rock', 'postrock', 'post-metal', 'пост-метал'],
  'брейккор': ['breakcore', 'mashcore', 'мэшкор'],
  'витч-хаус': ['witch house', 'witchhouse', 'вич-хаус'],
  'евробит': ['eurobeat'],
  'дрим-поп': ['dream pop', 'dreampop'],
  'дарксинт': ['darksynth', 'cyberpunk'],
  'вейпорвейв': ['vaporwave', 'future funk'],
  'совьетвейв': ['sovietwave', 'советвейв'],
  'дарквейв': ['darkwave', 'coldwave', 'колдвейв'],
  'металкор': ['metalcore', 'deathcore', 'дэткор'],
  'idm': ['айдиэм', 'glitch', 'глитч', 'wonky'],
  'нейрофанк': ['neurofunk'],
  'джангл': ['jungle', 'footwork', 'футворк'],
  'ликвид-фанк': ['liquid funk', 'liquid dnb'],
  'гэридж': ['uk garage', 'future garage', 'garage', '2-step'],
  'хэппи-хардкор': ['happy hardcore', 'gabber', 'speedcore', 'габбер', 'спидкор'],
  'j-core': ['jcore', 'джей-кор', 'touhou', 'doujin', 'denpa'],
  'диджикор': ['digicore', 'glitchcore', 'dariacore', 'глитчкор'],
  'сигилкор': ['sigilkore', 'sigilcore', 'krushclub', 'hexd'],
  'архивкор': ['archivecore', 'angelcore', 'ангелкор'],
  'хардвейв': ['hardwave', 'wave'],
  'дрифт-фонк': ['drift phonk'],
  'фонк': ['phonk'],
  'мемфис-рэп': ['memphis rap', 'horrorcore', 'хорроркор'],
  'рейдж-рэп': ['rage rap', 'rage', 'plugg', 'pluggnb', 'jerk'],
  'мат-рок': ['math rock'],
  'мидвест-эмо': ['midwest emo'],
  'блэкгейз': ['blackgaze'],
  'кьют-рок': ['cute rock'],
  'ebm': ['ибиэм', 'aggrotech', 'аггротек', 'digital hardcore'],
  'нью-рейв': ['new rave', 'french touch', 'electroclash', 'электроклэш'],
  'шугейз': ['shoegaze'],
  'гиперпоп': ['hyperpop'],
  'синтвейв': ['synthwave', 'retrowave'],
  'синтпоп': ['synthpop', 'new wave'],
  'клауд-рэп': ['cloud rap'],
  'пост-панк': ['post-punk', 'postpunk'],
  'драм-н-бэйс': ['drum and bass', 'dnb'],
  'дабстеп': ['dubstep'],
  'хардстайл': ['hardstyle'],
  'чиптюн': ['chiptune', '8-bit'],
  'вокалоид': ['vocaloid', 'utaite'],
  'сити-поп': ['city pop', 'shibuya-kei'],
  'lo-fi': ['лоу-фай', 'лоуфай', 'lofi'],
};

/** Keyed by `normalizeSearchText(tag.name)` (hyphens folded to spaces) with normalized aliases. */
export const TAG_SEARCH_ALIASES: Readonly<Record<string, readonly string[]>> = Object.fromEntries(
  Object.entries(RAW_TAG_SEARCH_ALIASES).map(([key, aliases]) => [
    normalizeSearchText(key),
    aliases.map(normalizeSearchText).filter(Boolean),
  ]),
);

function tagMatchPriority(tag: Tag, needle: string, swapped: string): number | null {
  const normName = normalizeSearchText(tag.name);
  const aliases = normName ? (TAG_SEARCH_ALIASES[normName] ?? []) : [];
  const candidates = [normalizeSearchText(tagLabel(tag)), normName, ...aliases];
  let best: number | null = null;
  for (const norm of candidates) {
    if (!norm) continue;
    const words = norm.split(' ');
    let p: number | null = null;
    if (norm.startsWith(needle) || words.some((w) => w.startsWith(needle))) p = 0;
    else if (norm.includes(needle)) p = 1;
    else if (swapped && (norm.startsWith(swapped) || words.some((w) => w.startsWith(swapped)) || norm.includes(swapped))) p = 2;
    if (p !== null && (best === null || p < best)) best = p;
  }
  return best;
}

/** Match all tags present in a list against a live search query (prefix -> substring -> keyboard layout),
 * or return faceted quick tags when `query` is empty. */
export function matchPlaylistTags(
  query: string,
  allSongIds: readonly (string | null | undefined)[],
  shownSongIds: readonly (string | null | undefined)[] | null | undefined,
  tagMap: Readonly<Record<string, readonly number[]>>,
  byId: ReadonlyMap<number, Tag>,
  filter: TagFilter,
  limit = 20,
): QuickTagItem[] {
  const trimmed = query.trim();
  const sliceIds = shownSongIds ?? allSongIds;
  if (!trimmed) return rankQuickTags(sliceIds, tagMap, byId, filter);

  const needle = normalizeSearchText(trimmed);
  if (!needle) return rankQuickTags(sliceIds, tagMap, byId, filter);

  const swappedRaw = swapKeyboardLayout(trimmed);
  const swapped = swappedRaw ? normalizeSearchText(swappedRaw) : '';

  const allCounts = countTagOccurrences(allSongIds, tagMap);
  const sliceCounts = shownSongIds ? countTagOccurrences(shownSongIds, tagMap) : allCounts;

  const matched: Array<{ item: QuickTagItem; priority: number }> = [];
  for (const tid of allCounts.keys()) {
    const tag = byId.get(tid);
    if (!tag) continue;
    const priority = tagMatchPriority(tag, needle, swapped);
    if (priority === null) continue;
    const key = String(tid);
    matched.push({
      priority,
      item: {
        key,
        label: tagLabel(tag),
        count: sliceCounts.get(tid) ?? 0,
        group: tag.group,
        mode: filter[key],
      },
    });
  }

  matched.sort(
    (a, b) =>
      a.priority - b.priority ||
      b.item.count - a.item.count ||
      a.item.label.localeCompare(b.item.label, 'ru'),
  );
  return matched.slice(0, limit).map((x) => x.item);
}

export function QuickTagChips({
  songIds,
  filter,
  onChange,
  onSave,
  count,
}: {
  songIds: readonly (string | null | undefined)[];
  filter: TagFilter;
  onChange: (next: TagFilter) => void;
  onSave?: () => void;
  count: number;
}) {
  const tags = useTags();
  const active = filterActive(filter);
  const items = useMemo(
    () => (tags.loaded ? rankQuickTags(songIds, tags.map, tags.byId, filter) : []),
    [songIds, tags.loaded, tags.map, tags.byId, filter],
  );

  if (!items.length) return null;

  const toggle = (key: string) => {
    const next = { ...filter };
    if (next[key]) delete next[key];
    else next[key] = 'yes';
    onChange(next);
  };

  return (
    <div
      role="region"
      aria-label="Быстрый фильтр по настроению и жанру"
      className="sticky top-[calc(var(--hm-page-bar-height)+var(--page-top))] z-10 flex items-center gap-1.5 bg-bg/95 px-4 py-1.5 backdrop-blur-md lg:px-6"
    >
      <div className="no-scrollbar flex min-w-0 flex-1 snap-x snap-proximity items-center gap-1.5 overflow-x-auto">
        {active && (
          <button
            type="button"
            onClick={() => onChange({})}
            aria-label="Сбросить фильтр по тегам"
            title="Сбросить фильтр"
            className="relative flex h-[30px] w-[30px] shrink-0 snap-start items-center justify-center rounded-full bg-white/[0.10] text-fg transition-[background-color,transform] duration-150 after:content-[''] after:absolute after:-inset-y-1.5 after:inset-x-0 pointer-fine:after:hidden hover:bg-white/[0.16] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent active:scale-[0.96]"
          >
            <Icon name="x" size={13} />
          </button>
        )}
        {items.map((item) => {
          const isYes = item.mode === 'yes';
          const isNo = item.mode === 'no';
          return (
            <button
              key={item.key}
              type="button"
              aria-pressed={Boolean(item.mode)}
              onClick={() => toggle(item.key)}
              title={
                isYes
                  ? `Убрать фильтр «${item.label}»`
                  : isNo
                    ? `Снять исключение «${item.label}»`
                    : `${item.label} (${tracksWord(item.count)})`
              }
              className={cx(
                "relative flex h-[30px] shrink-0 snap-start items-center gap-1.5 whitespace-nowrap rounded-full px-3 text-xs font-semibold leading-none transition-[background-color,color,transform] duration-150 after:content-[''] after:absolute after:-inset-y-1.5 after:inset-x-0 pointer-fine:after:hidden focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent active:scale-[0.97]",
                isYes
                  ? 'bg-accent text-on-accent hover:brightness-105'
                  : isNo
                    ? 'bg-danger/20 text-danger line-through hover:bg-danger/28'
                    : 'bg-white/[0.10] text-fg hover:bg-white/[0.16]',
              )}
            >
              <span>{item.label}</span>
              {isYes && <Icon name="x" size={11} className="opacity-75" />}
            </button>
          );
        })}
        {active && onSave && (
          <button
            type="button"
            onClick={onSave}
            className="relative flex h-[30px] shrink-0 snap-start items-center gap-1.5 whitespace-nowrap rounded-full bg-accent/16 px-3 text-xs font-semibold leading-none text-accent transition after:content-[''] after:absolute after:-inset-y-1.5 after:inset-x-0 pointer-fine:after:hidden hover:bg-accent/24 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent active:scale-[0.97]"
          >
            <Icon name="filter" size={13} />
            В подборку
          </button>
        )}
      </div>
      {active && (
        <span className="shrink-0 text-xs tabular-nums text-muted">{tracksWord(count)}</span>
      )}
    </div>
  );
}
