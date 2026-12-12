import { useMemo, useState } from 'react';
import { api } from '../api/client';
import type { RecentPlaceOut, ReleaseOut, TrackOut } from '../api/types';
import { AlbumCard } from '../components/Album';
import { TrackRow } from '../components/catalog';
import { ForYouTiles } from '../components/ForYouTiles';
import { Icon, type IconName } from '../components/Icon';
import { WaveHero } from '../components/WaveHero';
import { Cover, PageBar, SectionTitle } from '../components/ui';
import { useHubEvent } from '../lib/events';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useUnseenReleases } from '../lib/releases';
import { Link } from '../lib/router';

/** «Главная», four things and no more: «Моя волна» — play something;
 * «Продолжить» — the lists last played from; «Новые релизы» — what the followed artists released, as tracks (the
 * bell in the corner of a phone leads to «Подписки» — a computer has them in its side panel); «Для вас» — the lists
 * that make themselves. A block with nothing in it is not shown. */
export function HomePage() {
  const fresh = useUnseenReleases();
  return (
    <div className="pt-safe relative flow-root pb-6">
      <PageBar className="relative flex h-14 items-center justify-between px-4">
        <h1 className="text-[28px] font-bold tracking-tight">Главная</h1>
        <Link to="/subscriptions" aria-label={fresh ? `Релизы: новых ${fresh}` : 'Релизы'} title="Релизы" className="shrink-0 [@media(hover:hover)_and_(pointer:fine)_and_(min-width:1100px)]:hidden">
          <span className="relative flex h-11 w-11 items-center justify-center rounded-full text-fg">
            <Icon name="bell" size={24} />
            {fresh > 0 && <span className="absolute right-2 top-2 h-2.5 w-2.5 rounded-full bg-accent ring-2 ring-bg" />}
          </span>
        </Link>
      </PageBar>
      <Continue />
      <WaveHero />
      <NewReleases />
      <section aria-label="Для вас" className="@container">
        <SectionTitle>Для вас</SectionTitle>
        <ForYouTiles className="px-4" />
      </section>
    </div>
  );
}

/** «Продолжить»: the lists the user last played from — a playlist, «Любимое», an album, an artist, a list of «Для
 * вас» — as tiles, the latest first. */
function Continue() {
  const res = useHubQuery({
    queryKey: qk.library.recent(),
    queryFn: (s) => api.recentPlaces(s),
    keep: 'home-recent',
  });
  const items = res.data ?? [];
  if (!items.length) return null;
  return (
    <section aria-label="Продолжить" className="@container">
      <SectionTitle>Продолжить</SectionTitle>
      <div className="grid grid-cols-2 @[44rem]:grid-cols-4 @[104rem]:grid-cols-8 gap-2 px-4">
        {items.map((p) => (
          <Place key={p.to} p={p} />
        ))}
      </div>
    </section>
  );
}

function Place({ p }: { p: RecentPlaceOut }) {
  return (
    <Link to={p.to} title={p.title} className="flex h-14 min-w-0 items-center gap-2 overflow-hidden rounded-lg bg-surface pr-2 hover:bg-raised @[44rem]:gap-3">
      {p.cover_url ? (
        <Cover src={p.cover_url} size={56} round={p.round} icon={p.icon as IconName} alt="" className={p.round ? 'ml-1 !h-12 !w-12' : '!rounded-none'} />
      ) : (
        <span className="flex h-14 w-14 shrink-0 items-center justify-center bg-accent/20 text-accent">
          <Icon name={p.icon as IconName} size={24} filled={p.icon === 'heart'} />
        </span>
      )}
      <span className="line-clamp-2 min-w-0 text-sm font-semibold leading-tight wrap-anywhere @[44rem]:text-[15px]">{p.title}</span>
    </Link>
  );
}

const TRACKS = 10; // tracks of «Новые релизы»
const OF_ONE = 3; // …of one release at most: an album of twelve would leave room for nobody else

/** «Новые релизы»: what the followed artists released lately, as tracks — the newest release first, its first tracks
 * in their order. A track of a release not seen yet is marked until «Подписки» is opened. */
function NewReleases() {
  const res = useHubQuery({
    queryKey: qk.library.releases(),
    queryFn: (s) => api.releases(s),
    keep: 'releases',
  });
  useHubEvent('library', (e) => (e as { kind?: string }).kind === 'releases' && res.reload(true));
  const [tracks, showTracks] = useState(false);
  const rows = useMemo(() => {
    const out: { t: TrackOut; r: ReleaseOut }[] = [];
    for (const r of res.data?.items ?? []) {
      for (const t of (r.tracks ?? []).slice(0, OF_ONE)) {
        if (out.length >= TRACKS) return out;
        out.push({ t, r });
      }
    }
    return out;
  }, [res.data]);
  if (!res.data?.items.length) return null;
  const queue = rows.map((x) => x.t);
  return (
    <section aria-label="Новые релизы">
      <div className="flex flex-wrap items-center justify-between gap-x-3 px-4 pb-2">
        <h2 className="text-lg font-bold">
          <Link to="/subscriptions" title="Все релизы" className="flex min-h-11 items-center gap-1 hover:underline">
            Новые релизы <Icon name="chevron" size={16} className="text-muted" />
          </Link>
        </h2>
        {!!rows.length && <button type="button" className="flex min-h-11 items-center gap-2 text-sm text-muted hover:text-fg"
          aria-label={tracks ? 'Показать альбомы' : 'Показать треки'} onClick={() => showTracks(!tracks)}>
          <Icon name={tracks ? 'disc' : 'queue'} size={17} />{tracks ? 'Альбомы' : 'Треки'}
        </button>}
      </div>
      {!tracks || !rows.length ? (
        <div className="flex snap-x gap-4 overflow-x-auto px-4 pb-2">
          {res.data.items.slice(0, 16).map((r) =>
            <div className="w-[clamp(9rem,15vw,13rem)] shrink-0 snap-start scroll-ml-4" key={r.album_ref}>
              <AlbumCard album={{ title: r.title, cover: r.cover_url, to: '/album/' + encodeURIComponent(r.album_ref), artist: r.artist }}
                overlay={r.new && <span aria-label="Новый релиз" className="absolute right-2 top-2 size-2 rounded-full bg-accent ring-2 ring-bg" />} />
              <p className="mt-1 text-xs text-muted">{new Date(r.release_date).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', timeZone: 'UTC' })}</p>
            </div>)}
        </div>
      ) : (
      <div className={rows.length > 5 ? 'min-[1700px]:grid min-[1700px]:grid-flow-col min-[1700px]:grid-cols-2 min-[1700px]:gap-x-4' : undefined} style={{ gridTemplateRows: `repeat(${Math.ceil(rows.length / 2)}, auto)` }}>
        {rows.map(({ t, r }, i) => (
          <div key={`${r.album_ref}:${t.ref}`} className="relative">
            {r.new && <span aria-label="новое" title="Вы этого ещё не видели" className="absolute left-0.5 top-1/2 z-10 h-1.5 w-1.5 -translate-y-1/2 rounded-full bg-accent lg:left-1" />}
            <TrackRow track={{ ...t, added_at: r.release_date }} number={i + 1} showAdded queue={queue} />
          </div>
        ))}
      </div>
      )}
    </section>
  );
}
