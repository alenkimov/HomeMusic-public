import { useState } from 'react';
import { api } from '../api/client';
import type { AlbumEditionOut, AlbumEditionTrack, AlbumOut } from '../api/types';
import { fmtDuration, tracksWord, yearOf } from '../lib/format';
import { useDebounced } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useSession } from '../lib/session';
import { attempt } from '../lib/ui';
import { SearchPill } from './SearchPill';
import { ServiceIcon, serviceName } from './ServiceBadge';
import { Button, Cover, ErrorState, Loading, Sheet } from './ui';

type Choice = {
  ref: string;
  title: string;
  artist: string;
  year?: number | string | null;
  cover?: string | null;
  count?: number | null;
  sources?: string[];
  date?: string | null;
};

export function EditionDetails({ album }: { album: Omit<Choice, 'ref'> }) {
  const date = album.date ? new Date(album.date).toLocaleDateString('ru-RU', { month: 'long', year: 'numeric', day: 'numeric' }) : album.year;
  return (
    <>
      <Cover src={album.cover} size={48} icon="disc" />
      <span className="min-w-0 flex-1 text-left">
        <span className="block truncate font-semibold">{album.title}</span>
        <span className="block truncate text-xs text-muted">
          {[album.artist, date, album.count != null ? tracksWord(album.count) : null].filter(Boolean).join(' · ')}
        </span>
      </span>
    </>
  );
}

export function EditionSources({ links = [], sources = [] }: {
  links?: AlbumEditionOut['links'];
  sources?: string[];
}) {
  return <div className="flex flex-wrap gap-2 text-xs">
    {links.map((link, index) => {
      const repeats = links.filter((item) => item.service === link.service);
      const number = repeats.length > 1 ? ` ${links.slice(0, index + 1).filter((item) => item.service === link.service).length}` : '';
      return <a key={link.url} href={link.url} target="_blank" rel="noreferrer"
        className="inline-flex items-center gap-1 rounded-full bg-raised px-2 py-1 hover:bg-hover">
        <ServiceIcon service={link.service} size={14} /> {serviceName(link.service)}{number}
      </a>;
    })}
    {sources.filter((service) => !links.some((link) => link.service === service)).map((service) =>
      <span key={service} className="inline-flex items-center gap-1 px-2 py-1">
        <ServiceIcon service={service} size={14} /> {serviceName(service)}
      </span>)}
  </div>;
}

function EditionTracks({ tracks }: { tracks: AlbumEditionTrack[] }) {
  const multiDisc = tracks.some((track) => (track.disc_no ?? 1) > 1);
  return tracks.length ? <ol className="mt-2 max-h-80 divide-y divide-line overflow-auto text-sm">
    {tracks.map((track, i) => <li key={i} className="flex items-start gap-2 py-1.5">
      <span className="shrink-0 tabular-nums text-dim">{multiDisc ? `${track.disc_no ?? 1}.` : ''}{track.track_no ?? i + 1}</span>
      <span className="min-w-0 flex-1 break-words">{track.title}</span>
      {track.additional && <span className="shrink-0 text-xs text-accent">Доп. трек</span>}
      {track.duration_s != null && <span className="shrink-0 tabular-nums text-muted">{fmtDuration(track.duration_s)}</span>}
    </li>)}
  </ol> : <p className="mt-2 text-sm text-muted">Треклист недоступен</p>;
}

export function EditionPreview({ release, compareWith, label = 'Треклист' }: { release: string; compareWith?: number; label?: string }) {
  const [open, setOpen] = useState(false);
  const res = useHubQuery({
    queryKey: qk.catalog.albumEditions(release, compareWith),
    queryFn: (signal) => api.albumEditions(release, signal, compareWith),
    enabled: open,
  });
  const reference = useHubQuery({
    queryKey: qk.catalog.albumEditions(String(compareWith)),
    queryFn: (signal) => api.albumEditions(String(compareWith), signal),
    enabled: open && compareWith != null,
  });
  const edition = res.data?.find((row) => String(row.release_id) === release) ?? res.data?.[0];
  const original = reference.data?.find((row) => row.release_id === compareWith) ?? reference.data?.[0];
  const error = res.error || reference.error;
  return <details className={open && compareWith != null ? 'basis-full' : undefined} onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary className="w-fit cursor-pointer py-1 text-xs text-muted hover:text-fg">{label}</summary>
    {!open ? null : error ? <ErrorState text={error} onRetry={() => { res.reload(); if (compareWith != null) reference.reload(); }} />
      : compareWith != null ? edition && original ? <div className="mt-2 grid gap-3 sm:grid-cols-2">
        {[original, edition].map((row, i) => <section key={`${row.release_id}:${i}`} className="min-w-0 rounded-lg bg-raised/60 p-2">
          <h4 className="text-xs font-semibold">{row.title}</h4>
          <EditionTracks tracks={row.tracks} />
        </section>)}
      </div> : <Loading /> : edition ? <EditionTracks tracks={edition.tracks} /> : <Loading />}
  </details>;
}

