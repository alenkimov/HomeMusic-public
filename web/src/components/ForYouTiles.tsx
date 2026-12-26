import { mediaMenuProps } from '../lib/mediaMenu';
import { useState, useSyncExternalStore } from 'react';
import { api } from '../api/client';
import type { TrackOut } from '../api/types';
import { useForYouSummary } from '../lib/forYou';
import { tracksWord } from '../lib/format';
import { Link } from '../lib/router';
import { tastePath, useNewcomer } from '../lib/taste';
import { AUTO_PLAYLISTS } from '../lib/stats';
import { forYouListId } from '../lib/playbackModes';
import { readLast } from '../lib/lastStore';
import { hubReachable } from '../lib/reach';
import { attempt, toast } from '../lib/ui';
import { playAll } from './catalog';
import { Icon, type IconName } from './Icon';
import { Badge, cx, playButtonClass } from './ui';

export type ForYouStyle = 'cards' | 'sleeves';

const FOR_YOU_STYLE_KEY = 'hm-for-you-style';
const styleEvents = new EventTarget();

function readForYouStyle(): ForYouStyle {
  try {
    return localStorage.getItem(FOR_YOU_STYLE_KEY) === 'sleeves' ? 'sleeves' : 'cards';
  } catch {
    return 'cards';
  }
}

export function setForYouStyle(style: ForYouStyle) {
  try {
    localStorage.setItem(FOR_YOU_STYLE_KEY, style);
  } catch {
    /* Storage is optional. */
  }
  styleEvents.dispatchEvent(new Event('change'));
}

export function useForYouStyle(): ForYouStyle {
  return useSyncExternalStore(
    (cb) => {
      styleEvents.addEventListener('change', cb);
      return () => styleEvents.removeEventListener('change', cb);
    },
    readForYouStyle,
    () => 'cards',
  );
}

const TINTS = [
  'bg-accent/15 text-accent',
  'bg-[#2ba6bc]/15 text-[#5fcfe2]',
  'bg-[#f2b705]/15 text-[#f5cd4d]',
  'bg-[#fb923c]/15 text-[#fda766]',
];

interface Entry {
  key: string;
  kind?: string;
  to: string;
  icon: IconName;
  tint: string;
  design: number;
  title: string;
  sub: string;
  fresh?: boolean;
}

/** «Для вас»: the lists that make themselves — «Микс дня», «Открытия недели», the tops, «Давно не слушал» — on the
 * home page. Default: dark rounded cards with tinted icon badges; alternative («Обложки»): graphic record sleeves. */
export function ForYouTiles({ className }: { className?: string }) {
  const { counts, fresh } = useForYouSummary();
  const newcomer = useNewcomer();
  const style = useForYouStyle();
  const count = (n: number | undefined) => (n ? tracksWord(n) : newcomer ? 'появится позже' : n === undefined ? ' ' : tracksWord(n));

  const entries: Entry[] = [
    {
      key: 'mix',
      kind: !newcomer && (counts.mix ?? 0) > 0 ? 'mix' : undefined,
      to: newcomer ? tastePath('mix') : '/mix',
      icon: 'sparkle',
      tint: 'bg-[#a78bfa]/15 text-[#b9a3fb]',
      design: 0,
      title: 'Микс дня',
      sub: newcomer ? 'после выбора исполнителей' : count(counts.mix),
      fresh: fresh.has('mix'),
    },
    {
      key: 'weekly',
      kind: (counts.weekly ?? 0) > 0 ? 'weekly' : undefined,
      to: '/discoveries',
      icon: 'wave',
      tint: 'bg-[#4da3ff]/15 text-[#7dbbff]',
      design: 1,
      title: 'Открытия недели',
      sub: count(counts.weekly),
      fresh: fresh.has('weekly'),
    },
    ...AUTO_PLAYLISTS.map((a, i) => ({
      key: a.kind,
      kind: (counts[a.kind] ?? 0) > 0 ? a.kind : undefined,
      to: `/auto/${a.kind}`,
      icon: a.icon,
      tint: TINTS[i % TINTS.length],
      design: i + 2,
      title: a.title,
      sub: count(counts[a.kind]),
    })),
  ];

  if (style === 'sleeves') {
    return (
      <div className={cx('no-scrollbar grid grid-flow-col auto-cols-[42%] gap-3 overflow-x-auto snap-x [@media(hover:hover)_and_(pointer:fine)]:snap-none @[27rem]:auto-cols-[30%] @[44rem]:auto-cols-[22%] @[52rem]:grid-cols-6 @[52rem]:gap-4', className)}>
        {entries.map((entry) => <SleeveTile key={entry.key} entry={entry} />)}
      </div>
    );
  }

  return (
    <div className={cx('grid grid-cols-2 gap-2.5 @[38rem]:grid-cols-3 @[68rem]:grid-cols-6', className)}>
      {entries.map((entry) => <CardTile key={entry.key} entry={entry} />)}
    </div>
  );
}

