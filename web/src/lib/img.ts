/** The image CDNs of the catalogs and the services whose pictures the Hub gets and keeps (`hub/app/covers.py`,
 * `ALLOWED` — the same list). */
const PROXIED = [
  'scdn.co',
  'spotifycdn.com',
  'dzcdn.net',
  'avatars.yandex.net',
  'avatars.mds.yandex.net',
  'music-avatars.music.yandex.net',
  'userapi.com',
  'ytimg.com',
  'img.youtube.com',
  'sndcdn.com',
  'lastfm.freetls.fastly.net',
  'mzstatic.com',
  'coverartarchive.org',
  'archive.org',
];

function proxied(src: string): boolean {
  if (!src.startsWith('https://')) return false;
  try {
    const host = new URL(src).hostname.toLowerCase();
    return PROXIED.some((d) => host === d || host.endsWith(`.${d}`));
  } catch {
    return false;
  }
}

/** Route `ytimg.com` video thumbnails through `img.youtube.com` where ISP blocks do not apply. */
export function rewriteYoutubeImageUrl(src: string): string {
  if (!src.startsWith('https://')) return src;
  try {
    const url = new URL(src);
    const host = url.hostname.toLowerCase();
    if (
      (host === 'ytimg.com' || host.endsWith('.ytimg.com')) &&
      (url.pathname.startsWith('/vi/') || url.pathname.startsWith('/vi_webp/'))
    ) {
      url.hostname = 'img.youtube.com';
      return url.toString();
    }
    return src;
  } catch {
    return src;
  }
}

/** Direct device-side fallback CDN URL when the Hub cover proxy fails or the Hub is unreachable. */
export function directImageFallback(rawSrc: string | null | undefined): string | null {
  if (!rawSrc || !rawSrc.startsWith('https://')) return null;
  return rewriteYoutubeImageUrl(rawSrc);
}

/** The address a picture is asked at: a catalog's picture through the Hub (`/api/covers`), which asks its CDN once
 * and keeps it — a device needs no way to the CDN of its own (some networks don't reach Spotify's), and the service
 * worker keeps it for when there is no network. The Hub's own pictures and the rest as they are. */
export function imageUrl<T extends string | null | undefined>(src: T): T | string {
  return src && proxied(src) ? `/api/covers?url=${encodeURIComponent(src)}` : src;
}

/** Sets or replaces the `?size=` query parameter on a Hub cover URL without duplicating it. */
export function withCoverSize(url: string | null | undefined, size: number): string | undefined {
  if (!url) return undefined;
  if (/([?&])size=\d+/.test(url)) return url.replace(/([?&])size=\d+/, `$1size=${size}`);
  return `${url}${url.includes('?') ? '&' : '?'}size=${size}`;
}
