import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { api, errorMessage, isAbort } from '../api/client';
import type { MusicVideoOut } from '../api/types';
import { useBackDismiss } from '../lib/backDismiss';
import { fmtDuration } from '../lib/format';
import { pause } from '../lib/listen';
import { closeMusicVideo, openExternalUrl, useMusicVideoTarget, type MusicVideoTarget } from '../lib/musicVideo';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Icon } from './Icon';
import { ServiceBadge } from './ServiceBadge';
import { Button, Spinner } from './ui';

export function youtubeSearchUrl(artist: string, title: string): string {
  const query = `${artist} ${title} official music video`.trim();
  return `https://www.youtube.com/results?search_query=${encodeURIComponent(query)}`;
}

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
}: {
  target: MusicVideoTarget;
  videoInfo: MusicVideoOut | undefined;
  infoLoading: boolean;
  infoError: string | undefined;
}) {
  const youtubeId = videoInfo?.found ? videoInfo.youtube_id : null;
  const readyUrl = videoInfo?.ready && videoInfo.stream_url ? videoInfo.stream_url : null;
  const [prepared, setPrepared] = useState<{ youtubeId: string; streamUrl: string } | null>(null);
  const [prepareError, setPrepareError] = useState<{ youtubeId: string; message: string } | null>(null);
  const [playbackFailedFor, setPlaybackFailedFor] = useState<string | null>(null);

  useEffect(() => {
    if (!youtubeId || readyUrl) return;
    const ctrl = new AbortController();
    api
      .prepareMusicVideo(youtubeId, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) {
          setPrepareError(null);
          setPrepared({ youtubeId, streamUrl: res.stream_url });
        }
      })
      .catch((err) => {
        if (!ctrl.signal.aborted && !isAbort(err)) {
          setPrepareError({ youtubeId, message: errorMessage(err) });
        }
      });
    return () => ctrl.abort();
  }, [youtubeId, readyUrl]);

  const activeStreamUrl = readyUrl ?? (prepared?.youtubeId === youtubeId ? prepared.streamUrl : null);
  const activePrepareError = prepareError?.youtubeId === youtubeId ? prepareError.message : null;
  const stageError =
    activePrepareError ?? (playbackFailedFor === youtubeId ? 'Не удалось воспроизвести клип во встроенном плеере' : null);
  const fallbackSearchUrl = youtubeSearchUrl(target.artist, target.title);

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

  if (activeStreamUrl && playbackFailedFor !== youtubeId) {
    return (
      <video
        key={youtubeId}
        src={activeStreamUrl}
        poster={videoInfo.thumbnail_url ?? undefined}
        controls
        autoPlay
        playsInline
        onError={() => setPlaybackFailedFor(youtubeId)}
        className="aspect-video w-full bg-black object-contain"
      />
    );
  }

  return (
    <div className="relative aspect-video w-full overflow-hidden bg-black">
      {videoInfo.thumbnail_url && (
        <img src={videoInfo.thumbnail_url} alt="" className="h-full w-full object-cover opacity-55" />
      )}
      <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 px-6 text-center">
        {stageError ? (
          <>
            <p className="max-w-md rounded-xl bg-black/75 px-4 py-2.5 text-sm text-fg backdrop-blur-md">
              {stageError}
            </p>
            <Button
              variant="primary"
              small
              icon="external"
              onClick={() => openExternalUrl(videoInfo.youtube_url || fallbackSearchUrl)}
            >
              Смотреть на YouTube
            </Button>
          </>
        ) : (
          <div className="inline-flex items-center gap-2.5 rounded-full border border-white/15 bg-black/70 px-4 py-2.5 text-sm font-medium text-white backdrop-blur-md">
            <Spinner size={18} />
            <span>Подготавливаем HD-клип 720p…</span>
          </div>
        )}
      </div>
    </div>
  );
}

function ActiveMusicVideoModal({ target }: { target: MusicVideoTarget }) {
  const headingId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);

  useBackDismiss(true, () => dialogRef.current?.close());

  useEffect(() => {
    pause();
  }, []);

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);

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
    enabled: !target.preloaded,
  });

  const videoInfo = target.preloaded ?? infoQuery.data;
  const duration = fmtDuration(videoInfo?.duration_s ?? target.duration_s);
  const channel = videoInfo?.channel || target.artist;
  const externalUrl = videoInfo?.youtube_url || youtubeSearchUrl(target.artist, target.title);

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
          target={target}
          videoInfo={videoInfo}
          infoLoading={!target.preloaded && infoQuery.loading}
          infoError={!target.preloaded ? infoQuery.error : undefined}
        />

        <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-4 py-2.5">
          <div className="min-w-0 truncate text-xs text-muted">
            Официальный клип · HD 720p
          </div>
          <button
            type="button"
            onClick={() => openExternalUrl(externalUrl)}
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
