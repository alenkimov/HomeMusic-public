import { useSyncExternalStore } from 'react';
import type { MusicVideoOut } from '../api/types';
import { isDesktop } from './desktop';
import { pause } from './listenControls';
import { isNativeIos, postIosCommand } from './nativeIos';
import { isNativeWindows, postWindowsCommand } from './nativeWindows';

export interface MusicVideoTarget {
  track_id?: number | null;
  nd_song_id?: string | null;
  ref?: string | null;
  title: string;
  artist: string;
  duration_s?: number | null;
  preloaded?: MusicVideoOut | null;
}

const YOUTUBE_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const YOUTUBE_APP_URL_RE = /^youtube:\/\/(?:www\.youtube\.com\/watch\?v=|watch\?v=)[A-Za-z0-9_-]{11}(?:&[A-Za-z0-9_=&%-]*)?$/;

export function isValidYoutubeId(id: string | null | undefined): id is string {
  return !!id && YOUTUBE_ID_RE.test(id);
}

export function youtubeSearchUrl(artist: string, title: string): string {
  const query = `${artist} ${title} official music video`.trim();
  return `https://www.youtube.com/results?search_query=${encodeURIComponent(query)}`;
}

export function videoThumbnailCandidates(
  videoInfo: Pick<MusicVideoOut, 'found' | 'thumbnail_url' | 'direct_thumbnail_url'> | undefined,
  _online: boolean,
): string[] {
  if (!videoInfo?.found) return [];
  const out: string[] = [];
  if (videoInfo.thumbnail_url) out.push(videoInfo.thumbnail_url);
  if (videoInfo.direct_thumbnail_url && videoInfo.direct_thumbnail_url !== videoInfo.thumbnail_url) {
    out.push(videoInfo.direct_thumbnail_url);
  }
  return out;
}

export function isSafeHttpUrl(url: string | null | undefined): boolean {
  if (!url) return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:';
  } catch {
    return false;
  }
}

export function isSafeYoutubeAppUrl(url: string | null | undefined): boolean {
  return !!url && YOUTUBE_APP_URL_RE.test(url);
}

export function isSafeYoutubeEmbedUrl(url: string | null | undefined): boolean {
  if (!url) return false;
  try {
    const parsed = new URL(url);
    const host = parsed.hostname.toLowerCase();
    return (
      parsed.protocol === 'https:' &&
      !parsed.port &&
      !parsed.username &&
      !parsed.password &&
      (host === 'www.youtube-nocookie.com' || host === 'www.youtube.com') &&
      parsed.pathname.startsWith('/embed/')
    );
  } catch {
    return false;
  }
}

export function resolveYoutubeEmbedUrl(youtubeId: string, rawEmbedUrl?: string | null): string {
  const safeRaw = isSafeYoutubeEmbedUrl(rawEmbedUrl) && rawEmbedUrl ? new URL(rawEmbedUrl) : null;
  let validId: string | null = isValidYoutubeId(youtubeId) ? youtubeId : null;
  if (!validId && safeRaw) {
    const segment = safeRaw.pathname.slice('/embed/'.length).split('/')[0] ?? '';
    if (isValidYoutubeId(segment)) validId = segment;
  }
  if (!validId) return 'about:blank';

  const out = new URL(`https://www.youtube.com/embed/${validId}`);
  out.searchParams.set('autoplay', '1');
  out.searchParams.set('playsinline', '1');
  out.searchParams.set('rel', '0');
  const startVal = safeRaw?.searchParams.get('start');
  if (startVal && /^\d+$/.test(startVal)) {
    out.searchParams.set('start', startVal);
  }
  if (typeof window !== 'undefined' && typeof window.location?.origin === 'string' && /^https?:\/\//i.test(window.location.origin)) {
    out.searchParams.set('origin', window.location.origin);
  }
  return out.toString();
}

export function openExternalUrl(url: string, fallbackUrl?: string): void {
  if (isSafeYoutubeAppUrl(url) && isNativeIos()) {
    const safeFb = isSafeHttpUrl(fallbackUrl) ? fallbackUrl : undefined;
    postIosCommand('openExternal', safeFb ? { url, fallbackUrl: safeFb } : { url });
    return;
  }
  if (!isSafeHttpUrl(url)) return;
  if (isNativeWindows()) {
    postWindowsCommand('openExternal', { url });
    return;
  }
  if (!postIosCommand('openExternal', { url }) && typeof window !== 'undefined') {
    window.open(url, '_blank', 'noopener,noreferrer');
  }
}

export function launchYoutubeVideoApp(
  videoInfo: Partial<MusicVideoOut>,
  fallback?: { artist: string; title: string },
): void {
  pause();
  const validId = isValidYoutubeId(videoInfo.youtube_id) ? videoInfo.youtube_id : null;
  const webUrl =
    (isSafeHttpUrl(videoInfo.youtube_url) ? videoInfo.youtube_url : null) ??
    (validId
      ? `https://www.youtube.com/watch?v=${validId}`
      : fallback
        ? youtubeSearchUrl(fallback.artist, fallback.title)
        : null);
  const candidateAppUrl =
    videoInfo.app_url ??
    (validId ? `youtube://www.youtube.com/watch?v=${validId}` : null);
  const appUrl = isSafeYoutubeAppUrl(candidateAppUrl) ? candidateAppUrl : null;
  if (isNativeIos() && appUrl && webUrl) {
    openExternalUrl(appUrl, webUrl);
    return;
  }
  if (webUrl) {
    openExternalUrl(webUrl);
  }
}

let current: MusicVideoTarget | null = null;
const listeners = new Set<() => void>();

function emit() {
  for (const fn of listeners) fn();
}

export function openMusicVideo(target: MusicVideoTarget): void {
  if (!isDesktop() && target.preloaded?.found && isValidYoutubeId(target.preloaded.youtube_id)) {
    launchYoutubeVideoApp(target.preloaded, target);
    return;
  }
  current = target;
  emit();
}

export function closeMusicVideo(): void {
  if (!current) return;
  current = null;
  emit();
}

export function useMusicVideoTarget(): MusicVideoTarget | null {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => current,
    () => current,
  );
}
