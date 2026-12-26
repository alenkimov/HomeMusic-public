import { useState, type ReactNode } from 'react';
import type { TrackOut } from '../api/types';
import { useKeptImage } from '../lib/deviceFiles';
import { imageUrl } from '../lib/img';
import { cycleListShuffle, useListen } from '../lib/listen';
import { playAll } from '../lib/playList';
import { listPolicy, useListShuffle } from '../lib/playbackModes';
import { Icon } from './Icon';
import { Cover, IconButton, cx, playButtonClass } from './ui';

/** ▶ and the per-list shuffle toggle. Shuffle is remembered per `listId` (playlists, «Любимое», albums, artists,
 * selections); fixed-order feeds («Микс дня», «Открытия недели») show it disabled. */
export function PlayPair({ tracks, context, listId, onPlay, compact = false }: {
  tracks: readonly TrackOut[];
  context?: string;
  listId?: string | null;
  onPlay?: () => void;
  compact?: boolean;
}) {
  const policy = listPolicy(listId, context);
  const savedMode = useListShuffle(listId, context);
  const playingThis = useListen((s) => !!listId && s.listId === listId && !!s.track);
  const activeMode = useListen((s) => (s.smart ? 'smart' : s.shuffle ? 'on' : 'off'));
  const mode = !policy.allowShuffle ? 'off' : playingThis ? activeMode : savedMode;
  const shuffleOn = mode !== 'off';
  const smart = mode === 'smart';
  const label = !policy.allowShuffle
    ? 'Перемешивание недоступно — треки идут в подобранном порядке'
    : !shuffleOn
      ? 'Включить перемешивание'
      : smart
        ? 'Умное перемешивание включено — выключить'
        : policy.allowSmart
          ? 'Перемешивание включено — включить умное'
          : 'Перемешивание включено — выключить';
  return (
    <div className={cx('flex shrink-0 items-center', compact ? 'gap-0.5 sm:gap-1' : 'gap-2')}>
      <IconButton
        icon={smart ? 'shuffleSmart' : 'shuffle'}
        size={compact ? 20 : 23}
        aria-pressed={shuffleOn}
        disabled={!policy.allowShuffle}
        label={label}
        onClick={() => cycleListShuffle(listId, context)}
        className={cx(
          compact && '!h-9 !w-9 sm:!h-10 sm:!w-10',
          !policy.allowShuffle ? 'text-muted' : shuffleOn ? '!text-accent' : 'text-muted hover:text-fg',
        )}
      />
      <button
        type="button"
        aria-label="Слушать"
        title="Слушать"
        onClick={() => (onPlay ? onPlay() : playAll(tracks, { context, listId }))}
        className={playButtonClass('accent', compact ? 'ml-0.5 size-9 sm:ml-1 sm:size-10' : 'size-12')}
      >
        <Icon name="play" size={compact ? 18 : 23} filled />
      </button>
    </div>
  );
}

