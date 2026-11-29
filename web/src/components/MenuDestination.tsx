import { api } from '../api/client';
import { useAsync } from '../lib/hooks';
import { MenuDetailBadge } from './ContextMenu';
import { Cover } from './ui';

interface ArtworkAddress {
  refId?: string | number | null;
  ndId?: string | null;
}

export function useMenuDestination(
  kind: 'artist' | 'album', { refId, ndId }: ArtworkAddress, fallback?: string | null, visible = true,
) {
  const artist = kind === 'artist';
  const key = JSON.stringify([kind, refId, ndId]);
  const destination = useAsync(async (signal) => {
    if (refId != null) {
      const details = await (artist ? api.catalogArtistPhoto(String(refId), signal) : api.albumArtwork(String(refId), signal));
      return { key, ...details };
    }
    if (!ndId) return;
    if (artist) {
      const { artist } = await api.ndArtist(ndId, signal);
      return { key, name: artist.name, url: artist.cover_url };
    }
    const album = await api.ndAlbum(ndId, signal);
    return { key, name: album.title, url: album.cover_url };
  }, [key], visible && (refId != null || !!ndId));
  const current = destination.data?.key === key ? destination.data : undefined;
  const name = current?.name || fallback;
  return {
    glyph: <Cover src={current?.url} size={22} round={artist} icon={artist ? 'user' : 'disc'} />,
    detail: <MenuDetailBadge text={name} title={name ?? undefined} />,
  };
}
