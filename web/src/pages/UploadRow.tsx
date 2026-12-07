import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import type { UploadOut } from '../api/types';
import { Icon } from '../components/Icon';
import { TrackTitle } from '../components/TrackTitle';
import { Cover, IconButton, Sheet, cx } from '../components/ui';
import { fmtDuration, fmtSize, toIntOrNull } from '../lib/format';
import { useListen } from '../lib/listen';
import {
  COLUMNS,
  fileWords,
  grid,
  isVersion,
  low,
  same,
  str,
  unsure,
  usesCatalog,
  type Columns,
  type RowState,
} from './uploadModel';

/** Under a file the library has already: which track it is, how it was told (by the sound of the two files, or by
 * their names and length) and what the library's file is — and what to do with this one: leave it out, put it in
 * the place of the library's file (offered first when this one is better), or add it as a track of its own. */
function TwinNote({ u, r, onChange }: { u: UploadOut; r: RowState; onChange: (patch: Partial<RowState>) => void }) {
  const twin = u.twin;
  if (!twin) return null;
  const mode = !r.include ? 'skip' : r.replace ? 'replace' : 'add';
  const chip = (id: typeof mode, label: string, title: string, patch: Partial<RowState>) => (
    <button type="button" title={title} aria-pressed={mode === id} onClick={() => onChange(patch)} className={cx('rounded-full px-2 py-0.5 text-[11px] transition', mode === id ? 'bg-info/20 font-semibold text-info' : 'bg-fg/5 text-muted hover:text-fg')}>
      {label}
    </button>
  );
  const theirs = fileWords(twin.codec, twin.bitrate_kbps);
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-info">
      <span className="min-w-0 truncate" title={!twin.sure ? 'Звучит похоже, но не одинаково: так бывает у версии на другом языке или кавера на ту же музыку' : twin.by === 'sound' ? 'Та же запись — определено по звучанию файлов' : 'То же название, исполнитель и длительность'}>
        {twin.sure ? 'Уже есть' : 'Похоже на'}: «<TrackTitle title={twin.title} track={twin} />»{theirs ? ` · ${theirs}` : ''} · {twin.by === 'sound' ? 'по звуку' : 'по названию'}
        {twin.better ? ' · этот файл лучше' : ''}
        {!twin.sure ? ' · возможно, другая версия' : ''}
      </span>
      {chip('skip', 'не загружать', 'В библиотеке останется тот файл, что есть', { include: false })}
      {chip('replace', 'заменить', 'Этот файл станет файлом того же трека: плейлисты, лайки и текст останутся при нём', { include: true, replace: true })}
      {chip('add', 'добавить вторым', 'Появится отдельный трек — например, это другая версия записи', { include: true, replace: false })}
    </div>
  );
}

