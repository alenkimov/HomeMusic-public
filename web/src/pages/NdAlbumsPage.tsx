import { useMemo, useState } from 'react';
import { api } from '../api/client';
import type { NdAlbumOut } from '../api/types';
import { AlbumCard } from '../components/Album';
import { NdAlbumMenu } from '../components/EntityMenus';
import { Icon } from '../components/Icon';
import { ListBar } from '../components/ListBar';
import { useSearchField } from '../components/ListSearch';
import { Button, Empty, ErrorState, cx } from '../components/ui';
import { AlbumGridSkeleton, cascadeProps, useCascadeOnce } from '../components/Skeletons';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, enc } from '../lib/router';
import { attempt } from '../lib/ui';

export function NdAlbumCard({ album, showArtist = true }: { album: NdAlbumOut; showArtist?: boolean }) {
  return (
    <AlbumCard
      album={{ title: album.title, to: `/lib/album/${enc(album.id)}`, cover: album.cover_url, artist: album.artist, year: album.year }}
      showArtist={showArtist}
      menu={(at, onClose) => <NdAlbumMenu album={album} at={at} onClose={onClose} />}
    />
  );
}

/** «Все альбомы» of the library, by name, a page at a time. */
export function NdAlbumsPage() {
  const [pages, setPages] = useState<NdAlbumOut[][]>([]);
  const first = useHubQuery({
    queryKey: qk.library.ndAlbums(),
    queryFn: (s) => api.ndAlbums('alphabeticalByName', 0, 60, s),
  });
  const [busy, setBusy] = useState(false);
  const sf = useSearchField('Название альбома или исполнитель', '/lib/albums');
  const all = useMemo(() => [...(first.data ?? []), ...pages.flat()], [first.data, pages]);
  const needle = sf.q.trim().toLocaleLowerCase('ru');
  const shown = useMemo(
    () => (needle ? all.filter((a) => a.title.toLocaleLowerCase('ru').includes(needle) || a.artist.toLocaleLowerCase('ru').includes(needle)) : all),
    [all, needle],
  );
  const cascade = useCascadeOnce(shown.length > 0);
  const done = (first.data?.length ?? 0) < 60 || (pages.length > 0 && pages[pages.length - 1].length < 60);
  const more = async () => {
    setBusy(true);
    const next = await attempt(() => api.ndAlbums('alphabeticalByName', all.length, 60));
    setBusy(false);
    if (next) setPages((p) => [...p, next]);
  };
  return (
    <div>
      <ListBar
        plain
        title="Все альбомы"
        back="/library"
        search={{
          found: null,
          open: sf.open,
          alone: sf.alone,
          show: sf.show,
          close: sf.close,
          field: sf.field(needle ? shown.length : null),
        }}
      />
      {!sf.alone && (
        <Link to="/liked/albums" className="mx-4 mb-3 inline-flex min-h-11 items-center gap-2 text-sm hover:underline">
          <Icon name="heart" filled size={17} className="text-accent" />Любимые альбомы
        </Link>
      )}
      {first.loading ? (
        <AlbumGridSkeleton />
      ) : first.error ? (
        <ErrorState text={first.error} onRetry={() => first.reload()} />
      ) : needle && !shown.length ? (
        <Empty icon="disc" title="Ничего не нашлось" />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-4 px-4 pb-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
            {shown.map((a, i) => {
              const cp = cascadeProps(i, cascade);
              return (
                <div key={a.id} className={cp.className} style={cp.style}>
                  <NdAlbumCard album={a} />
                </div>
              );
            })}
          </div>
          {!done && !needle && (
            <div className={cx('px-4 pb-6')}>
              <Button block onClick={more} busy={busy}>
                Показать ещё
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
