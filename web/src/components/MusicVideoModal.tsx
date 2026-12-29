import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { api } from '../api/client';
import type { MusicVideoOut } from '../api/types';
import { useBackDismiss } from '../lib/backDismiss';
import { useDesktop } from '../lib/desktop';
import { useKeptImage } from '../lib/deviceFiles';
import {
  VIDEO_FRESH_MS,
  isEnrichmentTimestampFresh,
  rememberMusicVideo,
  useCachedEnrichment,
  useEnrichmentHydrated,
} from '../lib/enrichmentStore';
import { fmtDuration } from '../lib/format';
import { pause } from '../lib/listenControls';
import {
  closeMusicVideo,
  isValidYoutubeId,
  launchYoutubeVideoApp,
  openExternalUrl,
  resolveYoutubeEmbedUrl,
  useMusicVideoTarget,
  videoThumbnailCandidates,
  youtubeSearchUrl,
  type MusicVideoTarget,
} from '../lib/musicVideo';
import { isNativeIos } from '../lib/nativeIos';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import { Icon } from './Icon';
import { ServiceBadge } from './ServiceBadge';
import { Button, Spinner } from './ui';

export { youtubeSearchUrl };

export function isPointerOutsideRect(
  clientX: number,
  clientY: number,
  rect: { left: number; right: number; top: number; bottom: number },
): boolean {
  return clientX < rect.left || clientX > rect.right || clientY < rect.top || clientY > rect.bottom;
}

