import { mediaMenuProps } from '../lib/mediaMenu';
import { useCallback, useRef, useState, type ReactNode } from 'react';
import { useRememberScrollX } from '../lib/hooks';
import { Link } from '../lib/router';
import { AlbumTitle } from './AlbumTitle';
import { Cover, iconButtonClass } from './ui';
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

export function ShelfAlbum({ to, title, artist, cover, date, fresh }: {
  to: string; title: string; artist: string; cover?: string | null; date?: string; fresh?: boolean;
}) {
  const stamp = date ? Date.parse(date) : NaN;
  return (
    <Link {...mediaMenuProps({ path: to, title, artist, cover })} className="group min-w-0 transition-transform duration-150 active:scale-[0.985]" to={to} title={title + (artist ? ' · ' + artist : '')}>
      <Cover src={cover} icon="disc" alt="" className="aspect-square w-full transition-[filter] duration-150 group-hover:brightness-[1.07]" />
      <span className="mt-2 flex items-start gap-1.5">
        {fresh && <span aria-label="Новый релиз" className="mt-1.5 size-1.5 shrink-0 rounded-full bg-accent" />}
        <span className="min-w-0 text-sm font-semibold leading-tight group-hover:underline @[40rem]:text-[15px]">
          <AlbumTitle title={title} />
        </span>
      </span>
      <span className="mt-1 flex items-baseline gap-2 text-[13px] text-muted">
        <span className="min-w-0 flex-1 truncate">{artist}</span>
        {Number.isFinite(stamp) && <time className="shrink-0 text-xs tabular-nums" dateTime={date}>{shortDate.format(stamp)}</time>}
      </span>
    </Link>
  );
}
