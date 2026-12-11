import { useEffect, useRef, useState } from 'react';
import { api } from '../api/client';
import type { CoverInfo, TrackOut, UploadOut } from '../api/types';
import { Chip } from '../components/Chip';
import { Icon } from '../components/Icon';
import { TrackTitle, VersionBadge } from '../components/TrackTitle';
import { listenTrack } from '../components/catalog';
import { Button, Cover, Field, IconButton, Sheet, Spinner, cx } from '../components/ui';
import { fmtDuration, pictureWords, plural, tracksWord } from '../lib/format';
import { useDebounced } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { isCommittedEnter } from '../lib/keys';
import { listen, useListen } from '../lib/listen';
import { openTagsPick, tagLabel, useTags } from '../lib/tags';
import { useVersionLabel, type VersionIdentity } from '../lib/versionLabels';
import { usesCatalog, type AlbumChoice, type Group, type Picture, type RowState } from './uploadModel';

/** What the catalog's picture of a record is — fetched by the Hub to be measured, a few at a time, once each. */
const measured = new Map<number, Promise<CoverInfo | null>>();
let measuring: Promise<unknown> = Promise.resolve();
function useCatalogCover(upload: number | null): CoverInfo | null {
  const [info, setInfo] = useState<CoverInfo | null>(null);
  useEffect(() => {
    if (upload === null) return;
    let alive = true;
    let p = measured.get(upload);
    if (!p) {
      p = (measuring = measuring.then(() =>
        api.uploadCatalogCover(upload).catch((e) => {
          console.debug('upload catalog cover measure failed', e);
          return null;
        }),
      )) as Promise<CoverInfo | null>;
      measured.set(upload, p);
    }
    void p.then((v) => alive && setInfo(v));
    return () => {
      alive = false;
    };
  }, [upload]);
  return info;
}

/** The two steps of bringing music in, over both of their pages: where one is. */
export function Steps({ at }: { at: 1 | 2 }) {
  const step = (n: 1 | 2, label: string) => (
    <span className={cx('flex items-center gap-2', at === n ? 'font-semibold text-fg' : 'text-muted')}>
      <span className={cx('flex h-6 w-6 items-center justify-center rounded-full text-xs', at === n ? 'bg-accent text-on-accent' : 'bg-fg/10')}>{at > n ? <Icon name="check" size={13} /> : n}</span>
      {label}
    </span>
  );
  return (
    <div className="flex flex-wrap items-center gap-3 px-4 pb-3 text-sm lg:px-6" aria-label="Шаги">
      {step(1, 'Данные и обложки')}
      <span className="h-px w-8 bg-line" aria-hidden="true" />
      {step(2, 'Качество звука')}
    </div>
  );
}

/** The head of an album, as an album's page has it: the cover, over the name the word «Альбом» or «Сингл», under
 * it whose it is and the year. */
