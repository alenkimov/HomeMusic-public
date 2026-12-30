import { mediaMenuProps } from '../lib/mediaMenu';
import { useMemo, useState } from 'react';
import { api } from '../api/client';
import type { RecentPlaceOut, ReleaseOut, TrackOut } from '../api/types';
import { MusicShelf, ShelfAlbum } from '../components/MusicShelf';
import { TrackRow } from '../components/catalog';
import { ForYouTiles } from '../components/ForYouTiles';
import { Icon, type IconName } from '../components/Icon';
import { WaveHero } from '../components/WaveHero';
import { Cover, PageBar, cx, iconButtonClass } from '../components/ui';
import { cascadeProps, useCascadeOnce } from '../components/Skeletons';
import { withAlbumCover } from '../lib/albumTracks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useReleases } from '../lib/releases';
import { Link, artistPath, enc } from '../lib/router';

export function HomePage() {
  const releases = useReleases();
  const fresh = releases.data?.unseen ?? 0;
  const recent = useHubQuery({
    queryKey: qk.library.recent(),
    queryFn: (s) => api.recentPlaces(s),
    keep: 'home-recent',
  });
  const items = recent.data ?? [];
  const hasRecent = !!items.length || recent.loading;
  const cascadeRecent = useCascadeOnce(items.length > 0);
  return (
    <div className="hm-collection pt-safe pb-6">
      <WaveHero />
      <PageBar className="flex min-h-16 items-center gap-1 py-2 @[44rem]:min-h-20">
        <h1 className="hm-page-title flex-1">{hasRecent ? 'Продолжить' : 'Главная'}</h1>
        <Link to="/history" title="История прослушиваний" aria-label="История прослушиваний"
          className={iconButtonClass('text-muted hover:text-fg')}>
          <Icon name="history" size={21} />
        </Link>
        <Link to="/subscriptions" aria-label={fresh ? `Релизы: новых ${fresh}` : 'Релизы'} title="Релизы"
          className={iconButtonClass('relative text-muted hover:text-fg')}>
          <Icon name="bell" size={21} />
          {fresh > 0 && <span className="absolute right-2 top-2 h-2.5 w-2.5 rounded-full bg-accent ring-2 ring-bg" />}
        </Link>
      </PageBar>
      <div className="flex flex-col gap-(--section-gap)">
        {hasRecent && (
          <section aria-label="Продолжить" aria-busy={!items.length || undefined} className="hm-recent grid grid-cols-2 gap-2 @[42rem]:grid-cols-4 @[104rem]:grid-cols-8">
            {items.length ? items.map((p, i) => <Place key={p.to} p={p} index={i} cascade={cascadeRecent} />)
              : Array.from({ length: 8 }, (_, i) => <div key={i} aria-hidden className="skeleton h-(--place-size) rounded-lg" />)}
          </section>
        )}
        <NewReleases res={releases} />
        <section aria-label="Для вас">
          <h2 className="hm-section-name mb-3">Для вас</h2>
          <ForYouTiles />
        </section>
      </div>
    </div>
  );
}

function Place({ p, index, cascade }: { p: RecentPlaceOut; index: number; cascade: boolean }) {
  const cp = cascadeProps(index, cascade);
  return (
    <Link {...mediaMenuProps({ path: p.to, title: p.title, cover: p.cover_url })} to={p.to} title={p.title} style={cp.style} className={cx('flex h-(--place-size) min-w-0 items-center gap-2 overflow-hidden rounded-lg bg-surface pr-2 transition-[background-color,transform] duration-150 hover:bg-raised active:scale-[0.985] @[44rem]:gap-3', cp.className)}>
      {p.cover_url ? (
        <Cover src={p.cover_url} round={p.round} icon={p.icon as IconName} alt="" className={p.round ? 'ml-1 size-[calc(var(--place-size)-.5rem)]' : 'size-(--place-size) !rounded-none'} />
      ) : (
        <span className="grid size-(--place-size) shrink-0 place-items-center bg-accent/12 text-accent">
          <Icon name={p.icon as IconName} size={24} filled={p.icon === 'heart'} />
        </span>
      )}
      <span className="min-w-0 truncate text-[13px] font-semibold @[26rem]:whitespace-normal @[26rem]:line-clamp-2 @[26rem]:text-sm @[52rem]:text-[15px]">{p.title}</span>
    </Link>
  );
}

