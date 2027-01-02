import { TrackCell } from '../components/Track';
import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api/client';
import type { HistoryItem, HistoryOut } from '../api/types';
import { listenTrack, menuTrackOfOut } from '../components/catalog';
import { menuPressProps } from '../components/ContextMenu';
import { TrackMenuButton, menuTrackOf } from '../components/TrackMenu';
import { openTrackMenu } from '../lib/trackMenu';
import { SaveButton } from '../components/PlaylistsButton';
import { ListBar } from '../components/ListBar';
import { useSearchField } from '../components/ListSearch';
import { Empty, ErrorState, IconButton, PlayingBars, Segmented, SkeletonRows, Spinner, cx } from '../components/ui';
import { cascadeProps, useCascadeOnce } from '../components/Skeletons';
import { useWideTable } from '../lib/desktop';
import { fmtDuration, fmtLength, tracksWord } from '../lib/format';
import { useDebounced } from '../lib/hooks';
import { listen, useListen, useTrackListenPhase } from '../lib/listen';
import { type ListenTrack } from '../lib/listenTrack';
import { Link } from '../lib/router';
import { tagKey } from '../lib/tags';
import { attempt, toast } from '../lib/ui';

/** «История» (from «Меню», under «Статистика»): what was listened to, one listen after another, the newest first —
 * by days, each with its total. A listen says when it was, where it was played from (a link to the list, when the
 * Hub knows which) and how much of the track was heard; one left early is dimmed. A listen of a few seconds is not
 * here: that is leafing through a queue. A row plays its track; × takes the listen out of the history — and of the
 * statistics and of what the recommendations go by. */

type Show = 'all' | 'finished' | 'skipped';
const SHOWS: Array<{ value: Show; label: string }> = [
  { value: 'all', label: 'Всё' },
  { value: 'finished', label: 'Дослушано' },
  { value: 'skipped', label: 'Пропущено' },
];
const PAGE = 100;

const when = (iso: string) => new Date(iso + (/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? '' : 'Z'));
const clock = (iso: string) => when(iso).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });

/** «Сегодня», «Вчера», «12 ноября», and the year when it is not this one. */
function dayTitle(day: string): string {
  const d = new Date(`${day}T00:00:00`);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const ago = Math.round((today.getTime() - d.getTime()) / 86400000);
  if (ago === 0) return 'Сегодня';
  if (ago === 1) return 'Вчера';
  return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', ...(d.getFullYear() !== today.getFullYear() ? { year: 'numeric' } : {}) });
}

/** What a row plays: the library's track, a catalog one by its ref, or nothing (a line of another service's history
 * the library has not got). */
const playable = (x: HistoryItem): ListenTrack | null => (x.track ? listenTrack(x.track) : x.ref ? { ref: x.ref, title: x.title, artist: x.artist } : null);
const DESKTOP_COLS = 'grid grid-cols-[3rem_minmax(0,1.5fr)_minmax(0,1fr)_7.5rem_7rem] items-center gap-3';

function groupByDay(items: readonly HistoryItem[]): Array<{ day: string; rows: Array<{ item: HistoryItem; index: number }> }> {
  const groups: Array<{ day: string; rows: Array<{ item: HistoryItem; index: number }> }> = [];
  items.forEach((item, index) => {
    const last = groups[groups.length - 1];
    if (last && last.day === item.day) last.rows.push({ item, index });
    else groups.push({ day: item.day, rows: [{ item, index }] });
  });
  return groups;
}

