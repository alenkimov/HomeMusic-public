import { CreatePlaylist, EditPins, LibraryList } from '../components/LibraryList';
import { useState, type FormEvent } from 'react';
import { api } from '../api/client';
import { Icon } from '../components/Icon';
import { ServiceIcon } from '../components/ServiceBadge';
import { Button, IconButton, ErrorState, PageHeader, SkeletonRows } from '../components/ui';
import { useHubEvent } from '../lib/events';
import { useCoalesced } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { navigate } from '../lib/router';
import { attempt } from '../lib/ui';
import { spotifyURL } from '../lib/spotify';

export function PlaylistsPage() {
  const [editing, setEditing] = useState(false);
  const [importing, setImporting] = useState(false);
  const res = useHubQuery({ queryKey: qk.library.playlists(), queryFn: (s) => api.playlists(s), keep: 'playlists' });
  // made, changed or deleted anywhere: the Hub says so
  const later = useCoalesced(() => res.reload(true));
  useHubEvent('library', later);
  useHubEvent('reconnect', () => res.reload(true));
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
      <PageHeader title="Плейлисты" back="/library" />
      <div className="flex items-center gap-1 px-4 text-muted">
        <CreatePlaylist />
        <IconButton icon="link" label="Импортировать по ссылке" aria-pressed={importing} onClick={() => setImporting(!importing)} />
        <EditPins editing={editing} toggle={() => setEditing(!editing)} />
      </div>
      {importing && <form onSubmit={copy} className="flex items-center gap-2 px-4 pb-3">
        {link.trim() ? <ServiceIcon service={spotifyURL(link) ? 'spotify' : 'yandex'} size={20} /> : <Icon name="link" size={20} />}
        <input className="input min-w-0 flex-1" inputMode="url" placeholder="Ссылка на плейлист Яндекс Музыки или Spotify" aria-label="Ссылка на плейлист" value={link} onChange={(e) => setLink(e.target.value)} />
        <Button type="submit" icon="transfer" busy={copying} disabled={!link.trim()}>
          Скопировать
        </Button>
      </form>}
      {res.loading && !res.data ? <SkeletonRows /> : res.error && !res.data ?
        <ErrorState text={res.error} onRetry={() => res.reload()} /> :
        <div className="px-2 lg:px-4"><LibraryList kind="playlist" lists={res.data} editing={editing} /></div>}
    </div>
  );
}
