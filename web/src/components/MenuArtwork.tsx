import { api } from '../api/client';
import { useAsync } from '../lib/hooks';
import { Cover } from './ui';

interface ArtworkAddress {
  refId?: string | number | null;
  ndId?: string | null;
}

export function ArtistMenuPhoto({ refId, ndId }: ArtworkAddress) {
  const photo = useAsync(async (signal) => {
    if (refId != null) return (await api.catalogArtistPhoto(String(refId), signal)).url;
    if (ndId) return (await api.ndArtist(ndId, signal)).artist.cover_url;
  }, [refId, ndId]);
  return <Cover src={photo.data} size={22} round icon="user" />;
}

export function AlbumMenuCover({ refId, ndId }: ArtworkAddress) {
  const artwork = useAsync(async (signal) => {
    if (refId != null) return (await api.albumArtwork(String(refId), signal)).url;
    if (ndId) return (await api.ndAlbum(ndId, signal)).cover_url;
  }, [refId, ndId]);
  return <Cover src={artwork.data} size={22} icon="disc" />;
}
