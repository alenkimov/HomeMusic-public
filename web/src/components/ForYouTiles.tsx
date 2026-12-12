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
import { Icon, type IconName } from './Icon';
import { cx } from './ui';


/** «Для вас»: the lists that make themselves — «Микс дня», «Открытия недели», the tops, «Давно не слушал» — as
 * tiles, each with its mark and how many tracks it has. On «Главная» and in «Библиотека».
 * A newcomer's lists are empty: each says when it will have something, and «Микс дня» leads to the artists to pick. */
export function ForYouTiles({ className }: { className?: string }) {
  const { counts, fresh } = useForYouSummary();
  const newcomer = useNewcomer();
  const count = (n: number | undefined) => (n ? tracksWord(n) : newcomer ? 'появится позже' : n === undefined ? ' ' : tracksWord(n));
  return (
    <div className={cx('grid gap-x-4 gap-y-1 @[21rem]:grid-cols-2 @[40rem]:grid-cols-3 @[86rem]:grid-cols-6', className)}>
      <Tile
        kind={!newcomer && (counts.mix ?? 0) > 0 ? 'mix' : undefined}
        to={newcomer ? tastePath('mix') : '/mix'}
        icon="sparkle"
        title="Микс дня"
        sub={newcomer ? 'после выбора исполнителей' : count(counts.mix)}
        fresh={fresh.has('mix')}
      />
      <Tile
        kind={(counts.weekly ?? 0) > 0 ? 'weekly' : undefined}
        to="/discoveries"
        icon="wave"
        title="Открытия недели"
        sub={count(counts.weekly)}
        fresh={fresh.has('weekly')}
      />
      {AUTO_PLAYLISTS.map((a) => (
        <Tile
          key={a.kind}
          kind={(counts[a.kind] ?? 0) > 0 ? a.kind : undefined}
          to={`/auto/${a.kind}`}
          icon={a.icon}
          title={a.title}
          sub={count(counts[a.kind])}
        />
      ))}
    </div>
  );
}

function Tile({ kind, to, icon, title, sub, fresh }: { kind?: string; to: string; icon: IconName; title: string; sub: string; fresh?: boolean }) {
  const [busy, setBusy] = useState(false);
  const play = async () => {
    if (!kind || busy) return;
    setBusy(true);
    const res = await attempt(() => api.forYouList(kind, {}));
    setBusy(false);
    if (res?.tracks.length) playAll(res.tracks, { context: res.context, listId: forYouListId(kind), page: to });
  };
  return (
    <div className="group relative min-w-0">
      <Link to={to} className="flex min-h-16 items-center gap-2 rounded-lg py-2 hover:bg-surface">
        <span className="relative grid size-11 shrink-0 place-items-center text-accent">
          <Icon name={icon} size={22} />
          {fresh && <span aria-label="Новый" className="absolute right-0.5 top-1 size-1.5 rounded-full bg-accent" />}
        </span>
        <span className="min-w-0">
          <span className="line-clamp-2 text-sm font-semibold leading-tight @[40rem]:text-[15px]">{title}</span>
          <span className="mt-1 line-clamp-2 text-[13px] leading-tight text-muted">{sub}</span>
        </span>
      </Link>
      {kind && (
        <button
          type="button"
          onClick={() => void play()}
          aria-label={`Слушать: ${title}`}
          title={`Слушать: ${title}`}
          className={cx(
            'absolute left-0 top-1/2 hidden size-11 -translate-y-1/2 items-center justify-center rounded-full bg-accent text-on-accent transition [@media(hover:hover)]:flex focus-visible:opacity-100 hover:scale-105 active:scale-95',
            busy ? 'opacity-100' : 'opacity-0 group-hover:opacity-100',
          )}
        >
          <Icon name="play" size={16} filled className="translate-x-px" />
        </button>
      )}
    </div>
  );
}
