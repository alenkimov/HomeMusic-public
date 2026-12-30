import { useEffect, useState, type CSSProperties, type ReactNode } from 'react';
import { Cover, HeroSkeleton, PageSkeleton, SkeletonRows, cx } from './ui';

export const CASCADE_CAP = 11;

export type CascadeStyle = CSSProperties & { '--i': number };

/** Capped `--i` custom property (`0..11`) driving `.hm-cascade-item` stagger under `prefers-reduced-motion: no-preference`. */
export function cascadeStyle(index: number): CascadeStyle {
  const clamped = Number.isFinite(index) ? Math.min(CASCADE_CAP, Math.max(0, Math.floor(index))) : 0;
  return { '--i': clamped };
}

export function cascadeProps(index: number, active = true): { className?: string; style?: CascadeStyle } {
  if (!active || index < 0 || index > CASCADE_CAP) return {};
  return { className: 'hm-cascade-item', style: cascadeStyle(index) };
}

export function CascadeItem({
  index,
  active = true,
  className,
  children,
}: {
  index: number;
  active?: boolean;
  className?: string;
  children: ReactNode;
}) {
  const p = cascadeProps(index, active);
  return (
    <div className={cx(p.className, className)} style={p.style}>
      {children}
    </div>
  );
}

/** Keeps cascade enabled only for the initial reveal window (~650ms) so scroll-back or audio ticks never re-animate rows. */
export function useCascadeOnce(ready: boolean, resetKey?: string): boolean {
  const [prevKey, setPrevKey] = useState(resetKey);
  const [settled, setSettled] = useState(false);
  if (prevKey !== resetKey) {
    setPrevKey(resetKey);
    setSettled(false);
  }
  useEffect(() => {
    if (!ready || settled) return;
    const t = window.setTimeout(() => setSettled(true), 650);
    return () => window.clearTimeout(t);
  }, [ready, settled, resetKey]);
  return ready && !settled;
}

export function AlbumGridSkeleton({ count = 10, className }: { count?: number; className?: string }) {
  return (
    <div
      role="status"
      aria-label="Загрузка релизов"
      aria-busy="true"
      className={cx(
        'hm-delayed-skeleton grid grid-cols-2 gap-4 px-4 pb-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5',
        className,
      )}
    >
      {Array.from({ length: count }, (_, i) => (
        <div key={i} aria-hidden="true" className="min-w-0">
          <div className="skeleton aspect-square w-full rounded-md" />
          <div className="skeleton mt-2 h-3.5 w-4/5 rounded" />
          <div className="skeleton mt-1.5 h-3 w-3/5 rounded" />
        </div>
      ))}
    </div>
  );
}

export function ArtistGridSkeleton({ count = 12, className }: { count?: number; className?: string }) {
  return (
    <ul
      role="status"
      aria-label="Загрузка исполнителей"
      aria-busy="true"
      className={cx(
        'hm-delayed-skeleton grid grid-cols-3 gap-x-2 gap-y-4 px-4 pb-4 pt-4 min-[560px]:grid-cols-4 min-[800px]:grid-cols-5 min-[1100px]:grid-cols-7',
        className,
      )}
    >
      {Array.from({ length: count }, (_, i) => (
        <li key={i} aria-hidden="true" className="flex flex-col items-center gap-2">
          <div className="skeleton h-[88px] w-[88px] rounded-full" />
          <div className="skeleton h-3 w-16 rounded" />
        </li>
      ))}
    </ul>
  );
}

export function SettingsCardsSkeleton({
  cards = 4,
  cols = 1,
  className,
}: {
  cards?: number;
  cols?: 1 | 2;
  className?: string;
}) {
  return (
    <div
      role="status"
      aria-label="Загрузка настроек"
      aria-busy="true"
      className={cx(
        'hm-delayed-skeleton grid gap-4',
        cols === 2 ? 'md:grid-cols-2' : 'grid-cols-1',
        className,
      )}
    >
      {Array.from({ length: cards }, (_, i) => (
        <div key={i} aria-hidden="true" className="rounded-2xl border border-line/60 bg-surface p-4 space-y-3">
          <div className="flex items-center justify-between gap-3">
            <div className="skeleton h-4 w-2/5 rounded" />
            <div className="skeleton h-6 w-20 rounded-full" />
          </div>
          <div className="skeleton h-3.5 w-4/5 rounded" />
          <div className="skeleton h-3.5 w-3/5 rounded" />
          <div className="flex gap-2 pt-1">
            <div className="skeleton h-9 w-28 rounded-full" />
            <div className="skeleton h-9 w-24 rounded-full" />
          </div>
        </div>
      ))}
    </div>
  );
}

