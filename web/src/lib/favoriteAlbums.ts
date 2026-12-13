import { useFavoriteAlbums } from './stars';

export function useAlbumLinks() {
  const favorites = useFavoriteAlbums();
  return favorites.map((t) => {
    return {
      title: String(t.data?.title || 'Альбом'),
      artist: String(t.data?.artist || ''),
      cover: String(t.data?.cover_url || ''),
      to: t.ref ? '/album/' + encodeURIComponent(t.ref) : '/lib/album/' + encodeURIComponent(t.ndId ?? ''),
    };
  });
}