// Container width drives both the loaded header and its placeholder.
// When `tagsPanel` is open on desktop, the cover moves to a left column with title + metadata underneath,
// and the inline tags panel sits directly beside the cover on the right.
export function Hero({ cover, banner, round, title, mark, sub, right, kicker, art, onCover, tagsPanel }: {
  cover?: string | null;
  banner?: string | null;
  round?: boolean;
  title: string;
  /** after the name: the mark of «Наведение порядка» */
  mark?: ReactNode;
  sub?: ReactNode;
  right?: ReactNode;
  kicker?: string;
  art?: ReactNode;
  tracks?: readonly TrackOut[];
  context?: string;
  listId?: string | null;
  onPlay?: () => void;
  onCover?: () => void;
  tagsPanel?: ReactNode;
}) {
  const keptBanner = useKeptImage(banner ?? null);
  const rawBannerSrc = keptBanner || (banner ? imageUrl(banner) : null);
  const [failedBanner, setFailedBanner] = useState<string | null>(null);
  const bannerSrc = rawBannerSrc && rawBannerSrc !== failedBanner ? rawBannerSrc : null;
  const picture = art ?? <Cover src={cover} round={round} icon={round ? 'user' : 'disc'} alt="" className="aspect-square size-full" />;
  const coverNode = onCover ? (
    <button type="button" onClick={onCover} aria-label="Открыть обложку" title="Открыть обложку" className="hm-record-art active:scale-[.98]">
      {picture}
    </button>
  ) : (
    <div className="hm-record-art">{picture}</div>
  );

  if (tagsPanel) {
    return (
      <div className="@container">
        <div className="flex items-start gap-5 px-4 py-3 lg:px-6 lg:py-4">
          <div className="w-44 shrink-0 lg:w-48">
            {coverNode}
            <div className="mt-3">
              <h2 data-list-title title={title} className="line-clamp-2 text-xl font-bold leading-snug tracking-tight wrap-anywhere">
                {title}{mark && <span className="ml-1.5 inline-flex align-middle empty:hidden">{mark}</span>}
              </h2>
              {sub && <div className="mt-1.5 text-xs text-muted wrap-anywhere">{sub}</div>}
            </div>
          </div>
          <div className="min-w-0 flex-1">{tagsPanel}</div>
        </div>
      </div>
    );
  }

  if (bannerSrc) {
    const wideCover = onCover ? (
      <button
        type="button"
        onClick={onCover}
        aria-label="Открыть обложку"
        title="Открыть обложку"
        className="size-24 shrink-0 overflow-hidden rounded-xl shadow-2xl ring-1 ring-white/15 transition-transform active:scale-[.98] sm:size-32 lg:size-36"
      >
        {picture}
      </button>
    ) : (
      <div className="size-24 shrink-0 overflow-hidden rounded-xl shadow-2xl ring-1 ring-white/15 sm:size-32 lg:size-36">
        {picture}
      </div>
    );
    return (
      <div className="@container">
        <div
          data-hero-bleed=""
          className="relative isolate -mt-(--hm-page-bar-height) flex min-h-[calc(14.5rem+var(--hm-bar-top)+var(--hm-page-pull,0px))] items-end overflow-hidden pt-[calc(var(--hm-page-bar-height)+var(--hm-page-pull,0px))] sm:min-h-[calc(16.5rem+var(--hm-bar-top)+var(--hm-page-pull,0px))] lg:min-h-[calc(18.5rem+var(--hm-bar-top)+var(--hm-page-pull,0px))]"
        >
          <img
            data-hero-art=""
            src={bannerSrc}
            alt=""
            onError={() => setFailedBanner(bannerSrc)}
            className="absolute inset-0 -z-20 size-full object-cover object-[center_28%]"
          />
          <div
            aria-hidden="true"
            className="absolute inset-0 -z-10"
            style={{
              background:
                'linear-gradient(0deg, var(--color-bg) 0%, rgb(11 11 12 / 0.72) 42%, rgb(11 11 12 / 0.18) 78%, transparent 100%)',
            }}
          />
          <div className="flex w-full flex-wrap items-end gap-4 px-4 pb-4 lg:gap-6 lg:px-6 lg:pb-5">
            {wideCover}
            <div className="min-w-0 flex-1 pb-0.5 drop-shadow-[0_2px_10px_rgba(0,0,0,0.65)]">
              {kicker && <div className="mb-1 text-[13px] font-medium text-fg/85">{kicker}</div>}
              <h2 data-list-title title={title} className="hm-record-name line-clamp-2 wrap-anywhere">
                {title}{mark && <span className="ml-2 inline-flex align-middle empty:hidden">{mark}</span>}
              </h2>
              {sub && <div className="mt-1.5 text-sm text-fg/80 wrap-anywhere">{sub}</div>}
            </div>
            {right && <div className="hm-record-actions">{right}</div>}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="@container">
      <div className="hm-record">
        {coverNode}
        <div className="hm-record-copy">
          {kicker && <div className="mb-1 text-[13px] font-medium text-muted">{kicker}</div>}
          <h2 data-list-title title={title} className="hm-record-name line-clamp-2 wrap-anywhere">
            {title}{mark && <span className="ml-2 inline-flex align-middle empty:hidden">{mark}</span>}
          </h2>
          {sub && <div className="mt-2 text-sm text-muted wrap-anywhere">{sub}</div>}
        </div>
        {right && <div className="hm-record-actions">{right}</div>}
      </div>
    </div>
  );
}