export function ProfileSkeleton() {
  return (
    <div role="status" aria-label="Загрузка профиля" aria-busy="true" className="hm-delayed-skeleton pb-12">
      <div aria-hidden="true">
        <div className="skeleton -mt-(--hm-page-bar-height) min-h-[calc(12rem+var(--hm-bar-top))] w-full sm:min-h-[calc(15rem+var(--hm-bar-top))]" />
        <div className="mx-auto max-w-5xl px-4 sm:px-6">
          <div className="relative -mt-14 flex items-end gap-4 pb-4 sm:-mt-16 sm:gap-5">
            <div className="skeleton h-24 w-24 shrink-0 rounded-full ring-4 ring-bg sm:h-28 sm:w-28" />
            <div className="min-w-0 flex-1 space-y-2 pb-1">
              <div className="skeleton h-7 w-44 rounded-lg" />
              <div className="skeleton h-3.5 w-60 max-w-full rounded" />
            </div>
          </div>
          <div className="flex gap-6 border-b border-line/60 pb-3 pt-2">
            <div className="skeleton h-4 w-16 rounded" />
            <div className="skeleton h-4 w-24 rounded" />
            <div className="skeleton h-4 w-28 rounded" />
          </div>
          <div className="pt-5">
            <SettingsCardsSkeleton cards={3} />
          </div>
        </div>
      </div>
    </div>
  );
}

export function CanvasStageSkeleton({ className }: { className?: string }) {
  return (
    <div
      role="status"
      aria-label="Загрузка карты"
      aria-busy="true"
      className={cx('hm-delayed-skeleton px-4 pt-2 sm:px-6', className)}
    >
      <div
        aria-hidden="true"
        className="relative flex h-[min(calc(100dvh-17rem),46rem)] min-h-[20rem] items-center justify-center overflow-hidden rounded-2xl border border-line/60 bg-surface/65"
      >
        <div className="hm-canvas-pulse relative flex h-44 w-44 items-center justify-center rounded-full border border-line/60">
          <div className="h-24 w-24 rounded-full border border-line/70" />
          <div className="skeleton absolute h-12 w-12 rounded-full" />
        </div>
        <div className="skeleton absolute left-[22%] top-[28%] h-8 w-8 rounded-full opacity-70" />
        <div className="skeleton absolute right-[24%] top-[26%] h-9 w-9 rounded-full opacity-70" />
        <div className="skeleton absolute bottom-[24%] left-[30%] h-7 w-7 rounded-full opacity-60" />
        <div className="skeleton absolute bottom-[26%] right-[26%] h-8 w-8 rounded-full opacity-60" />
      </div>
    </div>
  );
}

export function ProseSkeleton({ variant = 'prose', rows = 6 }: { variant?: 'prose' | 'kv'; rows?: number }) {
  if (variant === 'kv') {
    return (
      <div role="status" aria-label="Загрузка сведений" aria-busy="true" className="hm-delayed-skeleton mx-4 overflow-hidden rounded-2xl bg-surface lg:mx-6">
        {Array.from({ length: rows }, (_, i) => (
          <div key={i} aria-hidden="true" className="flex min-h-11 items-center justify-between gap-4 border-b border-line/60 px-4 last:border-0">
            <div className="skeleton h-3.5 w-32 rounded" />
            <div className="skeleton h-3.5 w-28 rounded" />
          </div>
        ))}
      </div>
    );
  }
  return (
    <div role="status" aria-label="Загрузка текста" aria-busy="true" className="hm-delayed-skeleton space-y-5 px-4 pt-2 lg:px-6">
      {Array.from({ length: Math.max(2, Math.ceil(rows / 3)) }, (_, block) => (
        <div key={block} aria-hidden="true" className="space-y-2.5">
          <div className="skeleton h-5 w-40 rounded-md" />
          <div className="skeleton h-3.5 w-full rounded" />
          <div className="skeleton h-3.5 w-11/12 rounded" />
          <div className="skeleton h-3.5 w-3/4 rounded" />
        </div>
      ))}
    </div>
  );
}

const LYRIC_WIDTHS = ['w-4/5', 'w-3/5', 'w-11/12', 'w-2/3', 'w-3/4', 'w-1/2', 'w-5/6'];