function HistoryRow({
  item: x,
  desktop,
  playing,
  cascade,
  onPlay,
  onForget,
}: {
  item: HistoryItem;
  desktop: boolean;
  playing: string | null;
  cascade: ReturnType<typeof cascadeProps>;
  onPlay: (item: HistoryItem) => void;
  onForget: (item: HistoryItem) => Promise<void>;
}) {
  const t = playable(x);
  const phase = useTrackListenPhase(t?.ref ?? '');
  const activePhase = t ? phase : null;
  const on = !!t && t.ref === playing;
  const waiting = activePhase === 'resolving' || activePhase === 'loading';
  const share = x.duration_ms ? Math.min(1, x.ms / x.duration_ms) : x.finished ? 1 : 0;
  const from = x.from ? (
    x.from_to ? (
      <Link to={x.from_to} onClick={(e) => e.stopPropagation()} className="hover:text-fg hover:underline">
        {x.from}
      </Link>
    ) : (
      x.from
    )
  ) : null;
  const sub = desktop ? x.artist : (
    <>
      {x.artist && <>{x.artist} · </>}
      <span className="tabular-nums">{clock(x.ts)}</span>
      {!x.finished && (
        <> · <span className="text-warn" title="Пропущен на этой секунде">{fmtDuration(Math.round(x.ms / 1000))}</span></>
      )}
      {x.from && !x.from_to && <> · {x.from}</>}
    </>
  );
  const name = (
    <TrackCell
      track={{ title: x.title, cover: x.track?.cover_small_url || x.track?.cover_url, identity: x.track ?? x, mark: x.track?.owned ? x.track.library_track_id : null }}
      size={desktop ? 40 : 48}
      playing={on}
      after={on ? <PlayingBars on={activePhase === 'playing'} /> : undefined}
      sub={sub}
    />
  );
  // the track's own menu, with «Убрать из истории» among its lines
  const menu = x.track ? menuTrackOfOut(x.track) : t ? menuTrackOf(t) : null;
  const extra = [{ icon: 'x' as const, label: 'Убрать из истории', shortcut: 'Del', onClick: () => void onForget(x) }];
  const tools = (
    <span className="flex shrink-0 items-center justify-end" onClick={(e) => e.stopPropagation()}>
      {!desktop && x.from && x.from_to && (
        <Link to={x.from_to} className="mr-1 max-w-28 truncate rounded-md bg-fg/[0.06] px-2 py-1 text-[11px] text-muted hover:text-fg">
          {x.from}
        </Link>
      )}
      {x.track && <SaveButton songId={x.track.nd_song_id} refId={x.track.ref} listKey={tagKey(x.track)} title={x.title} data={{ ...x.track }} className="!w-9" />}
      {(desktop || !menu) && <IconButton icon="x" size={16} label="Убрать из истории" onClick={() => void onForget(x)} className="!w-9 text-dim hover:text-danger" />}
      {menu && <TrackMenuButton track={menu} extra={extra} className="!w-9" />}
    </span>
  );
  return (
    <div className={cascade.className} style={cascade.style}>
      <div
        {...(menu ? menuPressProps((at) => openTrackMenu({ track: menu, extra, at })) : {})}
        onClick={(e) => {
          if (t && !(e.target instanceof Element && e.target.closest('a, button'))) onPlay(x);
        }}
        title={t ? undefined : 'Этого трека нет в библиотеке'}
        className={cx(
          'mx-2 rounded-lg px-2 lg:px-4 transition-[background-color,transform] duration-150',
          t && 'cursor-pointer hover:bg-fg/5 active:bg-fg/[0.09] active:scale-[0.995]',
          !x.finished && !on && !waiting && 'opacity-55',
          desktop ? cx(DESKTOP_COLS, 'min-h-12') : 'flex min-h-14 items-center gap-2',
        )}
      >
        {desktop && <span className="shrink-0 text-xs tabular-nums text-dim">{clock(x.ts)}</span>}
        {t ? (
          <button
            type="button"
            aria-busy={waiting || undefined}
            onClick={() => onPlay(x)}
            className={cx('relative min-w-0 text-left', !desktop && 'flex-1')}
          >
            {name}
            {waiting && (
              <span
                aria-hidden="true"
                className={cx(
                  'pointer-events-none absolute left-0 top-1/2 flex -translate-y-1/2 items-center justify-center rounded-md bg-black/60 text-white',
                  desktop ? 'h-10 w-10' : 'h-12 w-12',
                )}
              >
                <Spinner size={18} />
              </span>
            )}
          </button>
        ) : (
          desktop ? name : <span className="min-w-0 flex-1">{name}</span>
        )}
        {desktop && <span className="truncate text-sm text-muted">{from}</span>}
        {desktop && (
          <span className="flex items-center gap-2 text-xs tabular-nums text-muted" title={x.finished ? 'Дослушан' : 'Пропущен'}>
            <span className="relative h-1 flex-1 overflow-hidden rounded-full bg-fg/15">
              <span className={cx('absolute inset-y-0 left-0 rounded-full', x.finished ? 'bg-accent' : 'bg-warn')} style={{ width: `${Math.round(share * 100)}%` }} />
            </span>
            {fmtDuration(Math.round(x.ms / 1000))}
          </span>
        )}
        {tools}
      </div>
    </div>
  );
}

