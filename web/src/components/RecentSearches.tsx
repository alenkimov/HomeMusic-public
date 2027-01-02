import { useEffect, useState } from 'react';
import { api, errorMessage } from '../api/client';
import type { SearchRecent } from '../api/types';
import { useHubEvent } from '../lib/events';
import { listen, useListen, useTrackListenPhase } from '../lib/listen';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { playCatalogAlbum } from '../lib/quickPlay';
import { onHubBack } from '../lib/reach';
import { matchPath, navigate } from '../lib/router';
import { Icon } from './Icon';
import { LikeButton } from './LikeButton';
import { SaveButton } from './PlaylistsButton';
import { TrackTitle } from './TrackTitle';
import { Button, Cover, Empty, ErrorState, IconButton, Notice, PlayingBars, SectionTitle, SkeletonRows, Spinner, cx } from './ui';

const RECENT_KIND: Record<SearchRecent['kind'], string> = {
  query: 'Запрос',
  track: 'Трек',
  album: 'Альбом',
  artist: 'Исполнитель',
};

/** «Недавнее»: what was opened from the results (with its picture; a tap opens it again) and the queries asked for
 * (a tap searches again). × takes a line out. */
export function RecentSearches({ onPick }: { onPick: (q: string) => void }) {
  const res = useHubQuery({ queryKey: qk.search.history(), queryFn: (s) => api.searchHistory(s), keep: 'search-history' });
  const { reload } = res;
  const [expanded, setExpanded] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [clearError, setClearError] = useState<string>();
  useHubEvent('search_history', () => reload(true));
  useHubEvent('reconnect', () => reload(true));
  useEffect(() => {
    const wake = () => { if (document.visibilityState === 'visible') reload(true); };
    document.addEventListener('visibilitychange', wake);
    window.addEventListener('hm:resume', wake);
    const offBack = onHubBack(wake);
    return () => {
      document.removeEventListener('visibilitychange', wake);
      window.removeEventListener('hm:resume', wake);
      offBack();
    };
  }, [reload]);

  const clear = async () => {
    setClearing(true);
    setClearError(undefined);
    const previous = res.data;
    res.setData({ items: [] });
    try {
      await api.clearSearchHistory();
    } catch (e) {
      if (previous) res.setData(previous);
      setClearError(`Не удалось очистить историю. ${errorMessage(e)}`);
    } finally {
      setClearing(false);
    }
  };

  const forget = (key: string) => {
    res.setData((prev) => (prev ? { items: prev.items.filter((x) => x.key !== key) } : prev));
    api.forgetSearch(key).catch((e) => {
      setClearError(`Не удалось убрать из недавнего. ${errorMessage(e)}`);
      res.reload(true);
    });
  };

  const recent = res.data?.items ?? [];
  if (!res.data && res.loading) return <SkeletonRows n={3} />;
  if (res.error && !recent.length) return <ErrorState text={res.error} onRetry={() => res.reload()} />;
  if (!recent.length) {
    return <Empty icon="search" title="Что будем слушать?" text="Введите название, имя исполнителя или вставьте ссылку Spotify." />;
  }
  return (
    <div>
      <SectionTitle
        right={
          <Button
            small
            variant="ghost"
            disabled={clearing}
            onClick={() => void clear()}
          >
            Очистить
          </Button>
        }
      >
        Недавнее
      </SectionTitle>
      {(clearError || res.error) && <div className="px-4 pb-3"><Notice>{clearError || res.error}</Notice></div>}
      <ul id="recent-searches-list">
        {(expanded ? recent : recent.slice(0, 8)).map((r) => (
          <RecentSearchItem key={r.key} item={r} onPick={onPick} onForget={() => forget(r.key)} />
        ))}
      </ul>
      {recent.length > 8 && (
        <div className="px-4 py-2">
          <Button variant="ghost" aria-expanded={expanded} aria-controls="recent-searches-list" onClick={() => setExpanded((v) => !v)}>
            {expanded ? 'Свернуть' : 'Показать ещё'}
          </Button>
        </div>
      )}
    </div>
  );
}