export function LyricsLinesSkeleton({ lines = 7 }: { lines?: number }) {
  return (
    <div
      role="status"
      aria-label="Ищу текст"
      aria-busy="true"
      className="hm-delayed-skeleton flex h-full flex-col justify-center gap-4 px-4 py-6"
    >
      {Array.from({ length: lines }, (_, i) => (
        <div key={i} aria-hidden="true" className="space-y-2">
          <div className={cx('skeleton h-6 rounded-lg', LYRIC_WIDTHS[i % LYRIC_WIDTHS.length])} />
          {i % 2 === 0 && <div className="skeleton h-3.5 w-2/5 rounded opacity-65" />}
        </div>
      ))}
    </div>
  );
}

export interface PlayerTrackPreview {
  title?: string | null;
  artist?: string | null;
  cover_url?: string | null;
  cover_small_url?: string | null;
}

export function PlayerStageSkeleton({ track, mobile = false }: { track?: PlayerTrackPreview | null; mobile?: boolean }) {
  const coverSrc = track?.cover_url || track?.cover_small_url;
  return (
    <div
      role="status"
      aria-label="Загрузка плеера"
      aria-busy="true"
      className={cx(
        'pt-safe mx-auto flex h-full min-h-[26rem] flex-col px-4 pb-8',
        mobile ? 'max-w-2xl' : 'max-w-2xl lg:max-w-6xl',
      )}
    >
      <div className="flex h-14 items-center justify-between px-1" aria-hidden="true">
        <div className="skeleton h-9 w-9 rounded-full" />
        <div className="skeleton h-4 w-36 rounded" />
        <div className="skeleton h-9 w-9 rounded-full" />
      </div>
      <div
        className={cx(
          'grid flex-1 items-center gap-8 pt-4',
          !mobile && 'lg:grid-cols-[minmax(0,24rem)_minmax(0,1fr)]',
        )}
      >
        <div className="mx-auto w-full max-w-[22rem] space-y-5">
          {coverSrc ? (
            <Cover src={coverSrc} alt={track?.title ?? ''} className="aspect-square w-full rounded-lg" />
          ) : (
            <div aria-hidden="true" className="skeleton aspect-square w-full rounded-lg" />
          )}
          <div className="space-y-2">
            {track?.title ? (
              <div className="truncate text-xl font-bold">{track.title}</div>
            ) : (
              <div aria-hidden="true" className="skeleton h-6 w-3/4 rounded-md" />
            )}
            {track?.artist ? (
              <div className="truncate text-[15px] text-muted">{track.artist}</div>
            ) : (
              <div aria-hidden="true" className="skeleton h-4 w-1/2 rounded" />
            )}
          </div>
          <div aria-hidden="true" className="space-y-3 pt-2">
            <div className="skeleton h-1.5 w-full rounded-full" />
            <div className="flex items-center justify-between px-2">
              <div className="skeleton h-9 w-9 rounded-full" />
              <div className="skeleton h-12 w-12 rounded-full" />
              <div className="skeleton h-14 w-14 rounded-full" />
              <div className="skeleton h-12 w-12 rounded-full" />
              <div className="skeleton h-9 w-9 rounded-full" />
            </div>
          </div>
        </div>
        {!mobile && (
          <div aria-hidden="true" className="hidden h-[28rem] rounded-2xl bg-surface/40 p-4 lg:block">
            <LyricsLinesSkeleton lines={6} />
          </div>
        )}
      </div>
    </div>
  );
}

export function MobilePlayerSheetSkeleton({ track }: { track?: PlayerTrackPreview | null }) {
  return (
    <div role="dialog" aria-modal="true" aria-label="Плеер" className="hm-sheet-in fixed inset-0 z-[45] bg-bg">
      <div className="no-scrollbar h-full overflow-y-auto overscroll-y-none">
        <PlayerStageSkeleton track={track} mobile />
      </div>
    </div>
  );
}