/** The head of the table (a computer): the names of the columns, and — its ⋯ — which of the file's own are shown. */
export function TableHead({ cols, onCols }: { cols: Columns; onCols: (next: Columns) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key === 'Escape' : !ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', close);
    document.addEventListener('keydown', close);
    return () => {
      document.removeEventListener('pointerdown', close);
      document.removeEventListener('keydown', close);
    };
  }, [open]);
  return (
    <div ref={ref} className="relative mx-4 mt-3 grid h-8 items-center gap-2.5 pr-1 text-xs text-dim lg:mx-6" style={grid(cols)}>
      <span className="text-center">#</span>
      <span />
      <span>Название</span>
      {cols.file && <span>Файл</span>}
      {cols.size && <span>Размер</span>}
      {cols.quality && <span>Качество</span>}
      <span className="text-right">Время</span>
      <IconButton icon="more" size={16} label="Колонки таблицы" aria-expanded={open} onClick={() => setOpen((v) => !v)} className="!h-8 !w-8 text-dim hover:text-fg" />
      {open && (
        <div role="menu" aria-label="Колонки таблицы" className="anim-up absolute right-0 top-full z-30 w-52 rounded-2xl bg-raised p-1.5 text-sm text-fg shadow-2xl">
          {COLUMNS.map(([id, label]) => (
            <button key={id} type="button" role="menuitemcheckbox" aria-checked={cols[id]} onClick={() => onCols({ ...cols, [id]: !cols[id] })} className="flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left hover:bg-fg/10">
              <span className="flex w-4 justify-center">{cols[id] && <Icon name="check" size={15} />}</span>
              {label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** A file as a row of a playlist: its number (a click on it picks the row, a drag from it the rows passed), the
 * cover that plays it in the app's player, its name with everyone credited, what the catalog changes in it, what
 * the file itself is, its length, and the ⋯ of its menu. On a phone the file's own is said in the menu. */
export function FileRow({ u, r, desktop, cols, inAlbum, number, picture, picked, menu, onMenu, onPick, onRowClick, onDragStart, onDragOver, dragged, onPlay, onChange, onEdit, onAlbum, onFind, onAgain, onRemove }: { u: UploadOut; r: RowState; desktop: boolean; cols: Columns; inAlbum: boolean; number: number | null | false | undefined; picture: string | null; picked: boolean; menu: boolean; onMenu: (on: boolean) => void; onPick: () => void; /** true: the click was a pick, not the row's own */ onRowClick: (e: { ctrlKey: boolean; metaKey: boolean; shiftKey: boolean }) => boolean; onDragStart: () => void; onDragOver: () => void; dragged: () => boolean; onPlay: () => void; onChange: (patch: Partial<RowState>) => void; onEdit: () => void; onAlbum: () => void; onFind: () => void; onAgain: () => void; onRemove: () => void }) {
  const m = u.match;
  const has = !!m?.ref;
  const by = usesCatalog(u, r);
  const lacks = !by && (!r.title.trim() || !r.artist.trim());
  const phase = useListen((s) => (s.track?.ref === `up:${u.id}` ? s.phase : null));
  const playing = phase === 'playing' || phase === 'resolving' || phase === 'loading';
  const title = by ? (same(u.title, m?.title) ? u.title : m?.title) : r.title;
  const artists = by ? (m?.artists?.length ? m.artists : [m?.artist ?? '']).join(' · ') : r.artist;
  // what the catalog says is in a pill, what the file said in its place is struck out beside it
  const pill = (text: ReactNode, key?: string | number) => <span key={key} className="rounded-full bg-info/20 px-1.5 text-info" title="Из каталога">{text}</span>;
  const was = (text: ReactNode) => <span className="text-dim line-through" title="Было в файле">{text}</span>;
  // what stands with the row — said by a mark of its own beside the name, which the name is cut before: a sign and
  // one word (the sign alone where the row is narrow). A tap lays out under the row what it means, and what to do
  const [tip, setTip] = useState(false);
  const mark: { icon: 'disc' | 'help'; word: string; tone: string; version: boolean } | null = isVersion(u, r)
    ? { icon: 'disc', word: 'версия', tone: 'bg-info/20 text-info', version: true }
    : unsure(u, r)
      ? { icon: 'help', word: 'уточню', tone: 'bg-warn/15 text-warn', version: false }
      : null;
  const status = mark && (
    <button
      type="button"
      data-own
      aria-expanded={tip}
      title={mark.version ? 'Другая версия песни из каталога — нажмите, чтобы узнать больше' : 'В каталоге есть похожая запись — нажмите, чтобы узнать больше'}
      onClick={(e) => {
        e.stopPropagation();
        setTip((v) => !v);
      }}
      className={cx('flex h-5 shrink-0 items-center gap-1 rounded-full px-1 text-[11px] @[15rem]:px-2', mark.tone, tip && 'ring-1 ring-current')}
    >
      <Icon name={mark.icon} size={13} />
      <span className="hidden @[15rem]:inline">{mark.word}</span>
    </button>
  );
  const recordDetails = [m?.artist, m?.album, m?.duration_s ? fmtDuration(m.duration_s) : null].filter(Boolean).join(' · ');
  const record = <>{m?.title && <>«<TrackTitle title={m.title} track={m} />»</>}{m?.title && recordDetails && ' · '}{recordDetails}</>;
  const say = (patch: Partial<RowState>) => {
    setTip(false);
    onChange(patch);
  };
  const act = 'text-info hover:underline';
  const tipBox = tip && mark && (
    <div className="pb-2 pl-12 pr-4 md:pl-[5.75rem]" data-own>
      <div className="max-w-xl rounded-xl bg-fg/[0.06] px-3 py-2 text-xs text-muted">
        {mark.version ? (
          <>
            <p className="font-semibold text-fg">Другая версия песни из каталога</p>
            <p>{record}</p>
            <p>Ваш файл ляжет отдельным треком под своими данными и будет связан с ней как версия.</p>
            <p className="flex flex-wrap gap-x-3 pt-1">
              <button type="button" className={act} onClick={() => say({ version: false })}>Не версия</button>
              <button type="button" className={act} onClick={() => say({ catalog: true, cover: m?.cover_url ? 'catalog' : 'file', version: false })}>Это она — взять данные каталога</button>
            </p>
          </>
        ) : (
          <>
            <p className="font-semibold text-fg">В каталоге есть похожая запись</p>
            <p>{record}{u.duration_s ? `, а ваш файл — ${fmtDuration(u.duration_s)}` : ''}</p>
            {m?.why && <p>{m.why}</p>}
            <p>После импорта хаб сравнит их по звуку и спросит в «Качестве звука».</p>
            <p className="flex flex-wrap gap-x-3 pt-1">
              <button type="button" className={act} onClick={() => say({ catalog: true, cover: m?.cover_url ? 'catalog' : 'file' })}>Это она — взять данные каталога</button>
              <button type="button" className={act} onClick={() => say({ catalog: false, cover: 'file', version: true })}>Другая версия этой песни</button>
              <button type="button" className={act} onClick={() => say({ skip: true })}>Не сравнивать</button>
            </p>
          </>
        )}
      </div>
    </div>
  );
  const theirs = (m?.artists?.length ? m.artists : [m?.artist ?? '']).filter(Boolean);
  const mine = (u.artists ?? []).map(low);
  const kept = mine.length > 0 && mine.every((a) => theirs.map(low).includes(a)); // the catalog only adds to the file's artists
  const sameArtists = mine.join('|') === theirs.map(low).join('|');
  const fileNo = toIntOrNull(str(u.tags.track_no));
  const catNo = by && inAlbum && m?.track_no ? m.track_no : null;
  const quality = fileWords(u.codec, u.bitrate_kbps);
  const cover = (
    <button type="button" data-own aria-label={playing ? 'Пауза' : `Слушать «${title}»`} onClick={onPlay} className="group/c relative flex h-10 w-10 shrink-0 items-center justify-center">
      <Cover src={picture} size={40} alt="" />
      <span aria-hidden="true" className={cx('absolute inset-0 flex items-center justify-center rounded-md bg-black/60 text-white', !phase && 'opacity-0 group-hover/c:opacity-100')}>
        <Icon name={playing ? 'pause' : 'play'} size={16} filled />
      </span>
    </button>
  );
  const names = lacks ? (
    <span className="flex min-w-0 flex-col gap-1.5 py-0.5 md:flex-row" data-own>
      <input className={cx('input !h-8 !py-1 text-sm', !r.title.trim() && '!border-danger')} placeholder="Название" aria-label="Название" value={r.title} onChange={(e) => onChange({ title: e.target.value })} />
      <input className={cx('input !h-8 !py-1 text-sm', !r.artist.trim() && '!border-danger')} placeholder="Исполнитель" aria-label="Исполнитель" value={r.artist} onChange={(e) => onChange({ artist: e.target.value })} />
    </span>
  ) : (
    <span className="@container min-w-0">
      <span className="flex min-w-0 items-center gap-1.5">
        <span className={cx('min-w-0 truncate text-[15px]', phase && 'text-accent')}>
          {by && !same(u.title, m?.title) ? (
            <>
              {/* the name the file had: a tap keeps it as a second name of the song — the search finds it by that too */}
              <button
                type="button"
                data-own
                aria-pressed={!!r.also}
                title={r.also ? 'Останется вторым названием песни — нажмите, чтобы не сохранять' : 'Было в файле. Нажмите, чтобы оставить вторым названием песни'}
                onClick={(e) => {
                  e.stopPropagation();
                  onChange({ also: !r.also });
                }}
                className={cx('transition hover:text-fg', r.also ? 'rounded-full bg-fg/10 px-1.5 text-muted' : 'text-dim line-through')}
              >
                {r.also && <span className="text-dim">также: </span>}
                {u.title}
              </button>{' '}
              {pill(<TrackTitle title={m?.title} track={m} />)}
            </>
          ) : (
            <TrackTitle title={title} track={by ? m : undefined} />
          )}
        </span>
        {status}
      </span>
      <span className="block truncate text-[13px] text-muted">
        {!by || sameArtists ? artists : kept ? theirs.toSorted((a, b) => Number(!mine.includes(low(a))) - Number(!mine.includes(low(b))) || mine.indexOf(low(a)) - mine.indexOf(low(b))).map((a, i) => <span key={a}>{i > 0 && ' '}{mine.includes(low(a)) ? a : pill(a)}</span>) : <>{was(u.artist)} {theirs.map((a, i) => <span key={a}>{i > 0 && ' '}{pill(a)}</span>)}</>}
      </span>
    </span>
  );
  const item = (icon: Parameters<typeof Icon>[0]['name'], label: string, run: () => void, danger = false) => (
    <button key={label} type="button" role="menuitem" onClick={() => { onMenu(false); run(); }} className={cx('flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm hover:bg-fg/10', danger && 'text-danger')}>
      <Icon name={icon} size={18} />
      {label}
    </button>
  );
  const items = (
    <>
      {item('edit', 'Изменить название и исполнителей', onEdit)}
      {has && item('note', by ? 'Не та запись — оставить как в файле' : m?.state === 'doubt' ? 'Это она — взять данные каталога' : 'Взять данные каталога', () => onChange({ catalog: !by, cover: !by && m?.cover_url ? 'catalog' : 'file', version: false, skip: false }))}
      {/* neither that record nor another song: another recording of the same song — its own names, tied as a version */}
      {has && item('disc', isVersion(u, r) ? 'Не версия этой песни' : 'Это другая версия этой песни', () => onChange(isVersion(u, r) ? { version: false } : { catalog: false, cover: 'file', version: true }))}
      {item('search', has ? 'Другая запись каталога…' : 'Найти в каталоге вручную', onFind)}
      {!m?.by_hand && item('refresh', 'Сверить заново', onAgain)}
      {item('folder', 'В другой альбом…', onAlbum)}
      {item(picked ? 'x' : 'check', picked ? 'Снять выделение' : 'Выбрать', onPick)}
      {item('trash', 'Убрать из списка', onRemove, true)}
    </>
  );
  const about = (
    <span className="block text-xs text-dim">
      <span className="block truncate" title={u.orig_name}>{u.orig_name}</span>
      {[fmtSize(u.size), quality, fmtDuration(u.duration_s)].filter(Boolean).join(' · ')}
      {has && (
        <span className="block truncate pt-1">
          В каталоге{m?.state === 'doubt' ? ' похожая' : ''}: «<TrackTitle title={m?.title} track={m} />» — {(m?.artists?.length ? m.artists : [m?.artist]).join(', ')}
          {m?.album ? ` · «${m.album}»` : ''}
          {m?.why ? ` · ${m.why}` : ''}
        </span>
      )}
    </span>
  );
  const dots = (
    <span
      data-own
      className="contents"
      onMouseDown={(e) => {
        if (e.button !== 0 || e.shiftKey || e.ctrlKey || e.metaKey) return;
        e.preventDefault(); // no text is selected while the mouse drags
        onDragStart();
      }}
    >
      {picked ? (
        <IconButton icon="check" size={18} label="Снять выделение" onClick={() => !dragged() && onPick()} className="!text-accent" />
      ) : (
        <IconButton icon="more" size={18} label="Меню файла · потяните по строкам, чтобы выбрать несколько" aria-expanded={menu} onClick={() => !dragged() && onMenu(!menu)} className="text-dim hover:text-fg" />
      )}
    </span>
  );
  const ref = useRef<HTMLDivElement>(null);
  const onMenuRef = useRef(onMenu);
  useEffect(() => {
    onMenuRef.current = onMenu;
  }, [onMenu]);
  // the menu hangs under its ⋯ — or over it, where the foot of the window (the player's bar) would cut it
  const [up, setUp] = useState(false);
  const menuOpen = menu && desktop;
  const [prevMenuOpen, setPrevMenuOpen] = useState(menuOpen);
  if (prevMenuOpen !== menuOpen) {
    setPrevMenuOpen(menuOpen);
    if (!menuOpen && up) setUp(false);
  }
  useLayoutEffect(() => {
    if (!menuOpen) return;
    const el = ref.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    // cut by the window's edge, or under something that stands over the page there (the player's bar)
    const over = document.elementFromPoint(rect.left + rect.width / 2, Math.min(rect.bottom, window.innerHeight) - 4);
    const cut = rect.bottom > window.innerHeight - 8 || (!!over && !el.contains(over));
    if (cut && rect.top - rect.height - 48 > 0) setUp(true);
  }, [menuOpen]);
  useEffect(() => {
    if (!menu || !desktop) return;
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key === 'Escape' : !ref.current?.contains(e.target as Node)) onMenuRef.current(false);
    };
    document.addEventListener('pointerdown', close);
    document.addEventListener('keydown', close);
    return () => {
      document.removeEventListener('pointerdown', close);
      document.removeEventListener('keydown', close);
    };
  }, [menu, desktop]);
  return (
    <div
      role="row"
      aria-selected={picked}
      onPointerEnter={onDragOver}
      onClick={(e) => {
        // the row's own buttons do their own job; the rest of the row picks while rows are being picked
        if ((e.target as HTMLElement).closest('[data-own], [role="menu"], input')) return;
        if (onRowClick(e)) e.preventDefault();
      }}
      className={cx('relative border-b border-line/60 last:rounded-b-2xl last:border-0', picked && 'bg-accent/10', !r.include && 'opacity-60')}
    >
      <div className="grid min-h-14 items-center gap-2.5 py-1.5 pr-1" style={desktop ? grid(cols) : { gridTemplateColumns: '0.25rem 2.5rem minmax(0,1fr) 2.5rem' }}>
        {desktop ? (
          <span className="flex items-center justify-center gap-1 text-sm tabular-nums text-dim">
            {catNo && catNo !== fileNo ? <>{fileNo ? was(fileNo) : null}{pill(catNo)}</> : fileNo || (inAlbum ? '—' : number || '—')}
          </span>
        ) : (
          <span />
        )}
        {cover}
        {desktop ? (
          names
        ) : (
          <span className="min-w-0">
            {names}
            <span className="mt-0.5 flex flex-wrap items-center gap-x-1.5 gap-y-1">
              <span className="text-[11px] tabular-nums text-dim">{fmtDuration(u.duration_s)}</span>
              {u.weak && <span className="text-[11px] text-warn">{quality}</span>}
            </span>
          </span>
        )}
        {desktop && cols.file && <span className="truncate text-[13px] text-muted" title={u.orig_name}>{u.orig_name}</span>}
        {desktop && cols.size && <span className="text-[13px] tabular-nums text-muted">{fmtSize(u.size)}</span>}
        {desktop && cols.quality && <span><span className={cx('whitespace-nowrap text-[13px]', u.weak ? 'rounded-full bg-warn/15 px-2 py-0.5 text-warn' : 'text-muted')} title={u.weak ? 'Слабый файл: на следующем шаге поищу лучше' : undefined}>{quality || '—'}</span></span>}
        {desktop && <span className="text-right text-xs tabular-nums text-dim">{fmtDuration(u.duration_s)}</span>}
        {dots}
      </div>
      {tipBox}
      {u.twin && <div className="pb-2 pl-12 pr-4 md:pl-[5.75rem]" data-own><TwinNote u={u} r={r} onChange={onChange} /></div>}
      {menu && desktop && (
        <div ref={ref} role="menu" aria-label={`Меню: ${title}`} className={cx('anim-up absolute right-2 z-30 w-80 rounded-2xl bg-raised p-1.5 shadow-2xl', up ? 'bottom-12' : 'top-12')}>
          <div className="px-3 pb-2 pt-1.5">{about}</div>
          {items}
        </div>
      )}
      {!desktop && (
        <Sheet open={menu} onClose={() => onMenu(false)} title={title || u.orig_name}>
          <div className="pb-2">
            <span className="block truncate pb-2 text-sm text-muted">{artists}</span>
            {about}
          </div>
          <div role="menu">{items}</div>
        </Sheet>
      )}
    </div>
  );
}