export function AlbumHead({ g, now, confirmed, name, versionTrack, onChoose, shown, canLink, onUnlink, onLink }: { g: Group; now: { title: string; artist: string; year: string; cover: Picture | null }; confirmed: boolean; name: string; versionTrack?: VersionIdentity | null; onChoose: (patch: AlbumChoice) => void; shown: number; canLink: boolean; onUnlink: () => void; onLink: () => void }) {
  const [open, setOpen] = useState(false); // the other covers are laid out
  const linked = !!g.release;
  const kind = g.single ? 'Сингл' : 'Альбом';
  const input = (field: 'title' | 'artist' | 'year', label: string, value: string, variants: string[], className: string) => (
    <>
      <input
        key={`${field}:${value}`}
        className={cx('input !h-9 min-w-0 !py-1', className)}
        list={`${g.key}:${field}`}
        inputMode={field === 'year' ? 'numeric' : undefined}
        placeholder={label}
        aria-label={label}
        defaultValue={value}
        onBlur={(e) => {
          const v = field === 'year' ? e.target.value.replace(/\D/g, '').slice(0, 4) : e.target.value.trim();
          if (v !== value) onChoose({ [field]: v && v !== g[field] ? v : undefined });
        }}
        onKeyDown={(e) => isCommittedEnter(e) && (e.target as HTMLInputElement).blur()}
      />
      {/* what the files say otherwise: offered as the field is typed in */}
      <datalist id={`${g.key}:${field}`}>{variants.filter((v) => v !== value).map((v) => <option key={v} value={v} />)}</datalist>
    </>
  );
  const many = g.pictures.length > 1;
  return (
    <div className="flex flex-wrap items-start gap-x-4 gap-y-2 rounded-t-2xl border-b border-line/60 bg-fg/[0.04] px-4 py-3">
      {g.pictures.length > 0 && (
        <div className="flex items-start gap-2">
          {open && many ? (
            <>
              {g.pictures.map((p) => (
                <PictureOption key={p.key} p={p} on={now.cover?.key === p.key} onClick={() => { onChoose({ cover: p.key }); setOpen(false); }} />
              ))}
              <button type="button" aria-label="Свернуть обложки" title="Свернуть" onClick={() => setOpen(false)} className="mt-9 flex h-7 w-7 items-center justify-center rounded-full text-dim hover:bg-fg/10 hover:text-fg">
                <Icon name="chevron" size={14} className="rotate-180" />
              </button>
            </>
          ) : (
            now.cover && <PictureOption p={now.cover} on={false} badge={many ? `${g.pictures.indexOf(now.cover) + 1} из ${g.pictures.length}` : undefined} onClick={many ? () => setOpen(true) : undefined} />
          )}
        </div>
      )}
      <div className="min-w-0 flex-1 basis-64">
        <div className="flex items-center gap-2 text-xs text-muted">
          <span>{confirmed ? kind : g.single ? 'Без альбома' : 'Альбом из тегов'}</span>
          {!linked && !g.single && (
            <label className="inline-flex items-center gap-1">
              <input type="checkbox" checked={confirmed} onChange={(e) => onChoose({ confirmed: e.target.checked })} />
              Сохранить в этот альбом
            </label>
          )}
        </div>
        {linked || g.single ? (
          <div className="flex min-w-0 items-center gap-1">
            <h3 className="min-w-0 truncate text-xl font-bold"><TrackTitle title={name || 'без названия'} track={versionTrack} /></h3>
            {/* the release the catalog took it for: its page, in a tab of its own — the choices made here stay */}
            {linked && g.release?.match?.album_ref && (
              <a href={`#/album/${encodeURIComponent(g.release.match.album_ref)}`} target="_blank" rel="noreferrer" aria-label={`${kind} в каталоге`} title={`${kind} в каталоге`} className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-info hover:bg-fg/10">
                <Icon name="external" size={16} />
              </a>
            )}
            {linked && (
              <button type="button" aria-label="Открепить от каталога" title="Открепить от каталога: это другая запись — название, исполнителя и год впишу сам" onClick={onUnlink} className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-dim hover:bg-fg/10 hover:text-fg">
                <Icon name="unlink" size={16} />
              </button>
            )}
          </div>
        ) : (
          <div className="pt-0.5">{input('title', 'Название альбома', now.title, g.titles, 'w-full max-w-md text-[15px] font-semibold')}</div>
        )}
        {linked ? (
          <p className="truncate pt-0.5 text-sm text-muted">{[now.artist || 'исполнитель не указан', now.year].filter(Boolean).join(' · ')}</p>
        ) : (
          <div className="flex max-w-md gap-2 pt-1.5">
            {input('artist', 'Исполнитель альбома', now.artist, g.artists, 'flex-1 text-sm')}
            {input('year', 'Год', now.year, g.years, 'w-20 text-sm')}
          </div>
        )}
        <p className="flex flex-wrap items-center gap-x-1.5 pt-1.5 text-[11px] text-dim">
          {linked ? (
            <><Icon name="link" size={12} /> данные каталога</>
          ) : canLink ? (
            <>
              <Icon name="unlink" size={12} /> не из каталога ·
              <button type="button" className="text-info hover:underline" onClick={onLink}>привязать обратно</button>
            </>
          ) : (
            'в каталоге не найден'
          )}
          {shown < g.files.length ? ` · показано ${shown} из ${g.files.length}` : ''}
        </p>
      </div>
    </div>
  );
}