function MusicVideoStage({
  target,
  videoInfo,
  infoLoading,
  infoError,
  desktop,
  online,
  onClose,
}: {
  target: MusicVideoTarget;
  videoInfo: MusicVideoOut | undefined;
  infoLoading: boolean;
  infoError: string | undefined;
  desktop: boolean;
  online: boolean;
  onClose: () => void;
}) {
  const youtubeId = videoInfo?.found && isValidYoutubeId(videoInfo.youtube_id) ? videoInfo.youtube_id : null;
  const keptThumb = useKeptImage(videoInfo?.thumbnail_url ?? null);
  const baseThumbs = videoThumbnailCandidates(videoInfo, online);
  const thumbCandidates =
    keptThumb && keptThumb !== videoInfo?.thumbnail_url
      ? [keptThumb, ...baseThumbs.filter((u) => u !== keptThumb)]
      : baseThumbs;
  const thumbScope = `${youtubeId ?? ''}:${online ? 1 : 0}:${thumbCandidates.join('|')}`;
  const [failedThumbState, setFailedThumbState] = useState<{ scope: string; urls: readonly string[] } | null>(null);
  const failedThumbs = failedThumbState?.scope === thumbScope ? failedThumbState.urls : [];
  const activeThumb = thumbCandidates.find((u) => !failedThumbs.includes(u)) ?? null;
  const fallbackSearchUrl = youtubeSearchUrl(target.artist, target.title);
  const [iframeLoaded, setIframeLoaded] = useState(false);
  const [isSlow, setIsSlow] = useState(false);

  useEffect(() => {
    if (!desktop || !youtubeId || iframeLoaded) return;
    const timer = setTimeout(() => setIsSlow(true), 7000);
    return () => clearTimeout(timer);
  }, [desktop, youtubeId, iframeLoaded]);

  if (infoLoading) {
    return (
      <div className="flex aspect-video w-full flex-col items-center justify-center gap-3 bg-black/90 text-sm text-muted">
        <Spinner size={24} />
        <span>Ищем официальный клип…</span>
      </div>
    );
  }

  if (infoError || !videoInfo?.found || !youtubeId) {
    return (
      <div className="flex aspect-video w-full flex-col items-center justify-center gap-3 bg-black/90 px-6 text-center">
        <p className="text-sm text-muted">
          {infoError || `Официальный клип для «${target.title}» не найден`}
        </p>
        <Button variant="secondary" small icon="external" onClick={() => openExternalUrl(fallbackSearchUrl)}>
          Найти на YouTube
        </Button>
      </div>
    );
  }

  if (desktop) {
    const embedUrl = resolveYoutubeEmbedUrl(youtubeId, videoInfo.embed_url);
    return (
      <div className="relative aspect-video w-full overflow-hidden bg-black">
        <iframe
          key={youtubeId}
          src={embedUrl}
          title={videoInfo.title || target.title}
          allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
          referrerPolicy="strict-origin-when-cross-origin"
          allowFullScreen
          onLoad={() => setIframeLoaded(true)}
          className="h-full w-full border-0 bg-black"
        />
        {!iframeLoaded && (
          <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center gap-3 bg-black/60 px-6 text-center">
            {activeThumb && (
              <img
                key={activeThumb}
                src={activeThumb}
                alt=""
                referrerPolicy="no-referrer"
                onError={() => setFailedThumbState({ scope: thumbScope, urls: [...failedThumbs, activeThumb] })}
                className="absolute inset-0 h-full w-full object-cover opacity-45"
              />
            )}
            {isSlow ? (
              <div className="pointer-events-auto relative z-10 flex flex-col items-center gap-3 rounded-2xl bg-black/85 px-4 py-3 shadow-lg">
                <Spinner size={24} className="text-fg" />
                <p className="text-sm font-medium text-fg">Клип долго загружается с YouTube</p>
                <Button
                  variant="primary"
                  small
                  icon="external"
                  onClick={() => launchYoutubeVideoApp(videoInfo, target)}
                >
                  Открыть на YouTube
                </Button>
              </div>
            ) : (
              <div className="relative z-10 flex flex-col items-center gap-3">
                <Spinner size={24} className="text-fg" />
              </div>
            )}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="relative aspect-video w-full overflow-hidden bg-black">
      {activeThumb && (
        <img
          key={activeThumb}
          src={activeThumb}
          alt=""
          referrerPolicy="no-referrer"
          onError={() => setFailedThumbState({ scope: thumbScope, urls: [...failedThumbs, activeThumb] })}
          className="h-full w-full object-cover opacity-65"
        />
      )}
      <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 px-6 text-center">
        <Button
          variant="primary"
          icon="external"
          onClick={() => {
            launchYoutubeVideoApp(videoInfo, target);
            onClose();
          }}
        >
          Открыть в YouTube
        </Button>
      </div>
    </div>
  );
}

function ActiveMusicVideoModal({ target }: { target: MusicVideoTarget }) {
  const headingId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const desktop = useDesktop();
  const nativeIos = isNativeIos();
  const online = useHubReachable();
  const enrichmentHydrated = useEnrichmentHydrated();

  useBackDismiss(true, () => dialogRef.current?.close());

  useEffect(() => {
    pause();
  }, []);

  const cached = useCachedEnrichment({
    trackId: target.track_id ?? null,
    songId: target.nd_song_id ?? null,
    ref: target.ref ?? null,
    artist: target.artist,
    title: target.title,
  });
  const cachedVideo = cached?.video ?? undefined;
  const freshVideo = cachedVideo !== undefined && isEnrichmentTimestampFresh(cached?.videoAt, VIDEO_FRESH_MS);

  const infoQuery = useHubQuery({
    queryKey: qk.system.musicVideo(`${target.track_id ?? ''}:${target.nd_song_id ?? ''}:${target.ref ?? ''}:${target.artist}:${target.title}`),
    queryFn: (signal) =>
      api.musicVideoInfo(
        {
          track_id: target.track_id ?? null,
          nd_song_id: target.nd_song_id ?? null,
          ref: target.ref ?? null,
          artist: target.artist,
          title: target.title,
          duration_s: target.duration_s ?? null,
        },
        signal,
      ),
    enabled: enrichmentHydrated && online && !target.preloaded && !freshVideo,
  });

  useEffect(() => {
    if (!infoQuery.data) return;
    rememberMusicVideo(
      {
        trackId: target.track_id ?? null,
        songId: target.nd_song_id ?? null,
        ref: target.ref ?? null,
        artist: target.artist,
        title: target.title,
      },
      infoQuery.data,
      { cacheThumb: true },
    );
  }, [infoQuery.data, target.track_id, target.nd_song_id, target.ref, target.artist, target.title]);

  const videoInfo = target.preloaded ?? infoQuery.data ?? cachedVideo;

  useEffect(() => {
    if (!desktop && nativeIos && videoInfo?.found && isValidYoutubeId(videoInfo.youtube_id)) {
      launchYoutubeVideoApp(videoInfo, target);
      closeMusicVideo();
    }
  }, [desktop, nativeIos, videoInfo, target]);

  useLayoutEffect(() => {
    if (!desktop && nativeIos && videoInfo?.found && isValidYoutubeId(videoInfo.youtube_id)) return;
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, [desktop, nativeIos, videoInfo]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog || 'closedBy' in HTMLDialogElement.prototype) return;
    let pressedOutside = false;
    const onDown = (e: PointerEvent) => {
      pressedOutside = isPointerOutsideRect(e.clientX, e.clientY, dialog.getBoundingClientRect());
    };
    const onUp = (e: PointerEvent) => {
      if (pressedOutside && isPointerOutsideRect(e.clientX, e.clientY, dialog.getBoundingClientRect())) {
        dialog.close();
      }
      pressedOutside = false;
    };
    dialog.addEventListener('pointerdown', onDown);
    dialog.addEventListener('pointerup', onUp);
    return () => {
      dialog.removeEventListener('pointerdown', onDown);
      dialog.removeEventListener('pointerup', onUp);
    };
  }, []);

  const duration = fmtDuration(videoInfo?.duration_s ?? target.duration_s);
  const channel = videoInfo?.channel || target.artist;

  return (
    <dialog
      ref={dialogRef}
      {...({ closedby: 'any' } as Record<string, string>)}
      aria-labelledby={headingId}
      onClose={closeMusicVideo}
      className="m-auto max-h-[92dvh] w-[min(94vw,56rem)] overflow-hidden rounded-2xl border border-line bg-surface p-0 text-fg shadow-2xl"
    >
      <div className="flex max-h-[92dvh] flex-col">
        <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
          <div className="min-w-0 flex-1">
            <h1 id={headingId} className="truncate text-base font-bold">
              {videoInfo?.title || target.title}
            </h1>
            <div className="mt-0.5 truncate text-xs text-muted">
              {channel}
              {channel && duration ? ' · ' : ''}
              {duration && <span className="tabular-nums">{duration}</span>}
            </div>
          </div>
          <button
            type="button"
            aria-label="Закрыть клип"
            onClick={() => dialogRef.current?.close()}
            className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-muted transition-colors hover:bg-fg/10 hover:text-fg"
          >
            <Icon name="x" size={20} />
          </button>
        </header>

        <MusicVideoStage
          key={videoInfo?.youtube_id ?? 'pending'}
          target={target}
          videoInfo={videoInfo}
          infoLoading={!videoInfo && infoQuery.loading}
          infoError={!videoInfo ? infoQuery.error : undefined}
          desktop={desktop}
          online={online}
          onClose={() => dialogRef.current?.close()}
        />

        <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-4 py-2.5">
          <button
            type="button"
            onClick={() => launchYoutubeVideoApp(videoInfo ?? { found: false }, target)}
            className="min-w-0 truncate text-left text-xs text-muted transition-colors hover:text-fg hover:underline"
          >
            Официальный клип · YouTube
          </button>
          <button
            type="button"
            onClick={() => launchYoutubeVideoApp(videoInfo ?? { found: false }, target)}
            className="inline-flex min-h-9 shrink-0 items-center gap-1.5 rounded-full bg-raised px-3.5 py-1.5 text-xs font-medium text-fg transition-colors hover:bg-hover"
          >
            <ServiceBadge service="youtube" label="Открыть на YouTube" size={15} />
            <Icon name="external" size={13} className="text-muted" />
          </button>
        </footer>
      </div>
    </dialog>
  );
}

export function MusicVideoModal() {
  const target = useMusicVideoTarget();
  if (!target) return null;
  const key = `${target.track_id ?? ''}:${target.nd_song_id ?? ''}:${target.ref ?? ''}:${target.artist}:${target.title}`;
  return <ActiveMusicVideoModal key={key} target={target} />;
}
