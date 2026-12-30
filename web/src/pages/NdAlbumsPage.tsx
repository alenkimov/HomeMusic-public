import { useState } from 'react';
import { api } from '../api/client';
import type { NdAlbumOut } from '../api/types';
import { AlbumCard } from '../components/Album';
import { NdAlbumMenu } from '../components/EntityMenus';
import { Icon } from '../components/Icon';
import { Button, ErrorState, PageHeader, cx } from '../components/ui';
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
  const all = [...(first.data ?? []), ...pages.flat()];
  const cascade = useCascadeOnce(all.length > 0);
  const done = (first.data?.length ?? 0) < 60 || (pages.length > 0 && pages[pages.length - 1].length < 60);
  const more = async () => {
    setBusy(true);
    const next = await attempt(() => api.ndAlbums('alphabeticalByName', all.length, 60));
    setBusy(false);
    if (next) setPages((p) => [...p, next]);
  };
  return (
    <div>
      <PageHeader title="Все альбомы" back="/library" />
      <Link to="/liked/albums" className="mx-4 mb-3 inline-flex min-h-11 items-center gap-2 text-sm hover:underline"><Icon name="heart" filled size={17} className="text-accent" />Любимые альбомы</Link>
      {first.loading ? (
        <AlbumGridSkeleton />
      ) : first.error ? (
        <ErrorState text={first.error} onRetry={() => first.reload()} />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-4 px-4 pb-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
            {all.map((a, i) => {
              const cp = cascadeProps(i, cascade);
              return (
                <div key={a.id} className={cp.className} style={cp.style}>
                  <NdAlbumCard album={a} />
                </div>
              );
            })}
          </div>
          {!done && (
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