function RecentSearchItem({ item: r, onPick, onForget }: { item: SearchRecent; onPick: (q: string) => void; onForget: () => void }) {
  const [playBusy, setPlayBusy] = useState(false);
  const albumRef = r.kind === 'album' ? (r.ref || (r.link ? matchPath('/album/:ref', r.link)?.ref : null) || null) : null;
  const trackRef = r.kind === 'track' ? r.ref : null;
  const canPlay = !!(albumRef || trackRef);
  const trackPhase = useTrackListenPhase(trackRef ?? '');
  const activePhase = trackRef ? trackPhase : null;
  const current = useListen((s) => Boolean(trackRef && s.track?.ref === trackRef));
  const waiting = playBusy || activePhase === 'resolving' || activePhase === 'loading';
  const playing = activePhase === 'playing';

  const handlePlay = async () => {
    if (playBusy) return;
    if (trackRef) {
      listen({ ref: trackRef, title: r.title, artist: r.subtitle ?? '', cover_url: r.cover_url ?? undefined });
      return;
    }
    if (albumRef) {
      setPlayBusy(true);
      try {
        await playCatalogAlbum(albumRef, r.link ?? undefined);
      } finally {
        setPlayBusy(false);
      }
    }
  };

  const handleRowClick = () => {
    if (trackRef) {
      void handlePlay();
      return;
    }
    if (r.link) navigate(r.link);
    else onPick(r.title);
  };

  return (
    <li className="group relative flex items-center rounded-lg pr-3 transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11]">
      <button
        type="button"
        aria-busy={waiting || undefined}
        className="flex min-h-16 min-w-0 flex-1 items-center gap-3 py-2 pl-4 text-left transition-transform duration-150 active:scale-[0.99]"
        onClick={handleRowClick}
      >
        {r.kind === 'query' ? (
          <span className="flex h-12 w-12 shrink-0 items-center justify-center text-dim">
            <Icon name="search" size={18} />
          </span>
        ) : (
          <Cover src={r.cover_url} size={48} round={r.kind === 'artist'} icon={r.kind === 'artist' ? 'user' : r.kind === 'album' ? 'disc' : 'note'} alt="" />
        )}
        <span className="min-w-0 flex-1">
          <span className="flex min-w-0 items-center gap-1.5">
            {current && <PlayingBars on={playing} />}
            <span className={cx('min-w-0 flex-1 truncate text-[15px]', current && 'font-semibold text-accent', waiting && !current && 'text-accent')}>
              <TrackTitle title={r.title} track={r.kind === 'track' ? r : undefined} />
            </span>
          </span>
          <span className="block truncate text-[13px] text-muted">{[RECENT_KIND[r.kind], r.subtitle].filter(Boolean).join(' · ')}</span>
        </span>
      </button>
      {canPlay && (
        <button
          type="button"
          aria-label={`Слушать: ${r.title}`}
          title={`Слушать: ${r.title}`}
          aria-busy={waiting || undefined}
          disabled={playBusy}
          onClick={(e) => { e.stopPropagation(); void handlePlay(); }}
          className={cx(
            'group/play absolute left-4 top-1/2 flex h-12 w-12 -translate-y-1/2 items-center justify-center rounded-md bg-black/60 text-white transition-[opacity,background-color] duration-150 hover:bg-black/75 focus-visible:opacity-100',
            waiting ? 'opacity-100' : 'opacity-0 group-hover:opacity-100',
          )}
        >
          {waiting ? (
            <Spinner size={18} />
          ) : (
            <Icon name={current && playing ? 'pause' : 'play'} size={20} filled className="transition-transform duration-150 group-active/play:scale-90" />
          )}
        </button>
      )}
      {albumRef && (
        <LikeButton
          targetType="album"
          refId={albumRef}
          title={r.title}
          size={19}
          data={{ title: r.title, artist: r.subtitle ?? '', cover_url: r.cover_url }}
          className="!h-10 !w-10"
        />
      )}
      {trackRef && (
        <SaveButton
          refId={trackRef}
          title={r.title}
          size={19}
          data={{ ref: trackRef, title: r.title, artist: r.subtitle ?? '', cover_url: r.cover_url }}
          className="!h-10 !w-10"
        />
      )}
      <IconButton icon="x" size={16} label={`Убрать из недавнего: ${r.title}`} onClick={onForget} className="!h-10 !w-10 text-dim hover:text-fg" />
    </li>
  );
}
