import { useState } from 'react';
import { api } from '../api/client';
import { useForYouCounts, useForYouFresh } from '../lib/forYou';
import { tracksWord } from '../lib/format';
import { Link } from '../lib/router';
import { tastePath, useNewcomer } from '../lib/taste';
import { AUTO_PLAYLISTS } from '../lib/stats';
import { forYouListId } from '../lib/playbackModes';
import { attempt } from '../lib/ui';
import { playAll } from './catalog';
import { Icon, type IconName } from './Icon';
import { cx, Badge } from './ui';

const TINTS = ['bg-accent/15 text-accent', 'bg-[#2ba6bc]/15 text-[#5fcfe2]', 'bg-[#f2b705]/15 text-[#f5cd4d]', 'bg-[#fb923c]/15 text-[#fda766]'];

/** «Для вас»: the lists that make themselves — «Микс дня», «Открытия недели», the tops, «Давно не слушал» — as
 * tiles, each with its mark in its own colour and how many tracks it has. On «Главная» and in «Библиотека».
 * A newcomer's lists are empty: each says when it will have something, and «Микс дня» leads to the artists to pick. */
export function ForYouTiles({ className }: { className?: string }) {
  const counts = useForYouCounts();
  const fresh = useForYouFresh();
  const newcomer = useNewcomer();
  const count = (n: number | undefined) => (n ? tracksWord(n) : newcomer ? 'появится позже' : n === undefined ? ' ' : tracksWord(n));
  return (
    <div className={cx('grid grid-cols-2 gap-2', className)}>
      <Tile
        kind={!newcomer && (counts.mix ?? 0) > 0 ? 'mix' : undefined}
        to={newcomer ? tastePath('mix') : '/mix'}
        icon="sparkle"
        tint="bg-[#a78bfa]/15 text-[#b9a3fb]"
        title="Микс дня"
        sub={newcomer ? 'после выбора исполнителей' : count(counts.mix)}
        fresh={fresh.has('mix')}
      />
      <Tile
        kind={(counts.weekly ?? 0) > 0 ? 'weekly' : undefined}
        to="/discoveries"
        icon="wave"
        tint="bg-[#4da3ff]/15 text-[#7dbbff]"
        title="Открытия недели"
        sub={count(counts.weekly)}
        fresh={fresh.has('weekly')}
      />
      {AUTO_PLAYLISTS.map((a, i) => (
        <Tile
          key={a.kind}
          kind={(counts[a.kind] ?? 0) > 0 ? a.kind : undefined}
          to={`/auto/${a.kind}`}
          icon={a.icon}
          tint={TINTS[i % TINTS.length]}
          title={a.title}
          sub={count(counts[a.kind])}
        />
      ))}
    </div>
  );
}

function Tile({ kind, to, icon, tint, title, sub, fresh }: { kind?: string; to: string; icon: IconName; tint: string; title: string; sub: string; fresh?: boolean }) {
  const [busy, setBusy] = useState(false);
  const play = async () => {
    if (!kind || busy) return;
    setBusy(true);
    const res = await attempt(() => api.forYouList(kind, {}));
    setBusy(false);
    if (res?.tracks.length) playAll(res.tracks, { context: res.context, listId: forYouListId(kind), page: to });
  };
  return (
    <div className="group relative">
      <Link to={to} className="flex flex-col gap-2.5 rounded-2xl bg-surface px-3.5 py-3 hover:bg-raised">
        <span className="flex items-center justify-between">
          <span className={`flex h-8 w-8 items-center justify-center rounded-full ${tint}`}>
            <Icon name={icon} size={18} />
          </span>
          {/* made since it was last opened */}
          {fresh && <Badge solid>новый</Badge>}
        </span>
        <span className="min-w-0">
          <span className="block truncate text-[15px] font-semibold">{title}</span>
          <span className="block truncate text-[13px] text-muted">{sub}</span>
        </span>
      </Link>
      {kind && (
        <button
          type="button"
          onClick={() => void play()}
          aria-label={`Слушать: ${title}`}
          title={`Слушать: ${title}`}
          className={cx(
            'absolute left-3.5 top-3 hidden h-8 w-8 items-center justify-center rounded-full bg-accent text-on-accent shadow-md transition [@media(hover:hover)]:flex focus-visible:opacity-100 hover:scale-105 active:scale-95',
            busy ? 'opacity-100' : 'opacity-0 group-hover:opacity-100',
          )}
        >
          <Icon name="play" size={16} filled className="translate-x-px" />
        </button>
      )}
    </div>
  );
}
