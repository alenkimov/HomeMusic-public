import { menuGroup } from '../lib/menuLayout';
import { useContext, useEffect, useMemo, useState } from 'react';
import { api } from '../api/client';
import type { AlbumOut, ArtistPageOut, TrackOut } from '../api/types';
import { ArtistBubble, ReleaseCard, TrackRow, TrackTableHeader } from '../components/catalog';
import { TrackTable, useTrackTable } from '../components/TrackTable';
import { Icon } from '../components/Icon';
import { CatalogSourceMarks } from '../components/CatalogSourceMarks';
import { serviceName } from '../components/ServiceBadge';
import { partitionNamesakeClutter } from '../lib/namesakeClutter';
import { ListBar } from '../components/ListBar';
import { ArtistLooksWindow } from '../components/ArtistLooks';
import { ArtistServiceButtons } from '../components/ArtistSources';
import { SourceStatuses } from '../components/SourceStatuses';
import { ArtistProjects, ArtistWindow, artistHint, useArtistCard } from '../components/ArtistNames';
import { Button, Cover, Empty, ErrorState, HeroSkeleton, IconButton, PageHeader, Sheet, SkeletonRows, cx, iconButtonClass, SectionTitle, Segmented } from '../components/ui';
import { cascadeProps, useCascadeOnce } from '../components/Skeletons';
import { findCachedArtist, findCachedArtistByName, type CachedArtistPreview } from '../lib/cachedPreview';
import { useDesktop } from '../lib/desktop';
import { ContextMenu, menuPressProps, useContextMenu } from '../components/ContextMenu';
import { startDownload } from '../lib/actions';
import { setDisliked, useDisliked } from '../lib/dislikes';
import { plural, tracksWord } from '../lib/format';
import { useRememberScrollX, useSourceRequest } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useHubEvent } from '../lib/events';
import { imageUrl } from '../lib/img';
import { MusicShelf } from '../components/MusicShelf';
import { Link, RouteBackground, artistPath, enc, navigate, useCanonicalPath } from '../lib/router';
import { imageUrl as menuImage } from '../lib/img';
import { copyImage, copyText } from '../lib/share';
import { hasPerm } from '../lib/permissions';
import { useSession } from '../lib/session';
import { isLiked, toggleLike, useLiked, useLikesKnown } from '../lib/stars';
import { confirmDialog, toast } from '../lib/ui';
import { playArtist, prefetchArtistTracks } from '../lib/artistShuffle';
import { artistListId } from '../lib/playbackModes';
import { primeMobileSearchFocus } from '../lib/mobileSearch';
import { useRegisterPullSearch } from '../lib/topPull';
import { startWave } from '../lib/wave';

