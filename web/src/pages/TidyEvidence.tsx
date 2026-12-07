import { useEffect, useState } from 'react';
import { api } from '../api/client';
import { EditionDetails, EditionPreview, EditionSources } from '../components/AlbumEditions';
import { Cover, Empty, ErrorState, SkeletonRows } from '../components/ui';
import { useHubEvent } from '../lib/events';
import { useDebounced } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, albumPath, artistPath } from '../lib/router';

export function WaitingForEvidence() {
  const [query, setQuery] = useState('');
  const q = useDebounced(query.trim(), 250);
  const search = q.length >= 2 ? q : '';
  const res = useHubQuery({
    queryKey: qk.tidy.waiting(search),
    queryFn: (signal) => api.tidyWaiting(search, signal),
  });
  const { reload } = res;
  useHubEvent('tidy', () => reload(true));
  useHubEvent('artist', () => reload(true));
  useEffect(() => {
    const timer = window.setInterval(() => reload(true), 15_000);
    return () => window.clearInterval(timer);
  }, [reload]);

  return (
    <div className="mx-4 mt-4 max-w-4xl lg:mx-6">
      <input aria-label="Найти недостающий треклист" type="search" value={query} onChange={(e) => setQuery(e.target.value)}
        placeholder="Найти недостающий треклист" className="input w-full max-w-lg" />
      {res.error ? <ErrorState text={res.error} onRetry={() => res.reload()} />
      : !res.data || (query.trim().length >= 2 && query.trim() !== q) ? <SkeletonRows n={4} />
      : !res.data.length ? <Empty icon="check" title={search ? 'Недостающие треклисты не найдены' : 'Сейчас ничего не ждёт данных'} />
      : <ul className="mt-3 divide-y divide-line rounded-2xl bg-surface">
      {res.data.map((item) => {
        const to = item.kind === 'artist' ? `${artistPath({ ref: '', hub_artist_id: item.id })}/discography`
          : item.kind === 'release' ? albumPath({ ref: '', release_id: item.id })
          : item.kind === 'spotify' ? '/integrations' : undefined;
        const body = <>
          <Cover src={item.cover} size={44} round={item.kind === 'artist'}
            icon={item.kind === 'artist' ? 'user' : item.kind === 'spotify' ? 'link' : item.kind === 'lyrics' ? 'lyrics' : 'disc'} />
          <span className="min-w-0 flex-1">
            <span className="block break-words font-semibold">{item.title}</span>
            {item.artist && <span className="block truncate text-xs text-muted">{item.artist}</span>}
            <span className="mt-1 block text-xs text-warn">{item.reason}</span>
          </span>
        </>;
        const classes = 'flex items-center gap-3 px-3 py-2.5 sm:px-4';
        return <li key={`${item.kind}:${item.id}`}>
          {to ? <Link to={to} className={`${classes} hover:bg-hover`}>{body}</Link> : <div className={classes}>{body}</div>}
        </li>;
      })}
      </ul>}
    </div>
  );
}

const SOURCES: Record<string, string> = { musicbrainz: 'MusicBrainz', itunes: 'iTunes', yandex: 'Яндекс Музыка' };

export function AlbumEvidencePanel() {
  const [query, setQuery] = useState('');
  const q = useDebounced(query.trim(), 250);
  const res = useHubQuery({
    queryKey: qk.tidy.evidence(q),
    queryFn: (signal) => api.tidyAlbumEvidence(q, signal),
    enabled: q.length >= 2,
  });
  useHubEvent('tidy', () => { if (q.length >= 2) res.reload(true); });
  return (
    <section className="px-4 pt-4 lg:px-6">
      <label className="block max-w-lg text-sm font-semibold">
        Проверить альбом
        <input aria-label="Название альбома" type="search" value={query} onChange={(e) => setQuery(e.target.value)}
          placeholder="Название альбома" className="input mt-2 w-full" />
      </label>
      {query.trim().length >= 2 && (query.trim() !== q || res.loading ? <SkeletonRows n={2} />
        : res.error ? <ErrorState text={res.error} onRetry={() => res.reload()} />
        : !res.data?.length ? <p className="pt-3 text-sm text-muted">Альбомы не найдены</p>
        : <ul className="mt-3 space-y-3">
          {res.data.map((album) => <li key={album.id} className="rounded-2xl bg-surface p-3 sm:p-4">
            <Link to={albumPath({ ref: '', release_id: album.id })} className="flex items-center gap-3 hover:underline">
              <EditionDetails album={{ ...album, count: album.track_count }} />
            </Link>
            {album.track_count == null && <p className="mt-2 text-xs text-warn">Треклист недоступен</p>}
            <div className="mt-3 space-y-2">
              <p className="text-xs font-semibold text-muted">{album.editions.length > 1 ? 'Связанные издания' : 'Отдельный релиз'}</p>
              {album.editions.map((edition, index) => <div key={edition.id} className="rounded-lg bg-raised/60 px-3 py-2">
                <p className="break-words text-sm font-medium">{edition.title}
                  {index === 0 && album.editions.length > 1 && <span className="ml-2 text-xs text-muted">Основное издание</span>}
                </p>
                <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
                  <EditionSources links={edition.links} sources={edition.sources} />
                  <EditionPreview release={String(edition.id)} />
                </div>
              </div>)}
            </div>
            {album.corrections.length > 0 && <ul className="mt-3 divide-y divide-line">
              {album.corrections.map((c) => <li key={`${c.ref}:${c.field}`} className="py-2 text-xs text-muted">
                <p className="font-semibold text-info">{c.field === 'edition_date' ? 'Дата издания' : 'Название записи'} · {c.title}</p>
                <p className="my-1 break-words"><del>{c.before}</del> <span aria-hidden="true">→</span> <span className="text-fg">{c.value}</span></p>
                <p>{c.reason}</p>
                {/^https?:\/\//i.test(c.url) && <a className="mt-1 inline-block underline" href={c.url} target="_blank" rel="noreferrer">{SOURCES[c.source] ?? 'Источник'}</a>}
              </li>)}
            </ul>}
          </li>)}
        </ul>)}
    </section>
  );
}
