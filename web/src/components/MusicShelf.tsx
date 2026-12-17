import { mediaMenuProps } from '../lib/mediaMenu';
import { useCallback, useRef, useState, type ReactNode } from 'react';
import { useRememberScrollX } from '../lib/hooks';
import { playCatalogAlbum, playNdAlbum } from '../lib/quickPlay';
import { Link } from '../lib/router';
import { useLiked } from '../lib/stars';
import { AlbumTitle } from './AlbumTitle';
import { LikeButton } from './LikeButton';
import { Cover, Spinner, cx, iconButtonClass, playButtonClass } from './ui';
import { Icon } from './Icon';

/** Native swiping, page controls for mouse and keyboard, scroll restoration after navigation. */
export function MusicShelf({ storageKey, title, action, children, list, filters, layout = 'albums' }: {
  layout?: 'albums' | 'artists' | 'releases' | 'pins';
  storageKey: string; title: ReactNode; action?: ReactNode; children: ReactNode; list?: ReactNode; filters?: ReactNode;
}) {
  const box = useRef<HTMLDivElement | null>(null);
  const remember = useRememberScrollX(storageKey);
  const [edges, setEdges] = useState(0);
  const bind = useCallback((el: HTMLDivElement | null) => {
    if (!el) return;
    box.current = el;
    const forget = remember(el);
    const measure = () => {
      const remaining = el.scrollWidth - el.clientWidth - el.scrollLeft;
      setEdges((el.scrollLeft > 1 ? 1 : 0) | (remaining > 1 ? 2 : 0));
    };
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    const items = new MutationObserver(measure);
    items.observe(el, { childList: true });
    el.addEventListener('scroll', measure, { passive: true });
    measure();
    return () => {
      el.removeEventListener('scroll', measure);
      observer.disconnect();
      items.disconnect();
      forget?.();
      box.current = null;
    };
  }, [remember]);
  const move = (direction: number) => {
    const el = box.current;
    if (!el || el.children.length < 2) return;
    const step = el.children[1].getBoundingClientRect().left - el.children[0].getBoundingClientRect().left;
    if (!step) return;
    const page = Math.max(1, Math.round(el.clientWidth / step));
    el.scrollBy({ left: direction * page * step, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
  };
  return (
    <div className="@container">
      <div className="flex min-h-11 items-center gap-1 mb-2">
        <h2 className="hm-section-name min-w-0 flex-1">{title}</h2>
        {action}
        {!list && !!edges && (
          <div className="hidden [@media(hover:hover)_and_(pointer:fine)]:flex">
            {[-1, 1].map((dir) => (
              <button type="button" key={dir} aria-label={(dir < 0 ? 'Предыдущие ' : 'Следующие ') + (layout === 'artists' ? 'исполнители' : layout === 'pins' ? 'закрепления' : 'альбомы')}
                className={iconButtonClass('text-muted hover:text-fg disabled:opacity-30')}
                disabled={!(edges & (dir < 0 ? 1 : 2))} onClick={() => move(dir)}>
                <Icon name={dir < 0 ? 'back' : 'chevron'} size={19} />
              </button>
            ))}
          </div>
        )}
      </div>
      {filters}
      {list ?? <div key={storageKey} data-layout={layout} ref={bind} className="hm-shelf no-scrollbar grid grid-flow-col snap-x snap-mandatory [@media(hover:hover)_and_(pointer:fine)]:snap-none overflow-x-auto overscroll-x-contain [&>*]:min-w-0 [&>*]:snap-start">{children}</div>}
    </div>
  );
}

const shortDate = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'short', timeZone: 'UTC' });

export function ShelfAlbum({ to, title, artist, artistTo, cover, date, fresh, refId, ndId }: {
  to: string; title: string; artist: string; artistTo?: string | null; cover?: string | null; date?: string; fresh?: boolean;
  refId?: string | null; ndId?: string | null;
}) {
  const [playBusy, setPlayBusy] = useState(false);
  const stamp = date ? Date.parse(date) : NaN;
  const canLike = Boolean(refId || ndId);
  const likeData = { title, artist, cover_url: cover };
  const albumLiked = useLiked({ targetType: 'album', ref: refId ?? null, ndId: ndId ?? null, data: likeData });
  const canPlay = Boolean(refId || ndId);

  const handlePlay = async () => {
    if (playBusy) return;
    setPlayBusy(true);
    try {
      if (refId) await playCatalogAlbum(refId, to);
      else if (ndId) await playNdAlbum(ndId, to);
    } finally {
      setPlayBusy(false);
    }
  };

  return (
    <div {...mediaMenuProps({ path: to, title, artist, cover })} className="group/card relative min-w-0 select-none [-webkit-touch-callout:none]">
      <div className="relative">
        <Link to={to} tabIndex={-1} aria-hidden="true" className="block transition-[filter,transform] duration-150 group-hover/card:brightness-[1.07] active:scale-[0.985]">
          <Cover src={cover} icon="disc" alt="" className="aspect-square w-full" />
        </Link>
        {canLike && (
          <div
            onClick={(e) => { e.preventDefault(); e.stopPropagation(); }}
            className={cx(
              'absolute right-2 top-2 transition duration-150 focus-within:opacity-100',
              albumLiked ? 'opacity-100' : 'opacity-0 group-hover/card:opacity-100',
            )}
          >
            <LikeButton
              targetType="album"
              refId={refId ?? undefined}
              ndId={ndId ?? undefined}
              title={title}
              size={16}
              data={likeData}
              className="!h-8 !w-8 bg-black/65 backdrop-blur-sm hover:bg-black/80"
            />
          </div>
        )}
        {canPlay && (
          <button
            type="button"
            aria-label={`Слушать альбом «${title}»`}
            title={`Слушать «${title}»`}
            disabled={playBusy}
            onClick={(e) => { e.preventDefault(); e.stopPropagation(); void handlePlay(); }}
            className={playButtonClass('accent', cx(
              'absolute bottom-2 right-2 h-10 w-10 shadow-xl focus-visible:opacity-100',
              playBusy ? 'opacity-100' : 'translate-y-1 opacity-0 group-hover/card:translate-y-0 group-hover/card:opacity-100',
            ))}
          >
            {playBusy ? <Spinner size={18} /> : <Icon name="play" size={19} filled />}
          </button>
        )}
      </div>
      <Link to={to} title={title} className="mt-2 flex items-start gap-1.5 transition-opacity duration-150 hover:underline group-hover/card:underline active:opacity-75">
        {fresh && <span aria-label="Новый релиз" className="mt-1.5 size-1.5 shrink-0 rounded-full bg-accent" />}
        <span className="min-w-0 text-sm font-semibold leading-tight @[40rem]:text-[15px]">
          <AlbumTitle title={title} />
        </span>
      </Link>
      <div className="mt-1 flex items-baseline gap-2 text-[13px] text-muted">
        <span className="min-w-0 flex-1 truncate">
          {artist && artistTo ? (
            <Link to={artistTo} title={artist} className="transition-colors duration-150 hover:text-fg hover:underline active:opacity-75">
              {artist}
            </Link>
          ) : artist}
        </span>
        {Number.isFinite(stamp) && <time className="shrink-0 text-xs tabular-nums" dateTime={date}>{shortDate.format(stamp)}</time>}
      </div>
    </div>
  );
}