export function HistoryPage() {
  const desktop = useWideTable();
  const [show, setShow] = useState<Show>('all');
  // the same search as a list's: the magnifier of the bar, there while the page is scrolled
  const sf = useSearchField('Название или исполнитель');
  const dq = useDebounced(sf.q.trim(), 350);
  const [data, setData] = useState<HistoryOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [more, setMore] = useState(false);
  const [retrySeq, setRetrySeq] = useState(0);
  const asked = useRef(0);
  const playing = useListen((s) => s.track?.ref ?? null);

  // a filter or a search starts the list over
  const queryKey = `${show}|${dq}`;
  const [prevQueryKey, setPrevQueryKey] = useState(queryKey);
  if (prevQueryKey !== queryKey) {
    setPrevQueryKey(queryKey);
    setData(null);
    setError(null);
  }
  useEffect(() => {
    const mine = ++asked.current;
    api.playsHistory({ offset: 0, limit: PAGE, show, q: dq })
      .then((r) => mine === asked.current && setData(r))
      .catch((e) => mine === asked.current && setError(e instanceof Error ? e.message : 'Не удалось загрузить историю'));
  }, [show, dq, retrySeq]);

  const nextOffset = data?.next_offset;
  const loadMore = useCallback(async () => {
    if (nextOffset === null || nextOffset === undefined || more) return;
    const mine = asked.current;
    setMore(true);
    const r = await attempt(() => api.playsHistory({ offset: nextOffset, limit: PAGE, show, q: dq }));
    setMore(false);
    if (r && mine === asked.current) setData((prev) => (prev ? { ...r, items: [...prev.items, ...r.items], days: { ...prev.days, ...r.days } } : r));
  }, [nextOffset, more, show, dq]);
  // the next part comes as the end of the list comes into view
  const end = useRef<HTMLDivElement>(null);
  const hasList = !error && Boolean(data && data.items.length > 0);
  useEffect(() => {
    const el = end.current;
    if (!el || !hasList) return;
    const io = new IntersectionObserver((xs) => xs.some((x) => x.isIntersecting) && void loadMore(), { rootMargin: '600px' });
    io.observe(el);
    return () => io.disconnect();
  }, [hasList, loadMore]);

  const forget = async (x: HistoryItem) => {
    if (!(await attempt(() => api.forgetListen(x.uid)))) return;
    toast('Убрано из истории', 'success');
    setData((prev) => {
      if (!prev) return prev;
      const day = prev.days[x.day];
      return { ...prev, total: prev.total - 1, items: prev.items.filter((i) => i.uid !== x.uid), days: day ? { ...prev.days, [x.day]: { count: day.count - 1, ms: day.ms - x.ms } } : prev.days };
    });
  };

  const items = data?.items ?? [];
  const cascade = useCascadeOnce(items.length > 0, `${show}:${dq}`);
  const tracks = items.map(playable).filter((t): t is ListenTrack => !!t);
  const play = (x: HistoryItem) => {
    const t = playable(x);
    if (t) listen(t, tracks, 'history');
  };
  const dayGroups = groupByDay(items);

  return (
    <div>
      <ListBar plain title="История" back="/settings" search={{ found: null, open: sf.open, alone: sf.alone, show: sf.show, close: sf.close, field: sf.field(data?.total) }} />
      <div className="flex flex-wrap items-center gap-3 px-4 pb-2 lg:px-6">
        <Segmented<Show> label="Что показывать" value={show} onChange={setShow} options={SHOWS} />
        {data && data.total > 0 && <span className="ml-auto text-xs tabular-nums text-dim">{data.total.toLocaleString('ru-RU')}</span>}
      </div>

      {error ? (
        <ErrorState
          text={error}
          onRetry={() => {
            setError(null);
            setRetrySeq((n) => n + 1);
          }}
        />
      ) : !data ? (
        <SkeletonRows n={8} />
      ) : !items.length ? (
        <Empty icon="history" title={dq || show !== 'all' ? 'Ничего не нашлось' : 'Истории пока нет'} text={dq || show !== 'all' ? 'Попробуйте другой запрос или фильтр.' : 'Здесь появится всё, что вы слушаете, по порядку.'} />
      ) : (
        <div className="pb-4">
          {dayGroups.map((group) => {
            const total = data.days[group.day];
            return (
              <section key={group.day}>
                <div className="sticky top-[calc(var(--page-top)+var(--hm-page-bar-height))] z-10 bg-bg pb-1">
                  <div className="flex items-baseline justify-between px-4 pb-1.5 pt-5 lg:px-6">
                    <h2 className="text-[13px] font-semibold uppercase tracking-wide text-muted">{dayTitle(group.day)}</h2>
                    {total && <span className="text-xs text-dim">{tracksWord(total.count)} · {fmtLength(Math.round(total.ms / 1000))}</span>}
                  </div>
                  {desktop && (
                    <div className={cx(DESKTOP_COLS, 'mx-2 h-8 border-b border-line/60 px-4 text-xs text-dim')}>
                      <span>Время</span>
                      <span>Название</span>
                      <span>Откуда</span>
                      <span>Слушал</span>
                      <span />
                    </div>
                  )}
                </div>
                {group.rows.map(({ item, index }) => (
                  <HistoryRow
                    key={item.uid}
                    item={item}
                    desktop={desktop}
                    playing={playing}
                    cascade={cascadeProps(index, cascade)}
                    onPlay={play}
                    onForget={forget}
                  />
                ))}
              </section>
            );
          })}
          <div ref={end} className="flex h-12 items-center justify-center text-muted">
            {more && <Spinner size={18} />}
          </div>
        </div>
      )}
    </div>
  );
}
