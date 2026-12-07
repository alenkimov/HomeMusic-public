import { useState } from 'react';
import { api, invalidateCache } from '../api/client';
import type { ArtistPick } from '../api/types';
import { useDebounced } from '../lib/hooks';
import { isCommittedEnter } from '../lib/keys';
import { useHubQuery } from '../lib/query';
import { invalidateTrackEdited } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { attempt, toast } from '../lib/ui';
import { Icon } from './Icon';
import { Button, Checkbox, Cover, ErrorState, Segmented, Sheet, Spinner, cx } from './ui';

/** «Исполнители» of an album or a track of one's own (one with no catalog's record): who it is by, in order — an
 * artist the Hub has, or a new one it does not know yet. A catalog's release has none of this: its artists are the
 * catalog's, renamed on an artist's own page. */

type Row = ArtistPick & { key: string };

const keyOf = (name: string) => name.trim().toLocaleLowerCase('ru');
const asRow = (a: ArtistPick): Row => ({ ...a, key: a.id ? `id:${a.id}` : `new:${keyOf(a.name)}` });

function changed() {
  invalidateCache('/api/');
  invalidateTrackEdited();
}

/** A list of the artists picked: moved up and down (the first is whose it is), taken away. */
function Picked({ rows, onChange, label, first, fixed = [] }: { rows: Row[]; onChange: (rows: Row[]) => void; label: string; first?: string; fixed?: number[] }) {
  if (!rows.length) return null;
  const move = (i: number, by: number) => {
    const next = [...rows];
    const [x] = next.splice(i, 1);
    next.splice(i + by, 0, x);
    onChange(next);
  };
  const small = 'flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-dim hover:bg-fg/10 hover:text-fg disabled:opacity-30 disabled:hover:bg-transparent';
  return (
    <ul aria-label={label} className="overflow-hidden rounded-xl bg-raised">
      {rows.map((r, i) => {
        // the catalog's own: kept, first, in its order — what is added goes after them
        const kept = !!r.id && fixed.includes(r.id);
        const top = rows.filter((x) => x.id && fixed.includes(x.id)).length;
        return (
        <li key={r.key} className="flex min-h-14 items-center gap-2 border-line px-2 [&+&]:border-t">
          {kept ? (
            <span className="flex w-9 shrink-0 justify-center text-dim" title="Из каталога: не убрать и не переставить"><Icon name="lock" size={14} /></span>
          ) : (
          <span className="flex shrink-0 flex-col">
            <button type="button" className={cx(small, '!h-6')} disabled={i <= top} aria-label={`Выше: ${r.name}`} onClick={() => move(i, -1)}>
              <Icon name="chevron" size={14} className="-rotate-90" />
            </button>
            <button type="button" className={cx(small, '!h-6')} disabled={i === rows.length - 1} aria-label={`Ниже: ${r.name}`} onClick={() => move(i, 1)}>
              <Icon name="chevron" size={14} className="rotate-90" />
            </button>
          </span>
          )}
          {r.id ? <Face id={r.id} /> : <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-fg/10 text-muted"><Icon name="user" size={18} /></span>}
          <span className="min-w-0 flex-1">
            <span className="block truncate text-[15px] font-semibold">{r.name}</span>
            <span className={cx('block text-[12px]', r.id ? 'text-dim' : 'text-warn')}>
              {kept ? 'из каталога' : r.id ? (i === 0 && first ? first : 'в Хабе') : 'новый — Хаб его ещё не знал'}
            </span>
          </span>
          {kept ? <span className="w-9 shrink-0" /> : (
            <button type="button" className={small} aria-label={`Убрать: ${r.name}`} title="Убрать" onClick={() => onChange(rows.filter((x) => x.key !== r.key))}>
              <Icon name="x" size={14} />
            </button>
          )}
        </li>
        );
      })}
    </ul>
  );
}

function Face({ id }: { id: number }) {
  const photo = useHubQuery({
    queryKey: qk.catalog.artistPhoto(String(id)),
    queryFn: (signal) => api.catalogArtistPhoto(String(id), signal),
  });
  return <Cover src={photo.data?.url} size={36} round icon="user" alt="" />;
}

/** Who to add: the Hub's artists by any spelling, and — where none is called just so — a new one of that name. */
function Find({ onPick, taken, placeholder }: { onPick: (a: ArtistPick) => void; taken: Row[]; placeholder: string }) {
  const [q, setQ] = useState('');
  const asked = useDebounced(q.trim(), 200);
  const found = useHubQuery({
    queryKey: qk.catalog.artistFind(asked),
    queryFn: (signal) => api.artistFind(asked, signal),
    enabled: asked.length > 0,
  });
  const hits = (found.data ?? []).filter((a) => !taken.some((t) => t.id === a.id));
  const exact = (found.data ?? []).some((a) => keyOf(a.name) === keyOf(asked));
  const pick = (a: ArtistPick) => {
    onPick(a);
    setQ('');
  };
  const item = 'flex w-full min-h-12 items-center gap-3 rounded-lg px-2 text-left hover:bg-fg/10';
  return (
    <div>
      <label className="flex h-11 items-center gap-2 rounded-xl border border-line bg-raised px-3 focus-within:border-accent">
        <Icon name="search" size={18} className="shrink-0 text-muted" />
        <span className="sr-only">{placeholder}</span>
        <input className="min-w-0 flex-1 bg-transparent text-[15px] outline-none" placeholder={placeholder} value={q}
          onChange={(e) => setQ(e.target.value)} maxLength={300} autoComplete="off"
          onKeyDown={(e) => { if (isCommittedEnter(e) && asked && !exact && !found.loading) { e.preventDefault(); pick({ name: asked }); } }} />
        {found.loading && <Spinner size={16} />}
      </label>
      {asked && q.trim() === asked && !found.loading && (
        <ul aria-label="Найдено" className="mt-1.5 rounded-xl bg-raised p-1.5 shadow-lg">
          {hits.map((a) => (
            <li key={a.id}>
              <button type="button" className={item} onClick={() => pick({ id: a.id, name: a.name })}>
                <Face id={a.id} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[14px] font-semibold">{a.name}</span>
                  <span className="block text-[12px] text-dim">в Хабе</span>
                </span>
              </button>
            </li>
          ))}
          {!exact && !taken.some((t) => !t.id && t.key === `new:${keyOf(asked)}`) && (
            <li className={hits.length ? 'mt-1 border-t border-line pt-1' : undefined}>
              <button type="button" className={item} onClick={() => pick({ name: asked })}>
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-accent text-on-accent"><Icon name="plus" size={16} /></span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[14px] font-semibold">Новый исполнитель «{asked}»</span>
                  <span className="block text-[12px] text-dim">Хаб его не знает — заведёт</span>
                </span>
              </button>
            </li>
          )}
        </ul>
      )}
    </div>
  );
}

const picks = (rows: Row[]): ArtistPick[] => rows.map((r) => (r.id ? { id: r.id, name: r.name } : { name: r.name }));

export function AlbumArtists({ albumId, onClose }: { albumId: number; onClose: () => void }) {
  const res = useHubQuery({
    queryKey: qk.catalog.albumArtists(albumId),
    queryFn: (signal) => api.albumArtists(albumId, signal),
  });
  const [rows, setRows] = useState<Row[] | null>(null);
  const [tracks, setTracks] = useState(true);
  const [busy, setBusy] = useState(false);
  const shown = rows ?? res.data?.artists.map(asRow) ?? [];
  const same = !!res.data && shown.map((r) => r.key).join() === res.data.artists.map((a) => `id:${a.id}`).join();
  const save = async () => {
    setBusy(true);
    const ok = await attempt(() => api.setAlbumArtists(albumId, picks(shown), tracks));
    setBusy(false);
    if (!ok) return;
    changed();
    toast('Исполнители альбома изменены у всех', 'success');
    onClose();
  };
  return (
    <Sheet open onClose={onClose} title="Исполнители альбома" footer={res.data && (
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>Отмена</Button>
        <Button busy={busy} disabled={same || !shown.length} onClick={() => void save()}>Сохранить</Button>
      </div>
    )}>
      {res.error ? <ErrorState text={res.error} onRetry={() => res.reload()} /> : !res.data ? (
        <div className="flex justify-center py-10"><Spinner className="text-accent" /></div>
      ) : (
        <div className="space-y-3.5">
          <p className="text-[13px] text-muted">«{res.data.title}» · свой альбом. Первый — главный исполнитель: под ним альбом лежит в библиотеке.</p>
          <Picked rows={shown} onChange={setRows} label="Исполнители альбома" first="главный · в Хабе" />
          <Find placeholder="Добавить исполнителя" taken={shown} onPick={(a) => setRows([...shown, asRow(a)])} />
          {res.data.tracks > 0 && (
            <div>
              <Checkbox checked={tracks} onChange={setTracks} label="И у треков альбома" />
              <p className="pl-8 text-[12px] text-dim">у {res.data.tracks}, где исполнитель тот же, что у альбома; гостей треков не трогает</p>
            </div>
          )}
          {!shown.length && <p className="text-[13px] text-warn">Нужен хотя бы один исполнитель</p>}
        </div>
      )}
    </Sheet>
  );
}

export function TrackArtists({ trackId, onClose }: { trackId: number; onClose: () => void }) {
  const res = useHubQuery({
    queryKey: qk.catalog.trackArtists(String(trackId)),
    queryFn: (signal) => api.trackArtists(trackId, signal),
  });
  const [main, setMain] = useState<Row[] | null>(null);
  const [feat, setFeat] = useState<Row[] | null>(null);
  const [as, setAs] = useState<'main' | 'feat'>('main');
  const [busy, setBusy] = useState(false);
  const shownMain = main ?? res.data?.artists.map(asRow) ?? [];
  const shownFeat = feat ?? res.data?.feat.map(asRow) ?? [];
  const keys = (rows: Row[]) => rows.map((r) => r.key).join();
  const same = !!res.data && keys(shownMain) === res.data.artists.map((a) => `id:${a.id}`).join()
    && keys(shownFeat) === res.data.feat.map((a) => `id:${a.id}`).join();
  const line = shownMain.map((r) => r.name).join(', ') + (shownFeat.length ? ` feat. ${shownFeat.map((r) => r.name).join(', ')}` : '');
  const save = async () => {
    setBusy(true);
    const ok = await attempt(() => api.setTrackArtists(trackId, picks(shownMain), picks(shownFeat)));
    setBusy(false);
    if (!ok) return;
    changed();
    toast('Исполнители трека изменены у всех', 'success');
    onClose();
  };
  const heading = 'pb-1.5 text-[12px] font-semibold uppercase tracking-wide text-muted';
  return (
    <Sheet open onClose={onClose} title="Исполнители трека" footer={res.data && (
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>Отмена</Button>
        <Button busy={busy} disabled={same || !shownMain.length} onClick={() => void save()}>Сохранить</Button>
      </div>
    )}>
      {res.error ? <ErrorState text={res.error} onRetry={() => res.reload()} /> : !res.data ? (
        <div className="flex justify-center py-10"><Spinner className="text-accent" /></div>
      ) : (
        <div className="space-y-3.5">
          <p className="text-[13px] text-muted">«{res.data.title}»{res.data.fixed.length ? '' : ' · свой трек'}{res.data.album_title ? ` из альбома «${res.data.album_title}»` : ''}</p>
          <section>
            <h3 className={heading}>Исполнители</h3>
            {shownMain.length ? <Picked rows={shownMain} onChange={setMain} label="Исполнители" fixed={res.data.fixed} /> : <p className="text-[13px] text-warn">Нужен хотя бы один исполнитель</p>}
            {res.data.fixed.length > 0 && <p className="pt-1.5 text-[12px] text-dim">Исполнители из каталога закреплены. К ним можно добавить соавтора или гостя — например, того, кто указан только в «[Prod. …]».</p>}
          </section>
          {shownFeat.length > 0 && (
            <section>
              <h3 className={heading}>При участии (feat.)</h3>
              <Picked rows={shownFeat} onChange={setFeat} label="При участии" />
            </section>
          )}
          <div className="space-y-2">
            <Segmented<'main' | 'feat'> label="Добавлять как" value={as} onChange={setAs}
              options={[{ value: 'main', label: 'Исполнителя' }, { value: 'feat', label: 'Гостя (feat.)' }]} />
            <Find placeholder={as === 'main' ? 'Добавить исполнителя' : 'Добавить гостя'} taken={[...shownMain, ...shownFeat]}
              onPick={(a) => (as === 'main' ? setMain([...shownMain, asRow(a)]) : setFeat([...shownFeat, asRow(a)]))} />
          </div>
          <div className="rounded-xl bg-raised px-3.5 py-3">
            <p className="text-[12px] text-dim">Так трек будет назван в плеерах и файлах</p>
            <p className="text-[15px] font-semibold">{line || '—'} — {res.data.title}</p>
          </div>
        </div>
      )}
    </Sheet>
  );
}