function PopularTracks({ tracks }: { tracks: readonly TrackOut[] }) {
  const twoLists = useTrackTable()?.twoLists;
  const middle = Math.ceil(tracks.length / 2);
  const lists = twoLists ? [tracks.slice(0, middle), tracks.slice(middle)] : [tracks];
  const cascade = useCascadeOnce(tracks.length > 0);
  return (
    <div className={twoLists ? 'grid grid-cols-2 gap-x-4' : undefined}>
      {lists.map((list, side) => (
        <div key={side} className="min-w-0">
          <TrackTableHeader numbered />
          {list.map((track, i) => {
            const rank = side * middle + i;
            const cp = cascadeProps(rank, cascade);
            return (
              <div key={track.ref} className={cp.className} style={cp.style}>
                <TrackRow track={track} number={rank + 1} queue={tracks} />
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
}

function ArtistLoadingHero({ cached, back, status }: { cached: CachedArtistPreview; back: string; status?: React.ReactNode }) {
  return (
    <div>
      <ListBar title={cached.name} kind="Артист" back={back} overBanner={Boolean(cached.banner_url)} before={status || undefined} />
      <ArtistBanner name={cached.name} banner={cached.banner_url} photo={cached.picture_url} />
      <div className="relative z-[1] min-h-[60dvh] bg-bg pt-3">
        <SkeletonRows n={8} />
      </div>
    </div>
  );
}

/** An artist's page (`/artist/<ref>`; a library artist the catalog knows opens it too): a list's head — the photo,
 * the name, ▶ and the shuffle of the popular tracks — then a row of buttons: «Подписаться», «Вам нравится» (the
 * user's liked tracks the artist is on, when there are any) and ⋯ (the wave by the artist, downloading everything,
 * sharing, «Не включать»). Under them the ten popular tracks (two columns of five in a wide window), then
 * «Дискография»: the releases in a row that scrolls sideways, newest first, by kind, and the way to all of them
 * with their tracks (the heading, `pages/Discography.tsx`).
 *
 * Where the artist has a wide picture (the Hub finds one and keeps it: `catalog/banners.py`) it is the head of the
 * page, the name over it; where there is none — the round photo beside the name, as a list's head.
 *
 * An artist the user does not listen to (`lib/dislikes.ts`) has a grey page that says so and offers to bring them
 * back: nothing of theirs plays by itself, a track tapped still does. */

const POPULAR = 10;
const IN_ROW = 20; // releases in the row of the page; the rest are on «Дискография»

type Kind = 'all' | 'album' | 'single';
const KINDS: Array<{ value: Kind; label: string }> = [
  { value: 'all', label: 'Все' },
  { value: 'album', label: 'Альбомы' },
  { value: 'single', label: 'Синглы и EP' },
];
const kindOf = (a: AlbumOut): Kind => (a.record_type === 'single' || a.record_type === 'ep' ? 'single' : 'album');

/** The user's liked tracks this artist is on (credited anywhere, not only first). */
function useLikedBy(artistId: number | null | undefined): number {
  const liked = useHubQuery({
    queryKey: artistId != null ? qk.library.likedSummary(artistId) : qk.library.liked(undefined),
    queryFn: (s) => api.artistLiked(artistId!, s, true),
    enabled: artistId != null,
  });
  return liked.data && liked.data.artist_id === artistId ? liked.data.count : 0;
}

/** An artist known by the name alone (`/artist-named/<name>`, from a player): the catalog's artist of that name
 * takes the place of this page; when it has none, the search for the name does. */
export function ArtistNamedPage({ name }: { name: string }) {
  const background = useContext(RouteBackground);
  const res = useHubQuery({
    queryKey: qk.catalog.artist(`named:${name}`),
    queryFn: (s) => api.artistNamed(name, s),
  });
  const cached = useMemo(() => findCachedArtistByName(name), [name]);
  useEffect(() => {
    if (!background && res.data) navigate(res.data.ref ? `/artist/${enc(res.data.ref)}` : `/search?q=${enc(name)}`, { replace: true });
  }, [background, res.data, name]);
  if (res.error) return (<><PageHeader hero title={name} back="/search" /><ErrorState text={res.error} onRetry={() => res.reload()} /></>);
  return cached ? (
    <ArtistLoadingHero cached={cached} back="/search" />
  ) : (
    <><PageHeader hero title={name} back="/search" /><HeroSkeleton round rows={10} /></>
  );
}

export function ArtistPage({ refId, initialPath }: { refId: string; initialPath?: string }) {
  const { res, sources } = useSourceRequest(`artist:${refId}`, (s, update) => api.artist(refId, s, false, update));
  // the Hub put this page together anew (it was old, or the first one lacked a catalog): taken without a spinner
  useHubEvent('artist', (e) => {
    const d = res.data;
    if (String(e.id) === refId || e.refs.includes(refId) || (d && (d.artist.hub_artist_id === e.id || (d.profiles ?? []).some((r) => e.refs.includes(r))))) res.reload(true);
  });
  const status = sources.length > 0 && <SourceStatuses sources={sources} label="Статусы источников исполнителя" />;
  const { me } = useSession();
  const canMap = !!me.artist_map; // «Карта похожих» is there
  const desktop = useDesktop();
  const menu = useContextMenu();
  const [naming, setNaming] = useState<'names' | 'looks' | null>(null); // a window of the artist's ⋯
  const [profiles, setProfiles] = useState(false);
  const [changingFollow, setChangingFollow] = useState(false);
  const d: ArtistPageOut | undefined = res.data;
  const artist = d?.artist;
  const catalogRef = artist?.ref ?? (refId.includes(':') ? refId : `artist:${refId}`);
  const identityRef = artist?.hub_artist_id ? `artist:${artist.hub_artist_id}` : catalogRef;
  const artistTracksRef = artist ? String(artist.hub_artist_id ?? artist.ref) : null;
  const artistId = artist ? artistListId(artist.ref, artist.hub_artist_id) : null;
  useEffect(() => {
    if (!artistTracksRef) return;
    const t = window.setTimeout(() => prefetchArtistTracks(artistTracksRef), 350);
    return () => window.clearTimeout(t);
  }, [artistTracksRef]);
  const target = { targetType: 'artist' as const, ref: identityRef, data: { name: artist?.name ?? '' } };
  const followed = useLiked(target);
  const likesKnown = useLikesKnown(); // until the likes are read the button is not shown: it may be one to take back
  const hidden = useDisliked({ artist_ref: identityRef });
  const likedBy = useLikedBy(artist?.hub_artist_id);
  useCanonicalPath(initialPath ?? `/artist/${enc(refId)}`, artist?.hub_artist_id ? artistPath(artist) : undefined);
  // the artist as the Hub knows them: the name everyone sees may be another spelling than the catalog's
  const names = useArtistCard(artist?.name, artist ? identityRef : undefined);
  const cached = useMemo(() => findCachedArtist(refId, 'catalog'), [refId]);
  const pullSearchTarget = artist ? `${artistPath(artist)}/discography?view=tracks&search=1` : null;
  useRegisterPullSearch(
    pullSearchTarget
      ? () => {
          primeMobileSearchFocus();
          navigate(pullSearchTarget);
        }
      : null,
  );
  if (res.loading && !d) {
    return cached
      ? <ArtistLoadingHero cached={cached} back="/search" status={status} />
      : (<><PageHeader hero title="Исполнитель" back="/search" right={status} /><HeroSkeleton round rows={10} /></>);
  }
  if (!d || !artist) return (<><PageHeader hero title="Исполнитель" back="/search" right={status} /><ErrorState text={res.error ?? 'Исполнитель не найден'} onRetry={() => res.reload()} /></>);

  const releases = [...d.albums, ...d.singles, ...d.compilations].sort((a, b) => (b.release_date ?? '').localeCompare(a.release_date ?? ''));
  const top = d.top_tracks.slice(0, POPULAR);

  const hasProfiles = !!names.card?.projects?.length || !!d.sources?.length;
  const changeFollow = async () => {
    if (changingFollow) return;
    setChangingFollow(true);
    try {
      await toggleLike(target, true);
      if (isLiked(target) === followed) return;
      const undo = () => { if (isLiked(target) !== followed) void toggleLike(target, true); };
      toast(followed ? 'Вы отписались от ' + shownName : 'Новые релизы ' + shownName + ' появятся в «Релизах»',
        followed ? 'info' : 'success', { label: 'Отменить', run: undo });
    } finally {
      setChangingFollow(false);
    }
  };
  const downloadAll = async () => {
    const missing = (xs: AlbumOut[]) => xs.filter((a) => a.owned_status !== 'full');
    const base = [...missing(d.albums), ...missing(d.singles)];
    const tracks = base.reduce((n, a) => n + Math.max(0, (a.nb_tracks ?? 0) - (a.owned_count ?? 0)), 0);
    const comp = missing(d.compilations).length;
    if (!base.length && !comp) {
      toast('Все альбомы и синглы этого исполнителя уже в библиотеке', 'info');
      return;
    }
    const body = `Будет скачано релизов: ${base.length} (альбомы, синглы и EP)` + (tracks ? `, примерно ${tracksWord(tracks)}` : '') + '.\nУже скачанные треки пропускаются.' + (comp ? `\nСборники (${comp}) не включаются.` : '');
    if (!(await confirmDialog({ title: `Скачать всю дискографию ${artist.name}?`, body, okLabel: 'Скачать' }))) return;
    await startDownload({ artist_ref: String(artist.hub_artist_id ?? artist.ref), record_types: ['album', 'single', 'ep'] });
    res.reload(true);
  };
  const share = async () => {
    const url = `${window.location.origin}/#${artistPath(artist)}`;
    toast((await copyText(url)) ? 'Ссылка на исполнителя скопирована' : url, 'success');
  };
  const hide = async () => {
    if (hidden) return void setDisliked({ artist_ref: identityRef, artist: artist.name }, false);
    if (!(await confirmDialog({ title: `Не включать ${artist.name}?`, body: 'Треки этого исполнителя, и те, где он участвует, не будут попадать в волну, миксы и открытия, а в плейлистах будут пропускаться. Нажатый вручную трек сыграет. Вернуть можно здесь же или в «Меню → Скрытое».', okLabel: 'Не включать', danger: true }))) return;
    await setDisliked({ artist_ref: identityRef, artist: artist.name }, true);
  };

  const shownName = names.card?.name ?? artist.name;
  const startArtistPlay = () => void playArtist(artistTracksRef!, artistId!, top, artistPath(artist));
  const sourcesList = d.sources ?? [];
  const hasLiked = artist.hub_artist_id != null && likedBy > 0;
  const hasProjects = (names.card?.projects?.length ?? 0) > 0;
  const hasServices = sourcesList.length > 0;
  const likedChip = hasLiked ? (
    <Link
      to={`/liked/artist/${artist.hub_artist_id}`}
      title={`Вам нравится: ${tracksWord(likedBy)} этого исполнителя в «Любимом»`}
      className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg px-2 text-sm font-semibold text-fg transition hover:bg-fg/[0.08] active:scale-[0.98]"
    >
      <Icon name="heart" size={15} filled className="text-accent" />
      <span className="tabular-nums">{tracksWord(likedBy)}</span>
    </Link>
  ) : null;

  return (
    <div className={hidden ? 'grayscale' : undefined}>
      <ListBar
        title={shownName}
        kind="Артист"
        back="/search"
        overBanner={Boolean(d.banner_url)}
        tracks={hidden ? undefined : top}
        context="artist"
        listId={artistId}
        onPlay={hidden ? undefined : startArtistPlay}
        before={(res.loading || sources.some((s) => s.state === 'searching')) ? status : undefined}
        menu={
          <button type="button" onClick={menu.fromButton} aria-label="Ещё" title="Ещё" className={iconButtonClass('relative !h-10 !w-10 text-muted hover:text-fg')}>
            <Icon name="more" size={22} />
            {/* somebody looks like the same artist under another spelling: «Соцсети, проекты и псевдонимы» says who */}
            {artistHint(names.card) && <span aria-hidden="true" className="absolute right-1.5 top-1.5 h-2 w-2 rounded-full bg-ai" />}
          </button>
        }
        searchAction={
          <IconButton
            icon="search"
            size={20}
            label="Поиск по трекам и релизам исполнителя"
            onClick={() => {
              primeMobileSearchFocus();
              navigate(`${artistPath(artist)}/discography?view=tracks&search=1`);
            }}
            className="text-muted hover:text-fg"
          />
        }
        like={
          !hidden && likesKnown ? (
            <IconButton
              icon="heart"
              filled={followed}
              size={20}
              busy={changingFollow}
              aria-pressed={followed}
              label={followed ? 'Вы подписаны на исполнителя' : 'Подписаться: новые релизы появятся в «Релизах»'}
              onClick={() => void changeFollow()}
              className={followed ? '!text-accent' : 'text-muted hover:text-fg'}
            />
          ) : undefined
        }
      />
      <div {...menuPressProps(menu.openAt)}><ArtistBanner name={shownName} banner={d.banner_url} photo={artist.picture_url} /></div>

      <div className="relative z-[1] min-h-[60dvh] bg-bg">
      {hidden ? (
        <div className="mx-4 mb-3 rounded-2xl bg-danger/15 px-4 py-3 text-sm text-fg lg:mx-6">
          <p>Вы не слушаете этого исполнителя. Его треков нет в волне, миксах и открытиях, а в плейлистах они пропускаются.</p>
          <Button small className="mt-3" onClick={() => void setDisliked({ artist_ref: identityRef, artist: artist.name }, false)}>
            Вернуть
          </Button>
        </div>
      ) : (hasLiked || hasProjects || hasServices) ? (
        desktop ? (
          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 px-4 pb-3 pt-2.5 lg:px-6">
            {(hasLiked || hasProjects) && (
              <div className="-ml-2 flex min-w-0 flex-wrap items-center gap-0.5">
                {likedChip}
                {hasLiked && hasProjects && <span aria-hidden="true" className="mx-1.5 h-3.5 w-px shrink-0 bg-fg/[0.12]" />}
                {hasProjects && <ArtistProjects card={names.card} collapse={2} />}
              </div>
            )}
            {hasServices && (
              <div className="ml-auto -mr-1.5 flex shrink-0 items-center gap-0.5">
                <ArtistServiceButtons sources={sourcesList} />
              </div>
            )}
          </div>
        ) : hasProjects ? (
          <div className="flex flex-col gap-1 px-4 pb-3 pt-2.5">
            <div className="no-scrollbar -ml-2 flex items-center gap-0.5 overflow-x-auto pr-5 [mask-image:linear-gradient(to_right,#000_calc(100%-1.25rem),transparent)]">
              {likedChip}
              {hasLiked && <span aria-hidden="true" className="mx-1.5 h-3.5 w-px shrink-0 bg-fg/[0.12]" />}
              <ArtistProjects card={names.card} />
            </div>
            {hasServices && (
              <div className="no-scrollbar -ml-1.5 flex items-center gap-0.5 overflow-x-auto pr-5 [mask-image:linear-gradient(to_right,#000_calc(100%-1.25rem),transparent)]">
                <ArtistServiceButtons sources={sourcesList} />
              </div>
            )}
          </div>
        ) : (
          <div className="px-4 pb-3 pt-2.5">
            <div className="no-scrollbar -ml-2 flex items-center gap-0.5 overflow-x-auto pr-5 [mask-image:linear-gradient(to_right,#000_calc(100%-1.25rem),transparent)]">
              {likedChip}
              {hasLiked && hasServices && <span aria-hidden="true" className="mx-1.5 h-3.5 w-px shrink-0 bg-fg/[0.12]" />}
              {hasServices && <ArtistServiceButtons sources={sourcesList} />}
            </div>
          </div>
        )
      ) : null}

      {profiles && (
        <Sheet open onClose={() => setProfiles(false)} title="Профили и проекты">
          <div className="flex flex-wrap gap-2 [&>*]:min-h-10">
            <ArtistProjects card={names.card} />
            <ArtistServiceButtons sources={sourcesList} showNames />
          </div>
        </Sheet>
      )}
      {top.length > 0 && (
        <section aria-label="Популярное">
          <div className="flex items-center gap-2 px-4 pb-1 pt-3 lg:px-6">
            <h2 className="hm-section-name">Популярное</h2>
            <CatalogSourceMarks services={d.top_track_sources?.slice(0, top.length) ?? []} ranked />
            {releases.length > 0 && (
              <Link to={artistPath(artist) + '/discography?view=tracks'} aria-label="Все треки" className="ml-auto inline-flex min-h-11 min-w-11 shrink-0 items-center justify-end gap-1 text-sm text-muted hover:text-fg">
                <span className="max-[359px]:hidden">Все треки</span> <Icon name="chevron" size={15} />
              </Link>
            )}
          </div>
          <TrackTable tracks={top} numbered kind="popular">
            <PopularTracks tracks={top} />
          </TrackTable>
        </section>
      )}

      {releases.length > 0 && <Discography artistRef={String(artist.hub_artist_id ?? artist.ref)} artistName={shownName} releases={releases} />}

      {/* a name the catalogs know and no music of: said, not left as an empty page */}
      {!hidden && top.length === 0 && releases.length === 0 && (
        <Empty icon="note" title="Музыки в каталогах нет" text="Каталоги знают этого исполнителя по имени, но ни треков, ни релизов у них нет. Свои файлы можно загрузить в библиотеку." />
      )}

      <Alike artistRef={artist.ref} />

      </div>

      {menu.shown && (
        <ContextMenu
          at={menu.at}
          head={{ title: shownName, sub: 'Исполнитель', cover: <Cover src={artist.picture_url} size={44} round icon="user" /> }}
          onClose={menu.close}
          entries={[
            { icon: 'wave', label: 'Волна по исполнителю', shortcut: 'R', onSelect: () => void startWave({ artist_ref: identityRef }, 'artist_page') },
            canMap && { icon: 'nodes', label: 'Карта похожих', onSelect: () => navigate(`/map/${enc(artist.ref)}`) },
            'sep',
            { icon: 'download', label: 'Скачать всё', shortcut: 'D', onSelect: () => void downloadAll() },
            followed && { icon: 'x', label: 'Отписаться', onSelect: () => void changeFollow() },
            hasProfiles && { icon: 'external', label: 'Профили и проекты', onSelect: () => setProfiles(true) },
            'sep',
            menuGroup('edit', 'Карточка исполнителя', [
              hasPerm(me, 'edit_metadata') && names.card && { icon: 'user', label: 'Соцсети, проекты и псевдонимы', shortcut: 'F2', dot: !!artistHint(names.card), onSelect: () => setNaming('names') },
              hasPerm(me, 'edit_artwork') && names.card && { icon: 'image', priority: 'cover', label: 'Фото и обложка', onSelect: () => setNaming('looks') },
              names.card && { icon: 'history', label: 'История исполнителя', onSelect: () => navigate(`/history/artist/${names.card!.id}`) },
              'sep',
              { icon: 'copy', priority: 'title', label: 'Скопировать название', onSelect: () => void copyText(shownName) },
              artist.picture_url && { icon: 'image', priority: 'cover', label: 'Скопировать обложку', onSelect: () => void copyImage(menuImage(artist.picture_url)!) },
            ]),
            { icon: 'link', label: 'Скопировать ссылку', shortcut: 'C', onSelect: () => void share() },
            'sep',
            { icon: 'ban', label: hidden ? 'Снова включать исполнителя' : 'Не включать исполнителя', active: hidden, done: hidden, danger: !hidden, onSelect: () => void hide() },
          ]}
        />
      )}
      <ArtistWindow
        open={naming === 'names'}
        card={names.card}
        onChange={(next) => {
          // a profile tied, an artist joined, a project: the Hub has it at once — the page is read again, without a
          // spinner (the old one stays until the new one comes: a catalog's releases are asked anew, some seconds)
          names.set(next);
          res.reload(true);
        }}
        onClose={() => setNaming(null)}
        onProfileDetached={() => {
          names.reload();
          res.reload(true);
        }}
      />
      {naming === 'looks' && names.card && <ArtistLooksWindow artistId={names.card.id} onChanged={() => res.reload()} onClose={() => setNaming(null)} />}
    </div>
  );
}

// A banner scrolls with the page. A portrait stays uncropped when no landscape art is available.
export function ArtistBanner({ name, photo, banner, sub }: {
  name: string; photo?: string | null; banner?: string | null; sub?: string;
}) {
  const [failed, setFailed] = useState<string>();
  const wide = banner && banner !== failed;
  return (
    <div className="@container">
      <div
        data-hero-bleed={wide ? '' : undefined}
        className={cx('hm-artist relative isolate flex items-center gap-5 px-4 pb-4 lg:px-6', wide && 'hm-artist-wide')}
      >
        {wide ? (
          <img
            data-hero-art=""
            src={imageUrl(banner)}
            alt=""
            className="absolute inset-0 -z-20 size-full object-cover object-[center_24%]"
            onError={() => setFailed(banner)}
          />
        ) : <Cover src={photo} alt="" icon="user" round className="hm-portrait" />}
        <div className="min-w-0 flex-1">
          <h2 data-list-title title={name} className="hm-artist-name line-clamp-2 wrap-anywhere">{name}</h2>
          {sub && <div className="mt-1 text-sm text-muted">{sub}</div>}
        </div>
      </div>
    </div>
  );
}

/** «Похожие»: the artists the catalog holds to be like this one, in a row; on a server with a Last.fm key the
 * heading leads to «Карта похожих» around them (`pages/ArtistMapPage`). Nothing where the catalog knows nobody. */
function Alike({ artistRef }: { artistRef: string }) {
  const canMap = !!useSession().me.artist_map;
  const list = useHubQuery({
    queryKey: qk.catalog.similar(artistRef),
    queryFn: (s) => api.tasteSimilar(artistRef, s),
    keep: `alike:${artistRef}`,
  });
  const row = useRememberScrollX(`artist:${artistRef}:alike`);
  if (!list.data?.length) return null;
  return (
    <section aria-label="Похожие" className="pb-4">
      <SectionTitle page right={canMap && (
        <Link to={`/map/${enc(artistRef)}`} className="inline-flex h-8 items-center gap-1.5 rounded-full bg-raised px-3.5 text-[13px] font-normal text-fg transition hover:bg-hover">
          <Icon name="nodes" size={15} />
          На карте
        </Link>
      )}>
        Похожие
      </SectionTitle>
      <div ref={row} className="no-scrollbar flex gap-3 overflow-x-auto px-4 lg:px-6">
        {list.data.map((a) => (
          <ArtistBubble key={a.ref} artist={a} />
        ))}
      </div>
    </section>
  );
}

/** «Дискография»: the releases in a row that scrolls sideways, newest first, by kind; the heading opens the page
 * of all of them with their tracks. Single-catalog namesake clutter (e.g. bloated Deezer profile) folds under a toggle. */
function Discography({ artistRef, artistName, releases }: { artistRef: string; artistName: string; releases: AlbumOut[] }) {
  const [kind, setKind] = useState<Kind>('all');
  const [showSuspect, setShowSuspect] = useState(false);
  const { main, suspect, noisyServices } = useMemo(() => partitionNamesakeClutter(releases, artistName), [releases, artistName]);
  const pool = showSuspect ? releases : main;
  const kinds = KINDS.filter((k) => k.value === 'all' || pool.some((a) => kindOf(a) === k.value));
  const shown = pool.filter((a) => kind === 'all' || kindOf(a) === kind);
  const to = `/artist/${enc(artistRef)}/discography`;
  const noisyLabel = noisyServices.map(serviceName).join(', ');
  return (
    <section aria-label="Дискография" className="pb-4">
      <div className="px-4 lg:px-6">
        <MusicShelf storageKey={'artist:' + artistRef + ':' + kind}
          title={<Link to={to} className="inline-flex min-h-11 items-center gap-2 hover:underline">
            Дискография <span className="text-sm font-normal text-muted">{pool.length}</span><Icon name="chevron" size={16} />
          </Link>}
          filters={kinds.length > 2 && (
            <div className="pb-3">
              <Segmented<Kind> label="Какие релизы" value={kind} onChange={setKind} options={kinds} />
            </div>
          )}>
          {shown.slice(0, IN_ROW).map((a) => (
            <div key={a.ref}>
              <ReleaseCard album={a} showSources />
            </div>
          ))}
          {shown.length > IN_ROW && (
            <Link to={to} className="flex aspect-square flex-col items-center justify-center gap-2 rounded-md bg-fg/5 text-sm font-semibold text-muted hover:bg-fg/10 hover:text-fg">
              <Icon name="chevron" size={22} />
              Ещё {shown.length - IN_ROW}
            </Link>
          )}
        </MusicShelf>
      </div>
      {suspect.length > 0 && (
        <div className="px-4 pt-2 lg:px-6">
          <button
            type="button"
            onClick={() => setShowSuspect((v) => !v)}
            aria-expanded={showSuspect}
            className="text-xs text-muted hover:text-fg hover:underline"
          >
            {showSuspect
              ? `Скрыть возможные релизы тёзок (${suspect.length})`
              : `Скрыто ${suspect.length} ${plural(suspect.length, ['релиз', 'релиза', 'релизов'])} только из ${noisyLabel} (возможно, тёзки) · показать`}
          </button>
        </div>
      )}
    </section>
  );
}
