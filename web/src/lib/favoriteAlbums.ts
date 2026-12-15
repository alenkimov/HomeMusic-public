import { useFavoriteAlbums } from './stars';

export function useAlbumLinks() {
  const favorites = useFavoriteAlbums();
  return favorites.map((t) => {
    const str = (v: unknown, fallback = '') => (typeof v === 'string' && v ? v : fallback);
    return {
      title: str(t.data?.title, 'Альбом'),
      artist: str(t.data?.artist),
      cover: str(t.data?.cover_url),
      to: t.ref ? '/album/' + encodeURIComponent(t.ref) : '/lib/album/' + encodeURIComponent(t.ndId ?? ''),
    };
  });
}