function usePlayForYou(kind: string | undefined, to: string) {
  const [busy, setBusy] = useState(false);
  const play = async () => {
    if (!kind || busy) return;
    if (!hubReachable()) {
      const snap = (await readLast(`for-you:${kind}`)) as { tracks?: TrackOut[]; context?: string } | undefined;
      if (snap?.tracks?.length) {
        playAll(snap.tracks, { context: snap.context, listId: forYouListId(kind), page: to });
      } else {
        toast('Для запуска этой подборки нужна сеть', 'info');
      }
      return;
    }
    setBusy(true);
    const res = await attempt(() => api.forYouList(kind, {}));
    setBusy(false);
    if (res?.tracks.length) playAll(res.tracks, { context: res.context, listId: forYouListId(kind), page: to });
  };
  return { busy, play };
}

function CardTile({ entry }: { entry: Entry }) {
  const { busy, play } = usePlayForYou(entry.kind, entry.to);
  return (
    <div className="group relative min-w-0">
      <Link
        {...mediaMenuProps({ path: entry.to, title: entry.title })}
        to={entry.to}
        className="flex h-full flex-col gap-2.5 rounded-2xl bg-surface px-3.5 py-3 transition-[background-color,transform] duration-150 hover:bg-raised active:scale-[0.985]"
      >
        <span className="flex items-center justify-between gap-2">
          <span className={cx('flex h-8 w-8 shrink-0 items-center justify-center rounded-full', entry.tint)}>
            <Icon name={entry.icon} size={18} />
          </span>
          {entry.fresh && <Badge solid>новый</Badge>}
        </span>
        <span className="min-w-0">
          <span className="block truncate text-[15px] font-semibold">{entry.title}</span>
          <span className="mt-0.5 block min-h-4 truncate text-[13px] text-muted">{entry.sub}</span>
        </span>
      </Link>
      {entry.kind && (
        <button
          type="button"
          disabled={busy}
          onClick={() => void play()}
          aria-label={`Слушать: ${entry.title}`}
          title={`Слушать: ${entry.title}`}
          className={cx(
            'absolute left-3.5 top-3 hidden h-8 w-8 items-center justify-center rounded-full bg-accent text-on-accent shadow-md transition-[opacity,transform] duration-150 [@media(hover:hover)]:flex focus-visible:opacity-100 hover:scale-105 active:scale-95',
            busy ? 'opacity-100' : 'opacity-0 group-hover:opacity-100',
          )}
        >
          <Icon name="play" size={16} filled />
        </button>
      )}
    </div>
  );
}

function SleeveTile({ entry }: { entry: Entry }) {
  const { busy, play } = usePlayForYou(entry.kind, entry.to);
  return (
    <div className="group relative min-w-0 snap-start">
      <Link {...mediaMenuProps({ path: entry.to, title: entry.title })} to={entry.to} className="block rounded-lg transition-transform duration-150 active:scale-[0.985] focus-visible:outline-offset-[-2px]">
        <div className="transition-[filter] duration-150 group-hover:brightness-[1.06]">
          <Sleeve design={entry.design} />
        </div>
        <span className="mt-2 flex items-center gap-1.5 text-sm font-semibold leading-tight group-hover:underline">
          {entry.fresh && <span aria-label="Новый" className="size-1.5 shrink-0 rounded-full bg-accent" />}
          {entry.title}
        </span>
        <span className="mt-1 block min-h-4 text-[13px] leading-tight text-muted">{entry.sub}</span>
      </Link>
      {entry.kind && (
        <button
          type="button"
          disabled={busy}
          onClick={() => void play()}
          aria-label={`Слушать: ${entry.title}`}
          className={playButtonClass('accent', cx(
            'absolute right-2 top-2 hidden size-11 [@media(hover:hover)]:inline-flex focus-visible:opacity-100',
            busy ? 'opacity-100' : 'opacity-0 group-hover:opacity-100',
          ))}
        >
          <Icon name="play" size={16} filled />
        </button>
      )}
    </div>
  );
}

// A series of record sleeves. The three charts share a motif at different scales.
const paper = ['var(--color-accent)', '#98b7cf', '#eddcb3', '#e7ac83', '#dc8c80', '#b6b0cb'];
function Sleeve({ design }: { design: number }) {
  const chart = design >= 2 && design <= 4;
  return (
    <svg aria-hidden viewBox="0 0 160 112" className="block w-full overflow-hidden rounded-lg" style={{ backgroundColor: paper[design] }} fill="#18181a">
      {design === 0 && Array.from({ length: 10 }, (_, i) =>
        <ellipse key={i} cx="80" cy="56" rx="66" ry="20" transform={`rotate(${18 * i} 80 56)`} fill="none" stroke="#18181a" strokeWidth="3" />)}
      {design === 1 && Array.from({ length: 12 }, (_, i) =>
        <path key={i} d="M-5 70 Q35 -5 80 50 T165 25" transform={`translate(0 ${i * 7 - 32})`} fill="none" stroke="#18181a" strokeWidth="4" />)}
      {chart && Array.from({ length: 9 }, (_, i) =>
        <rect key={i} x={i * 19 - 4} y={94 - (i * (design + 8))} width="14" height="130" transform="skewY(5)" />)}
      {chart && <text x="10" y="46" fontSize="46" letterSpacing="-3" fontWeight="800">{['30', '365', '∞'][design - 2]}</text>}
      {design === 5 && Array.from({ length: 10 }, (_, i) =>
        <circle key={i} cx={100 - i * 5} cy="56" r={86 - i * 8} fill="none" stroke="#18181a" strokeWidth="4" />)}
    </svg>
  );
}