const TRACKS = 10; // tracks of «Новые релизы»
const OF_ONE = 3; // …of one release at most: an album of twelve would leave room for nobody else

function NewReleases({ res }: { res: ReturnType<typeof useReleases> }) {
  const [tracks, showTracks] = useState(false);
  const rows = useMemo(() => {
    const out: { t: TrackOut; r: ReleaseOut }[] = [];
    for (const r of res.data?.items ?? []) {
      for (const t of withAlbumCover(r.tracks?.slice(0, OF_ONE), r.cover_url)) {
        if (out.length >= TRACKS) return out;
        out.push({ t, r });
      }
    }
    return out;
  }, [res.data]);
  const queue = useMemo(() => rows.map((x) => x.t), [rows]);
  const cascadeAlbums = useCascadeOnce(Boolean(res.data?.items.length));
  if (!res.data?.items.length && !res.loading) return null;
  const showList = tracks && rows.length > 0;
  return (
    <section aria-label="Новые релизы">
      <MusicShelf storageKey="home:releases"
        title={<Link to="/subscriptions" title="Все релизы" className="group inline-flex min-h-11 items-center gap-1 transition-opacity duration-150 active:opacity-75">
          Новые релизы <Icon name="chevron" size={17} className="text-muted transition-[transform,color] duration-150 group-hover:translate-x-0.5 group-hover:text-fg" />
        </Link>}
        action={!!rows.length && <button type="button" className="flex min-h-11 min-w-11 items-center justify-center gap-2 text-sm text-muted transition-[color,transform] duration-150 hover:text-fg active:scale-[0.97]"
          aria-label={showList ? 'Показать альбомы' : 'Показать треки'} onClick={() => showTracks(!tracks)}>
          <Icon name={showList ? 'disc' : 'queue'} size={18} />
          <span className="hidden @[25rem]:inline">{showList ? 'Альбомы' : 'Треки'}</span>
        </button>}
        list={showList ? (
          <div className="-mx-(--gutter)">
            <div className={rows.length > 5 ? 'min-[1700px]:grid min-[1700px]:grid-flow-col min-[1700px]:grid-cols-2 min-[1700px]:gap-x-4' : undefined} style={{ gridTemplateRows: `repeat(${Math.ceil(rows.length / 2)}, auto)` }}>
              {rows.map(({ t, r }, i) => (
                <div key={`${r.album_ref}:${t.ref}`} className="relative">
                  {r.new && <span aria-label="новое" title="Вы этого ещё не видели" className="absolute left-0.5 top-1/2 z-10 h-1.5 w-1.5 -translate-y-1/2 rounded-full bg-accent lg:left-1" />}
                  <TrackRow track={{ ...t, added_at: r.release_date }} number={i + 1} showAdded queue={queue} />
                </div>
              ))}
            </div>
          </div>
        ) : undefined}>
        {res.data?.items.slice(0, 16).map((r, i) => {
          const cp = cascadeProps(i, cascadeAlbums);
          return (
            <div key={r.album_ref} className={cp.className} style={cp.style}>
              <ShelfAlbum
                to={'/album/' + enc(r.album_ref)}
                refId={r.album_ref}
                title={r.title}
                artist={r.artist}
                artistTo={r.artist_ref ? artistPath({ ref: r.artist_ref }) : (r.artist ? `/artist-named/${enc(r.artist)}` : null)}
                cover={r.cover_url}
                date={r.release_date}
                fresh={r.new}
              />
            </div>
          );
        }) ?? Array.from({ length: 8 }, (_, i) => (
          <div key={i} aria-hidden="true" className="pb-12">
            <div className="skeleton aspect-square rounded-md" />
            <div className="skeleton mt-2 h-3.5 w-4/5 rounded" />
            <div className="skeleton mt-1.5 h-3 w-3/5 rounded" />
          </div>
        ))}
      </MusicShelf>
    </section>
  );
}