/** A picture an album may take, with what it is under it: its size in pixels, its kind, its weight. */
function PictureOption({ p, on, badge, onClick }: { p: Picture; on: boolean; badge?: string; onClick?: () => void }) {
  // the catalog's picture is fetched to be measured only once its head is on the screen: a page has hundreds
  const box = useRef<HTMLButtonElement>(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    if (seen || p.from !== 'catalog' || !box.current) return;
    const io = new IntersectionObserver((es) => es.some((e) => e.isIntersecting) && setSeen(true), { rootMargin: '200px' });
    io.observe(box.current);
    return () => io.disconnect();
  }, [seen, p.from]);
  const fetched = useCatalogCover(p.from === 'catalog' && seen ? p.upload : null);
  const [px, rest] = pictureWords(p.from === 'catalog' ? fetched : p.info);
  const whence = p.from === 'catalog' ? 'из каталога' : `из ${p.count} ${plural(p.count, ['файла', 'файлов', 'файлов'])}`;
  return (
    <button ref={box} type="button" aria-pressed={badge ? undefined : on} disabled={!onClick} onClick={onClick} title={badge ? 'Показать другие обложки' : `Обложка ${whence}`} className="flex w-24 flex-col items-center gap-1 text-center">
      <span className={cx('relative rounded-lg transition', on ? 'ring-2 ring-accent' : !badge && onClick && 'opacity-60 hover:opacity-100')}>
        <Cover src={p.url} size={96} alt="" />
        {badge && (
          <span className="absolute bottom-1 right-1 flex items-center gap-0.5 rounded-full bg-black/70 px-1.5 py-0.5 text-[11px] text-white">
            {badge}
            <Icon name="chevron" size={10} />
          </span>
        )}
      </span>
      <span className="text-[11px] leading-tight text-dim">
        {px}
        {rest ? ` · ${rest.replace('JPEG · ', '')}` : ''}
        <br />
        {whence}
      </span>
    </button>
  );
}

/** The names of a file written by hand: its own, not the catalog's. */
export function EditNames({ u, r, onChange, onClose }: { u: UploadOut; r: RowState; onChange: (patch: Partial<RowState>) => void; onClose: () => void }) {
  const label = useVersionLabel(usesCatalog(u, r) ? u.match : null);
  return (
    <Sheet
      open
      onClose={onClose}
      title="Название и исполнители"
      footer={
        <Button variant="primary" block disabled={!r.title.trim() || !r.artist.trim()} onClick={onClose}>
          Готово
        </Button>
      }
    >
      <p className="truncate pb-3 text-xs text-muted" title={u.orig_name}>{u.orig_name}</p>
      <div className="space-y-3">
        <Field label="Название">
          <span className="flex min-w-0 items-center gap-2">
            <input className="input min-w-0 flex-1" autoFocus value={r.title} onChange={(e) => onChange({ title: e.target.value })} />
            <VersionBadge label={label} />
          </span>
        </Field>
        <Field label="Исполнители (через запятую)">
          <input className="input" value={r.artist} onChange={(e) => onChange({ artist: e.target.value })} />
        </Field>
      </div>
      {u.match?.ref && <p className="pt-3 text-xs text-dim">Данные каталога для этого файла отключены. Вернуть — «Взять данные каталога» в меню строки.</p>}
    </Sheet>
  );
}