export function RoutePageSkeleton({ path, track }: { path?: string; track?: PlayerTrackPreview | null }) {
  if (path === '/player') return <PlayerStageSkeleton track={track} />;
  if (path?.startsWith('/user/')) return <ProfileSkeleton />;
  if (path === '/community/map' || path === '/map' || path?.startsWith('/map/')) {
    return (
      <div role="status" aria-label="Загрузка карты" aria-busy="true" className="hm-delayed-skeleton pt-bar-safe">
        <div className="flex min-h-(--hm-bar-row-h) items-center gap-3 px-4 lg:px-6" aria-hidden="true">
          <div className="skeleton h-8 w-8 rounded-full" />
          <div className="skeleton h-6 w-40 rounded-lg" />
        </div>
        <CanvasStageSkeleton />
      </div>
    );
  }
  if (path === '/lib/albums' || path === '/liked/albums' || path?.endsWith('/discography')) {
    return (
      <div role="status" aria-label="Загрузка релизов" aria-busy="true" className="hm-delayed-skeleton pt-bar-safe">
        <div className="flex min-h-(--hm-bar-row-h) items-center gap-3 px-4 pb-3 lg:px-6" aria-hidden="true">
          <div className="skeleton h-8 w-8 rounded-full" />
          <div className="skeleton h-6 w-40 rounded-lg" />
        </div>
        <AlbumGridSkeleton />
      </div>
    );
  }
  if (path === '/taste') {
    return (
      <div role="status" aria-label="Загрузка исполнителей" aria-busy="true" className="hm-delayed-skeleton pt-bar-safe">
        <div className="flex min-h-(--hm-bar-row-h) items-center gap-3 px-4 pb-3 lg:px-6" aria-hidden="true">
          <div className="skeleton h-8 w-8 rounded-full" />
          <div className="skeleton h-6 w-48 rounded-lg" />
        </div>
        <ArtistGridSkeleton />
      </div>
    );
  }
  if (
    path?.startsWith('/settings') ||
    path?.startsWith('/admin/backup') ||
    path?.startsWith('/admin/checks') ||
    path?.startsWith('/admin/outbound') ||
    path === '/integrations' ||
    path === '/tidy' ||
    path === '/tidy/trust'
  ) {
    return (
      <div role="status" aria-label="Загрузка настроек" aria-busy="true" className="hm-delayed-skeleton pt-bar-safe">
        <div className="flex min-h-(--hm-bar-row-h) items-center gap-3 px-4 pb-4 lg:px-6" aria-hidden="true">
          <div className="skeleton h-8 w-8 rounded-full" />
          <div className="skeleton h-6 w-44 rounded-lg" />
        </div>
        <SettingsCardsSkeleton className="px-4 lg:px-6" />
      </div>
    );
  }
  if (path === '/whats-new' || path === '/admin/about') {
    return (
      <div role="status" aria-label="Загрузка" aria-busy="true" className="hm-delayed-skeleton pt-bar-safe">
        <div className="flex min-h-(--hm-bar-row-h) items-center gap-3 px-4 pb-4 lg:px-6" aria-hidden="true">
          <div className="skeleton h-8 w-8 rounded-full" />
          <div className="skeleton h-6 w-36 rounded-lg" />
        </div>
        <ProseSkeleton variant={path === '/admin/about' ? 'kv' : 'prose'} />
      </div>
    );
  }
  if (path?.startsWith('/artist/') || path?.startsWith('/artist-named/') || path?.startsWith('/lib/artist/')) {
    return (
      <div className="pt-bar-safe">
        <HeroSkeleton round />
      </div>
    );
  }
  if (
    path?.startsWith('/album/') ||
    path?.startsWith('/lib/album/') ||
    path?.startsWith('/playlist/') ||
    path?.startsWith('/selection/') ||
    path === '/liked' ||
    path?.startsWith('/liked/artist/') ||
    path?.startsWith('/mix') ||
    path === '/discoveries' ||
    path?.startsWith('/auto/') ||
    path?.startsWith('/spotify/playlist/')
  ) {
    return (
      <div className="pt-bar-safe">
        <HeroSkeleton />
      </div>
    );
  }
  if (path === '/home' || path === '/') {
    return (
      <div role="status" aria-label="Загрузка главной" aria-busy="true" className="hm-delayed-skeleton pt-bar-safe px-4 lg:px-6">
        <div className="grid grid-cols-2 gap-2 pt-4 sm:grid-cols-4" aria-hidden="true">
          {Array.from({ length: 8 }, (_, i) => (
            <div key={i} className="skeleton h-12 rounded-lg" />
          ))}
        </div>
        <div className="pt-6" aria-hidden="true">
          <AlbumGridSkeleton count={5} className="!px-0" />
        </div>
      </div>
    );
  }
  if (path === '/playlists' || path === '/history' || path === '/search' || path === '/downloads' || path === '/files') {
    return (
      <div role="status" aria-label="Загрузка списка" aria-busy="true" className="hm-delayed-skeleton pt-bar-safe">
        <div className="flex min-h-(--hm-bar-row-h) items-center gap-3 px-4 pb-2 lg:px-6" aria-hidden="true">
          <div className="skeleton h-8 w-8 rounded-full" />
          <div className="skeleton h-6 w-36 rounded-lg" />
        </div>
        <SkeletonRows n={7} />
      </div>
    );
  }
  return <PageSkeleton />;
}
