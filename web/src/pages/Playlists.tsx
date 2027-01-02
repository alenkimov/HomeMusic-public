import { CreatePlaylist, LibraryList } from '../components/LibraryList';
import { useMemo, useState, type FormEvent } from 'react';
import { api } from '../api/client';
import { Icon } from '../components/Icon';
import { ListBar } from '../components/ListBar';
import { useSearchField } from '../components/ListSearch';
import { ServiceIcon } from '../components/ServiceBadge';
import { Button, Empty, ErrorState, IconButton, SkeletonRows } from '../components/ui';
import { usePlaylistIndex } from '../lib/playlistQueries';
import { navigate } from '../lib/router';
import { attempt } from '../lib/ui';
import { spotifyURL } from '../lib/spotify';

export function PlaylistsPage() {
  const [importing, setImporting] = useState(false);
  const res = usePlaylistIndex();
  const sf = useSearchField('Найти плейлист', '/playlists');
  const needle = sf.q.trim().toLocaleLowerCase('ru');
  const filtered = useMemo(
    () => (needle ? (res.data ?? []).filter((p) => p.name.toLocaleLowerCase('ru').includes(needle)) : res.data),
    [res.data, needle],
  );
  const showLiked = !needle || 'любимое'.includes(needle);
  // a playlist of another service copied by its link: a transfer of that one playlist, opened at its preview
  const [link, setLink] = useState('');
  const [copying, setCopying] = useState(false);
  const copy = async (e: FormEvent) => {
    e.preventDefault();
    if (!link.trim()) return;
    setCopying(true);
    const imp = await attempt(() => api.createImport({ source: spotifyURL(link) ? 'spotify' : 'yandex', method: 'link', url: link.trim() }));
    setCopying(false);
    if (imp) navigate(`/import/${imp.id}`);
  };

  return (
    <div>
      <ListBar
        plain
        title="Плейлисты"
        back="/library"
        extra={
          <>
            <CreatePlaylist />
            <IconButton icon="link" label="Импортировать по ссылке" aria-pressed={importing} onClick={() => setImporting(!importing)} />
          </>
        }
        search={{
          found: null,
          open: sf.open,
          alone: sf.alone,
          show: sf.show,
          close: sf.close,
          field: sf.field(needle ? (filtered?.length ?? 0) + (showLiked ? 1 : 0) : null),
        }}
      />
      {importing && <form onSubmit={copy} className="flex items-center gap-2 px-4 pb-3 pt-2">
        {link.trim() ? <ServiceIcon service={spotifyURL(link) ? 'spotify' : 'yandex'} size={20} /> : <Icon name="link" size={20} />}
        <input className="input min-w-0 flex-1" inputMode="url" placeholder="Ссылка на плейлист Яндекс Музыки или Spotify" aria-label="Ссылка на плейлист" value={link} onChange={(e) => setLink(e.target.value)} />
        <Button type="submit" icon="transfer" busy={copying} disabled={!link.trim()}>
          Скопировать
        </Button>
      </form>}
      {res.loading && !res.data ? <SkeletonRows /> : res.error && !res.data ?
        <ErrorState text={res.error} onRetry={() => res.reload()} /> :
        needle && !filtered?.length && !showLiked ? (
          <Empty icon="playlist" title="Ничего не нашлось" />
        ) : (
          <div className="px-2 lg:px-4"><LibraryList kind="playlist" lists={filtered} hideLiked={!showLiked} /></div>
        )}
    </div>
  );
}