export function AlbumEditions({ album, onClose, onMerged }: { album: AlbumOut; onClose: () => void; onMerged: (id: number) => void }) {
  const canAdd = useSession().me.is_admin;
  const ref = String(album.release_id ?? album.ref);
  const editions = useHubQuery({
    queryKey: qk.catalog.albumEditions(ref),
    queryFn: (signal) => api.albumEditions(ref, signal),
  });
  const [search, setSearch] = useState(false);
  const [query, setQuery] = useState(album.title);
  const [picked, setPicked] = useState<Choice | null>(null);
  const [busy, setBusy] = useState(false);
  const q = useDebounced(query.trim(), 300);
  const results = useHubQuery({
    queryKey: qk.search.albumSearch(`${album.ref}:${q}`),
    queryFn: async (signal): Promise<Choice[]> => {
    const [catalog, library] = await Promise.all([api.searchAlbums(q, signal), api.searchLibraryAlbums(q, signal)]);
    const found = catalog.albums.filter((a) => a.ref !== album.ref && (
      album.release_id == null || a.release_id !== album.release_id
    ));
    const represented = new Set(found.map((a) => a.library_album_id));
    return [
      ...found.map((a) => ({
        ref: String(a.release_id ?? a.ref), title: a.title, artist: a.artist, year: yearOf(a),
        cover: a.cover_small_url ?? a.cover_url, count: a.nb_tracks, sources: a.found_in,
      })),
      ...library.filter((a) => a.id !== album.library_album_id && !represented.has(a.id)).map((a) => ({
        ref: `lib:${a.id}`, title: a.title, artist: a.album_artist, year: a.year, cover: a.cover_url, count: a.track_count,
      })),
    ];
    },
    enabled: canAdd && search && q.length >= 2,
  });

  const merge = async () => {
    if (!picked || busy) return;
    setBusy(true);
    const result = await attempt(() => api.addAlbumEdition(ref, picked.ref), 'Релизы объединены');
    setBusy(false);
    if (!result) return;
    setPicked(null);
    setSearch(false);
    editions.reload(true);
    onMerged(result.release_id);
  };

  return (
    <Sheet open wide title="Слияние" onClose={() => { if (!busy) onClose(); }}
      footer={canAdd && picked && <div className="flex items-center justify-between gap-3">
        <span className="min-w-0 truncate text-sm text-muted">{picked.title}</span>
        <Button busy={busy} onClick={() => void merge()}>Объединить</Button>
      </div>}>
      {editions.loading && !editions.data && <Loading />}
      {editions.error && <ErrorState text={editions.error} onRetry={() => editions.reload()} />}
      <ul className="divide-y divide-line">
        {editions.data?.map((row, i) => <li key={row.release_id} className="py-2">
          <div className="flex items-center gap-3">
            <EditionDetails album={{ title: row.title, artist: row.artist, cover: row.cover_url, year: row.year, date: row.release_date, count: row.track_count }} />
            {i === 0 && <span className="shrink-0 text-xs text-muted">Основной</span>}
            {row.attached && <span className="shrink-0 text-xs text-muted">{row.record_type === 'ep' ? 'EP' : 'Сингл'}</span>}
          </div>
          <div className="ml-[3.75rem] mt-1 space-y-1">
            <EditionSources links={row.links} sources={row.sources} />
            <details>
              <summary className="w-fit cursor-pointer py-1 text-xs text-muted hover:text-fg">Треклист</summary>
              <EditionTracks tracks={row.tracks} />
            </details>
          </div>
        </li>)}
      </ul>
      {canAdd && (!search ? <Button variant="secondary" className="mt-4" onClick={() => setSearch(true)}>Добавить релиз</Button> : (
        <div className="mt-4 border-t border-line pt-4">
          <SearchPill
            size="md"
            autoFocus
            value={query}
            onChange={(next) => {
              setQuery(next);
              setPicked(null);
            }}
            placeholder="Название или исполнитель"
            ariaLabel="Найти релиз для слияния"
          />
          {query.trim().length >= 2 && (results.loading || query.trim() !== q ? <Loading /> : results.error ? <ErrorState text={results.error} onRetry={() => results.reload()} /> :
            <ul className="mt-2">
              {results.data?.map((choice) => <li key={choice.ref}>
                <button type="button" aria-pressed={picked?.ref === choice.ref} onClick={() => setPicked(choice)} disabled={busy}
                  className="flex w-full items-center gap-3 rounded-lg px-2 py-2 hover:bg-hover aria-pressed:bg-accent/15">
                  <EditionDetails album={choice} />
                  {choice.sources?.map((service) => <ServiceIcon key={service} service={service} size={15} />)}
                </button>
              </li>)}
            </ul>
          )}
          {picked && <div className="mt-2 px-2">
            <EditionPreview key={picked.ref} release={picked.ref} compareWith={album.release_id ?? undefined} />
          </div>}
          {q.length >= 2 && query.trim() === q && !results.loading && !results.error && results.data?.length === 0 &&
            <p className="py-3 text-sm text-muted">Релизы не найдены</p>}
        </div>
      ))}
    </Sheet>
  );
}
