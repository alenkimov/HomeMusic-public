import { useFavoriteAlbums } from './stars';

export function useAlbumLinks() {
  const favorites = useFavoriteAlbums();
  return favorites.map((t) => {
    const str = (v: unknown, fallback = '') => (typeof v === 'string' && v ? v : fallback);
    const artist = str(t.data?.artist);
    return {
      title: str(t.data?.title, 'Альбом'),
      artist,
      artistTo: artist ? '/artist-named/' + encodeURIComponent(artist) : null,
      cover: str(t.data?.cover_url),
      refId: t.ref ?? null,
      ndId: t.ndId ?? null,
      to: t.ref ? '/album/' + encodeURIComponent(t.ref) : '/lib/album/' + encodeURIComponent(t.ndId ?? ''),
    };
  });
}