/** The album files are put into by hand: one of the page's, or a new one. */
export function AlbumPick({ count, albums, onClose, onPick }: { count: number; albums: { key: string; title: string; artist: string; files: number }[]; onClose: () => void; onPick: (into: { key: string } | { title: string; artist: string }) => void }) {
  const [title, setTitle] = useState('');
  const [artist, setArtist] = useState('');
  const [q, setQ] = useState('');
  const shown = albums.filter((a) => !q.trim() || `${a.title} ${a.artist}`.toLocaleLowerCase('ru').includes(q.trim().toLocaleLowerCase('ru')));
  return (
    <Sheet open onClose={onClose} title={`${tracksWord(count)} — в альбом`}>
      <div className="rounded-xl bg-fg/5 p-3">
        <p className="pb-2 text-sm font-semibold">Новый альбом</p>
        <div className="grid gap-2 md:grid-cols-2">
          <input className="input" placeholder="Название альбома" aria-label="Название альбома" value={title} onChange={(e) => setTitle(e.target.value)} />
          <input className="input" placeholder="Исполнитель альбома" aria-label="Исполнитель альбома" value={artist} onChange={(e) => setArtist(e.target.value)} />
        </div>
        <Button small variant="primary" className="mt-2" disabled={!title.trim() || !artist.trim()} onClick={() => onPick({ title: title.trim(), artist: artist.trim() })}>
          Создать и перенести
        </Button>
      </div>
      {albums.length > 0 && (
        <>
          <p className="pb-2 pt-4 text-sm font-semibold">Альбом из этой загрузки</p>
          {albums.length > 8 && <input className="input mb-2" type="search" placeholder="Найти альбом" aria-label="Найти альбом" value={q} onChange={(e) => setQ(e.target.value)} />}
          <ul>
            {shown.map((a) => (
              <li key={a.key}>
                <button type="button" onClick={() => onPick({ key: a.key })} className="flex w-full items-center gap-3 rounded-lg px-2 py-2 text-left hover:bg-fg/10">
                  <Icon name="disc" size={18} className="shrink-0 text-muted" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[15px]">{a.title || 'без названия'}</span>
                    <span className="block truncate text-[13px] text-muted">{a.artist}</span>
                  </span>
                  <span className="shrink-0 text-xs tabular-nums text-dim">{a.files}</span>
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </Sheet>
  );
}

/** The record of the catalog a file is, picked by hand: the catalog is searched by words, a record is taken by a tap. */
export function FindRecord({ u, onClose, onPick }: { u: UploadOut; onClose: () => void; onPick: (ref: string) => void }) {
  const [q, setQ] = useState(`${u.artists?.[0] ?? u.artist} ${u.title}`.trim());
  const dq = useDebounced(q.trim(), 350);
  const res = useHubQuery({
    queryKey: qk.search.tracks(dq, 0),
    queryFn: (s) => (dq.length > 1 ? api.searchTracks(dq, 0, s).then((r) => r.tracks) : Promise.resolve([] as TrackOut[])),
  });
  const found = (res.data ?? []).filter((t) => t.ref.startsWith('dz:'));
  const on = useListen((s) => (s.track && s.phase !== 'paused' && s.phase !== 'error' ? s.track.ref : null));
  return (
    <Sheet open onClose={onClose} title="Какая это запись">
      <p className="pb-3 text-xs text-muted">
        Файл: {u.title} — {u.artist || 'исполнитель не указан'} · {fmtDuration(u.duration_s)}
      </p>
      <input className="input" type="search" value={q} autoFocus placeholder="Исполнитель и название" aria-label="Поиск по каталогу" onChange={(e) => setQ(e.target.value)} />
      <p className="pt-2 text-[11px] text-dim">Обложка — послушать запись, строка — выбрать её.</p>
      <div className="pt-3">
        {res.loading ? (
          <div className="flex justify-center py-6"><Spinner /></div>
        ) : !found.length ? (
          <p className="py-6 text-center text-sm text-muted">{dq.length > 1 ? 'Каталог ничего не нашёл — попробуйте другие слова.' : 'Введите исполнителя и название.'}</p>
        ) : (
          <ul>
            {found.map((t) => (
              <li key={t.ref} className="flex items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-fg/10">
                {/* the cover plays the record, as a cover does everywhere; the row beside it takes the record */}
                <button type="button" aria-label={on === t.ref ? 'Пауза' : `Слушать: ${t.title}`} onClick={() => listen(listenTrack(t), found.map(listenTrack), 'upload')} className="group/c relative shrink-0">
                  <Cover src={t.cover_small_url || t.cover_url} size={40} alt="" />
                  <span aria-hidden="true" className={cx('absolute inset-0 flex items-center justify-center rounded-md bg-black/60 text-white', on !== t.ref && 'opacity-0 group-hover/c:opacity-100')}>
                    <Icon name={on === t.ref ? 'pause' : 'play'} size={16} filled />
                  </span>
                </button>
                <button type="button" title="Это она — взять эту запись" onClick={() => onPick(t.ref)} className="flex min-w-0 flex-1 items-center gap-3 text-left">
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[15px]"><TrackTitle title={t.title} track={t} /></span>
                    <span className="block truncate text-[13px] text-muted">{[t.artists?.length ? t.artists.join(', ') : t.artist, t.album_title].filter(Boolean).join(' · ')}</span>
                  </span>
                  <span className="shrink-0 text-xs tabular-nums text-dim">{fmtDuration(t.duration_s)}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Sheet>
  );
}

/** «После загрузки»: where the imported tracks go besides the library — «Любимое», playlists, tags. */
export function AfterImport({ made = [], count, like, onLike, playlists, onPlaylists, onPickPlaylists, tagIds, onTags, keepName, keep = false, onKeep, label = 'После загрузки', className = 'mx-4 mt-5' }: { made?: { id: number; name: string }[]; keepName?: string; keep?: boolean; onKeep?: (on: boolean) => void; label?: string; className?: string; count: number; like: boolean; onLike: (v: boolean) => void; playlists: { id: string; name: string }[]; onPlaylists: (list: { id: string; name: string }[]) => void; onPickPlaylists: () => void; tagIds: number[]; onTags: (ids: number[]) => void }) {
  const tags = useTags();
  const picked = tagIds.map((id) => tags.byId.get(id)).filter((t) => !!t);
  const kept = !!keepName && keep;
  const nothing = !like && !playlists.length && !picked.length && !kept && !made.length;
  return (
    <div className={cx(className, 'flex flex-wrap items-center gap-x-1 gap-y-2 rounded-2xl bg-surface px-3 py-2')}>
      <span className="pr-2 text-sm text-muted">{label}</span>
      <IconButton icon="playlist" label="В «Любимое» и плейлисты" onClick={onPickPlaylists} className={like || playlists.length ? 'text-accent' : 'text-muted hover:text-fg'} />
      <IconButton icon="tag" label="Теги" onClick={() => openTagsPick(`${tracksWord(count)} — теги`, tagIds, onTags)} className={picked.length ? 'text-accent' : 'text-muted hover:text-fg'} />
      <span className="mx-2 h-5 w-px bg-line" aria-hidden="true" />
      {nothing && <span className="text-xs text-dim">Только в библиотеку. Можно сразу добавить в «Любимое», плейлисты и поставить теги.</span>}
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        {made.map((m) => (
          <Chip key={m.id} icon="playlist" iconClass="text-accent" title={`Плейлист «${m.name}» создастся сам — в нём будут все треки этого списка`}>Плейлист «{m.name}»</Chip>
        ))}
        {like && <Chip icon="heart" iconFilled iconClass="text-accent" onRemove={() => onLike(false)} removeLabel="Не добавлять в «Любимое»">Любимое</Chip>}
        {keepName && onKeep && (kept ? (
          <Chip icon="playlist" iconClass="text-accent" title="Плейлист создастся сам: в нём останется всё, что загружено за день"
            onRemove={() => onKeep(false)} removeLabel="Не собирать загруженное в плейлист">{keepName}</Chip>
        ) : (
          <button type="button" onClick={() => onKeep(true)} className="rounded-full border border-dashed border-line px-3 py-1 text-sm text-muted hover:text-fg">
            + плейлист «{keepName}»
          </button>
        ))}
        {playlists.map((p) => (
          <Chip key={p.id} icon="playlist" onRemove={() => onPlaylists(playlists.filter((x) => x.id !== p.id))} removeLabel={`Не добавлять в «${p.name}»`}>{p.name}</Chip>
        ))}
        {picked.map((t) => (
          <Chip key={t.id} icon="tag" onRemove={() => onTags(tagIds.filter((x) => x !== t.id))} removeLabel={`Не ставить тег «${t.name}»`}>{tagLabel(t)}</Chip>
        ))}
      </div>
    </div>
  );
}
