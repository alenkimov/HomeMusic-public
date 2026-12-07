import type { ReactNode } from 'react';
import type { TrackOut } from '../api/types';
import { useDesktop } from '../lib/desktop';
import { imageUrl } from '../lib/img';
import { cyclePageShuffle, useListen } from '../lib/listen';
import { playAll } from '../lib/playList';
import { useSmartForPage, useSmartPossible } from '../lib/smartShuffle';
import { useSoftCover } from '../lib/softCover';
import { Icon } from './Icon';
import { Cover, IconButton, cx } from './ui';

/** ▶ and the shuffle of a whole list, at the right of its name. The shuffle goes round as the player's — off, on,
 * and for a playlist or «Любимое» the smart one; ▶ starts the list as the button says. */
export function PlayPair({ tracks, context }: { tracks: readonly TrackOut[]; context?: string }) {
  const canSmart = useSmartPossible() && (context === 'playlist' || context === 'liked');
  const smart = useSmartForPage() && canSmart;
  const shuffleOn = useListen((s) => s.shuffle);
  return (
    <div className="flex shrink-0 items-center gap-1">
      <IconButton
        icon={smart ? 'shuffleSmart' : 'shuffle'}
        size={26}
        aria-pressed={shuffleOn}
        label={!shuffleOn ? 'Включить перемешивание' : smart ? 'Умное перемешивание включено — выключить' : canSmart ? 'Перемешивание включено — включить умное' : 'Перемешивание включено — выключить'}
        onClick={() => cyclePageShuffle(canSmart)}
        className={shuffleOn ? '!text-accent' : 'text-muted hover:text-fg'}
      />
      <button
        type="button"
        aria-label="Слушать"
        title="Слушать"
        onClick={() => playAll(tracks, { context })}
        className="flex h-14 w-14 shrink-0 items-center justify-center rounded-full bg-accent text-on-accent transition hover:scale-105 active:scale-95"
      >
        <Icon name="play" size={26} filled className="translate-x-0.5" />
      </button>
    </div>
  );
}

/** The head of a list: its picture in its own light (the cover, blurred, fading into the page; the accent's for a
 * list with no cover), then its name with ▶ and the shuffle of `tracks` at the right. */
export function Hero({ cover, round, title, mark, sub, right, kicker, art, tracks, context, onCover }: { cover?: string | null; round?: boolean; title: string; /** after the name: the mark of «Наведение порядка» */ mark?: ReactNode; sub?: ReactNode; right?: ReactNode; kicker?: string; art?: ReactNode; tracks?: readonly TrackOut[]; context?: string; onCover?: () => void }) {
  const desktop = useDesktop();
  // the cover as a soft light, blurred once into a tiny picture (`lib/softCover.ts`): no filter while drawn
  const soft = useSoftCover(cover ? imageUrl(cover) : null);
  const play = tracks?.length ? <PlayPair tracks={tracks} context={context} /> : null;
  const picture = (size: string) =>
    art ? (
      <div className={cx('aspect-square shrink-0 overflow-hidden rounded-md shadow-2xl', size)}>{art}</div>
    ) : onCover ? (
      <button type="button" onClick={onCover} aria-label="Открыть обложку" title="Открыть обложку" className={cx('shrink-0 transition active:scale-[0.98]', size)}>
        <Cover src={cover} round={round} icon={round ? 'user' : 'disc'} alt={title} className="aspect-square w-full shadow-2xl" />
      </button>
    ) : (
      <Cover src={cover} round={round} icon={round ? 'user' : 'disc'} alt={title} className={cx('aspect-square shrink-0 shadow-2xl', size)} />
    );
  // it reaches up under the bar with «back»
  const light = (
    <div aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-[calc(0px_-_max(5rem,var(--hm-page-bar-height))_-_var(--hm-page-pull,0px))] bottom-0 -z-10 overflow-hidden">
      {soft ? <div className="absolute inset-0 bg-cover bg-center opacity-50" style={{ backgroundImage: `url(${soft})` }} /> : !cover && <div className="absolute inset-0 bg-accent/25" />}
      {/* it fades into the page below (a gradient over it: a mask is work for Safari as the filter was) */}
      <div className="absolute inset-0 bg-gradient-to-b from-transparent from-35% to-bg" />
    </div>
  );
  if (desktop)
    return (
      <div className="relative isolate flex items-end gap-6 px-6 pb-5 pt-3">
        {light}
        {picture('w-48')}
        <div className="min-w-0 flex-1">
          {kicker && <div className="text-sm text-muted">{kicker}</div>}
          <h2 data-list-title className="line-clamp-2 break-words text-6xl font-black leading-[1.05] tracking-tight">{title}{mark && <span className="ml-3 inline-flex align-middle">{mark}</span>}</h2>
          {sub && <div className="mt-3 text-sm text-muted">{sub}</div>}
        </div>
        {right}
        {play}
      </div>
    );
  return (
    <div className="relative isolate px-4 pb-3">
      {light}
      <div className="flex justify-center pb-4">{picture('w-52')}</div>
      <div className="flex items-center gap-3">
        <div className="min-w-0 flex-1">
          <h2 data-list-title className="line-clamp-2 text-2xl font-bold leading-tight">{title}{mark && <span className="ml-2 inline-flex align-middle">{mark}</span>}</h2>
          {sub && <div className="mt-1 text-sm text-muted">{sub}</div>}
        </div>
        {play}
      </div>
      {right && <div className="pt-3">{right}</div>}
    </div>
  );
}
