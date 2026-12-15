import { mediaMenuProps } from '../lib/mediaMenu';
import { useState } from 'react';
import { api } from '../api/client';
import { useForYouSummary } from '../lib/forYou';
import { tracksWord } from '../lib/format';
import { Link } from '../lib/router';
import { tastePath, useNewcomer } from '../lib/taste';
import { AUTO_PLAYLISTS } from '../lib/stats';
import { forYouListId } from '../lib/playbackModes';
import { attempt } from '../lib/ui';
import { playAll } from './catalog';
import { Icon } from './Icon';
import { cx, playButtonClass } from './ui';


/** «Для вас»: the lists that make themselves — «Микс дня», «Открытия недели», the tops, «Давно не слушал» — as
 * one shelf on the home page.
 * A newcomer's lists are empty: each says when it will have something, and «Микс дня» leads to the artists to pick. */
export function ForYouTiles({ className }: { className?: string }) {
  const { counts, fresh } = useForYouSummary();
  const newcomer = useNewcomer();
  const count = (n: number | undefined) => (n ? tracksWord(n) : newcomer ? 'появится позже' : n === undefined ? ' ' : tracksWord(n));
  return (
    <div className={cx('no-scrollbar grid grid-flow-col auto-cols-[42%] gap-3 overflow-x-auto snap-x [@media(hover:hover)_and_(pointer:fine)]:snap-none @[27rem]:auto-cols-[30%] @[44rem]:auto-cols-[22%] @[52rem]:grid-cols-6 @[52rem]:gap-4', className)}>
      <Tile
        kind={!newcomer && (counts.mix ?? 0) > 0 ? 'mix' : undefined}
        to={newcomer ? tastePath('mix') : '/mix'}
        design={0}
        title="Микс дня"
        sub={newcomer ? 'после выбора исполнителей' : count(counts.mix)}
        fresh={fresh.has('mix')}
      />
      <Tile
        kind={(counts.weekly ?? 0) > 0 ? 'weekly' : undefined}
        to="/discoveries"
        design={1}
        title="Открытия недели"
        sub={count(counts.weekly)}
        fresh={fresh.has('weekly')}
      />
      {AUTO_PLAYLISTS.map((a, i) => (
        <Tile
          key={a.kind}
          kind={(counts[a.kind] ?? 0) > 0 ? a.kind : undefined}
          to={`/auto/${a.kind}`}
          design={i + 2}
          title={a.title}
          sub={count(counts[a.kind])}
        />
      ))}
    </div>
  );
}

function Tile({ kind, to, design, title, sub, fresh }: { kind?: string; to: string; design: number; title: string; sub: string; fresh?: boolean }) {
  const [busy, setBusy] = useState(false);
  const play = async () => {
    if (!kind || busy) return;
    setBusy(true);
    const res = await attempt(() => api.forYouList(kind, {}));
    setBusy(false);
    if (res?.tracks.length) playAll(res.tracks, { context: res.context, listId: forYouListId(kind), page: to });
  };
  return (
    <div className="group relative min-w-0 snap-start">
      <Link {...mediaMenuProps({ path: to, title })} to={to} className="block rounded-lg transition-transform duration-150 active:scale-[0.985] focus-visible:outline-offset-[-2px]">
        <div className="transition-[filter] duration-150 group-hover:brightness-[1.06]">
          <Sleeve design={design} />
        </div>
        <span className="mt-2 flex items-center gap-1.5 text-sm font-semibold leading-tight group-hover:underline">
          {fresh && <span aria-label="Новый" className="size-1.5 shrink-0 rounded-full bg-accent" />}
          {title}
        </span>
        <span className="mt-1 block min-h-4 text-[13px] leading-tight text-muted">{sub}</span>
      </Link>
      {kind && (
        <button
          type="button"
          disabled={busy}
          onClick={() => void play()}
          aria-label={`Слушать: ${title}`}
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
