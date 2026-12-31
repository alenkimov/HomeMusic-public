import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, apiSessionSignal, errorMessage } from '../api/client';
import type { UploadOut } from '../api/types';
import { Icon } from '../components/Icon';
import { useSearchField } from '../components/ListSearch';
import { PlaylistsPick } from '../components/PlaylistsButton';
import { Button, Empty, ErrorState, IconButton, Loading, PageHeader, ProgressBar, Segmented, cx } from '../components/ui';
import { useWideTable } from '../lib/desktop';
import { fmtSize, plural, toIntOrNull, tracksWord } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { listen } from '../lib/listen';
import { navigate } from '../lib/router';
import { attempt, confirmDialog, toast } from '../lib/ui';
import { AfterImport, AlbumHead, AlbumPick, EditNames, FindRecord, Steps } from './UploadModals';
import { FileRow, TableHead } from './UploadRow';
import {
  AUDIO_ACCEPT,
  CHUNK,
  COLS_KEY,
  FORM_KEY,
  MAX_SIZE,
  albumInOfGroup,
  albumOfGroup,
  asListenTrack,
  buildUploadGroups,
  changesOf,
  filesFromDrop,
  isAudioFile,
  pictureOfUpload,
  placeOfUpload,
  rowDiffForStorage,
  rowFromUpload,
  same,
  savedForm,
  str,
  titleOfUpload,
  trackInOfUpload,
  unsure,
  usesCatalog,
  valid,
  type AlbumChoice,
  type Columns,
  type Group,
  type Only,
  type RowState,
  type SavedForm,
  type Transfer,
} from './uploadModel';

export { AfterImport, Steps } from './UploadModals';
export { isAudioFile } from './uploadModel';

const KEEP_OFF = 'hm-upload-keep-off';

// Files handed over by the Share page («Поделиться» → HomeMusic on a phone); consumed on mount.
let handoff: File[] = [];
export function queueFilesForUpload(files: File[]) {
  handoff = files;
}

function UploadDropAndTransfers({
  desktop,
  hasUploads,
  transfers,
  onFiles,
  onDismissTransfer,
}: {
  desktop: boolean;
  hasUploads: boolean;
  transfers: Transfer[];
  onFiles: (files: File[]) => void;
  onDismissTransfer: (key: string) => void;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  const folderRef = useRef<HTMLInputElement>(null);
  useEffect(() => folderRef.current?.setAttribute('webkitdirectory', ''), []);
  const going = transfers.find((t) => !t.error);
  const failed = transfers.filter((t) => t.error);
  const handlePick = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? []).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    e.target.value = '';
    if (files.length) onFiles(files);
  };
  return (
    <>
      <div className="px-4 lg:px-6">
        <input ref={fileRef} type="file" multiple accept={AUDIO_ACCEPT} className="hidden" onChange={handlePick} />
        <input ref={folderRef} type="file" multiple className="hidden" onChange={handlePick} />
        <div className={cx('flex items-center gap-3 rounded-2xl border-2 border-dashed border-line bg-surface', hasUploads ? 'px-4 py-3' : 'flex-col px-4 py-8 text-center')}>
          <span className={cx('flex shrink-0 items-center justify-center rounded-full bg-accent text-on-accent', hasUploads ? 'h-9 w-9' : 'h-12 w-12')}>
            <Icon name="upload" size={hasUploads ? 18 : 24} />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block font-semibold">{hasUploads ? 'Добавить ещё' : 'Перетащите сюда аудиофайлы или папку'}</span>
            <span className="block text-xs text-muted">{hasUploads ? 'Перетащите файлы или папку в любое место страницы' : 'MP3, M4A, FLAC, OGG/Opus, WAV · до 500 МБ на файл · папка читается вместе с подпапками'}</span>
          </span>
          <span className="flex shrink-0 flex-wrap justify-center gap-2">
            <Button small onClick={() => fileRef.current?.click()}>Выбрать файлы</Button>
            {desktop && <Button small onClick={() => folderRef.current?.click()}>Выбрать папку</Button>}
          </span>
        </div>
      </div>

      {transfers.length > 0 && (
        <div className="mx-4 mt-3 rounded-2xl bg-surface p-3 lg:mx-6" aria-label="Передача файлов">
          {going && (
            <>
              <div className="flex items-center gap-2 text-sm">
                <span className="min-w-0 flex-1 truncate">{going.file.name}</span>
                <span className="shrink-0 text-xs tabular-nums text-muted">осталось {transfers.length - failed.length}</span>
              </div>
              <ProgressBar value={going.progress} className="mt-2" />
              <p className="pt-1.5 text-xs text-dim">Каждый файл сверяется с каталогом — это секунда-другая на файл. Вкладку не закрывайте.</p>
            </>
          )}
          {failed.map((t) => (
            <div key={t.key} className="flex items-center gap-2 pt-1 text-sm">
              <span className="min-w-0 flex-1 truncate">
                {t.file.name} <span className="text-xs text-danger">— {t.error}</span>
              </span>
              <IconButton icon="x" size={16} label="Убрать" onClick={() => onDismissTransfer(t.key)} />
            </div>
          ))}
        </div>
      )}
    </>
  );
}

function UploadSelectionBar({
  count,
  anyCatalog,
  onToAlbum,
  onFlipCatalog,
  onRematch,
  onRemove,
  onClear,
}: {
  count: number;
  anyCatalog: boolean;
  onToAlbum: () => void;
  onFlipCatalog: () => void;
  onRematch: () => void;
  onRemove: () => void;
  onClear: () => void;
}) {
  if (count <= 0) return null;
  return (
    <div className="pointer-events-none fixed bottom-[calc(var(--tabbar-h)+var(--player-h,0px)+12px+env(safe-area-inset-bottom))] left-(--side-w) right-0 z-40 flex justify-center px-3" role="region" aria-label="Выбранные файлы">
      <div className="anim-up pointer-events-auto flex max-w-full items-center gap-1 rounded-2xl border border-line bg-raised py-1.5 pl-4 pr-1.5 shadow-2xl">
        <span className="mr-2 whitespace-nowrap text-sm font-semibold">{count} {plural(count, ['файл', 'файла', 'файлов'])}</span>
        <IconButton icon="folder" size={20} label="В один альбом…" onClick={onToAlbum} className="!h-10 !w-10 text-muted hover:text-fg" />
        <IconButton icon="note" size={20} label={anyCatalog ? 'Оставить как в файле' : 'Взять данные каталога'} onClick={onFlipCatalog} className="!h-10 !w-10 text-muted hover:text-fg" />
        <IconButton icon="refresh" size={20} label="Сверить с каталогом заново" onClick={onRematch} className="!h-10 !w-10 text-muted hover:text-fg" />
        <IconButton icon="trash" size={20} label="Убрать из списка" onClick={onRemove} className="!h-10 !w-10 text-muted hover:text-danger" />
        <span className="mx-1 h-6 w-px bg-line" aria-hidden="true" />
        <IconButton icon="x" size={18} label="Снять выделение" onClick={onClear} className="!h-10 !w-10 text-muted hover:text-fg" />
      </div>
    </div>
  );
}

function useUploadTransfers(addUploads: (list: UploadOut[]) => void) {
  const [transfers, setTransfers] = useState<Transfer[]>([]);
  const [dragging, setDragging] = useState(false);

  const startUpload = useCallback(async (files: File[]) => {
    const session = apiSessionSignal();
    const ok: File[] = [];
    let skipped = 0;
    for (const f of files) {
      if (f.size > MAX_SIZE) toast(`«${f.name}» больше 500 МБ — пропущен`, 'error');
      else if (!isAudioFile(f)) skipped++;
      else ok.push(f);
    }
    if (skipped) toast(ok.length ? `Не аудио, пропущено: ${skipped}` : 'Здесь нет аудиофайлов', ok.length ? 'info' : 'error');
    const batch: Transfer[] = ok.map((file, i) => ({ key: `${Date.now()}-${i}-${file.name}`, file, progress: 0 }));
    setTransfers((prev) => [...prev, ...batch]);
    for (const t of batch) {
      if (session.aborted) return;
      try {
        const res = await api.uploadFiles([t.file], (p) => setTransfers((prev) => prev.map((x) => (x.key === t.key ? { ...x, progress: p } : x))), session);
        if (session.aborted) return;
        addUploads(res);
        setTransfers((prev) => prev.filter((x) => x.key !== t.key));
      } catch (e) {
        if (session.aborted) return;
        setTransfers((prev) => prev.map((x) => (x.key === t.key ? { ...x, error: errorMessage(e) } : x)));
      }
    }
  }, [addUploads]);

  useEffect(() => {
    if (handoff.length) {
      const files = handoff;
      handoff = [];
      void startUpload(files);
    }
  }, [startUpload]);

  useEffect(() => {
    let depth = 0;
    const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes('Files');
    const enter = (e: DragEvent) => { if (hasFiles(e)) { e.preventDefault(); depth++; setDragging(true); } };
    const over = (e: DragEvent) => hasFiles(e) && e.preventDefault();
    const leave = (e: DragEvent) => { if (hasFiles(e)) { depth = Math.max(0, depth - 1); if (!depth) setDragging(false); } };
    const drop = (e: DragEvent) => {
      if (!hasFiles(e) || !e.dataTransfer) return;
      e.preventDefault(); depth = 0; setDragging(false);
      void filesFromDrop(e.dataTransfer).then((files) => { if (files.length) void startUpload(files); });
    };
    window.addEventListener('dragenter', enter); window.addEventListener('dragover', over);
    window.addEventListener('dragleave', leave); window.addEventListener('drop', drop);
    return () => {
      window.removeEventListener('dragenter', enter); window.removeEventListener('dragover', over);
      window.removeEventListener('dragleave', leave); window.removeEventListener('drop', drop);
    };
  }, [startUpload]);

  return { transfers, setTransfers, dragging, startUpload };
}

function useUploadSelection(
  uploads: UploadOut[],
  order: UploadOut[],
  rowOf: (u: UploadOut) => RowState,
  setRow: (id: number, patch: Partial<RowState>) => void,
  setUploads: React.Dispatch<React.SetStateAction<UploadOut[]>>,
  setRows: React.Dispatch<React.SetStateAction<Record<number, RowState>>>,
  setChosen: React.Dispatch<React.SetStateAction<Record<string, AlbumChoice>>>,
  setToAlbum: (ids: number[] | null) => void,
) {
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const drag = useRef<{ from: number; moved: boolean } | null>(null);
  const anchor = useRef<number | null>(null);
  const shownIds = order.map((u) => u.id).join(',');

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement | null)?.closest('input, textarea, select, [contenteditable="true"]') || document.querySelector('[role="dialog"]')) return;
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.code === 'KeyA' && shownIds) { e.preventDefault(); setPicked(new Set(shownIds.split(',').map(Number))); }
      else if (e.key === 'Escape') setPicked(new Set());
    };
    const up = () => window.setTimeout(() => (drag.current = null), 0);
    window.addEventListener('keydown', key); window.addEventListener('pointerup', up);
    return () => { window.removeEventListener('keydown', key); window.removeEventListener('pointerup', up); };
  }, [shownIds]);

  const togglePick = (id: number) => setPicked((prev) => { const next = new Set(prev); if (!next.delete(id)) next.add(id); return next; });
  const pickRow = (id: number) => { anchor.current = id; togglePick(id); };
  const startDrag = (id: number) => { drag.current = { from: id, moved: false }; };
  const wasDragged = () => !!drag.current?.moved;
  const rowClick = (u: UploadOut, e: { ctrlKey: boolean; metaKey: boolean; shiftKey: boolean }) => {
    if (e.shiftKey && anchor.current !== null) {
      const ids = order.map((x) => x.id);
      const a = ids.indexOf(anchor.current), b = ids.indexOf(u.id);
      if (a >= 0 && b >= 0) setPicked((prev) => new Set([...prev, ...ids.slice(Math.min(a, b), Math.max(a, b) + 1)]));
      return true;
    }
    if (e.ctrlKey || e.metaKey || picked.size > 0) { anchor.current = u.id; togglePick(u.id); return true; }
    return false;
  };
  const dragOver = (id: number) => {
    const d = drag.current;
    if (!d || (id === d.from && !d.moved)) return;
    d.moved = true;
    const ids = order.map((u) => u.id);
    const a = ids.indexOf(d.from), b = ids.indexOf(id);
    if (a >= 0 && b >= 0) setPicked((prev) => new Set([...prev, ...ids.slice(Math.min(a, b), Math.max(a, b) + 1)]));
  };
  const gather = (ids: number[], into: { key: string } | { title: string; artist: string }) => {
    const key = 'key' in into ? into.key : `m|${Date.now()}`;
    setChosen((prev) => ({ ...prev, [key]: { ...prev[key], ...('key' in into ? {} : { title: into.title, artist: into.artist }), confirmed: true } }));
    setRows((prev) => ({ ...prev, ...Object.fromEntries(ids.map((id) => [id, { ...(prev[id] ?? rowFromUpload(uploads.find((u) => u.id === id)!)), group: key }])) }));
    setToAlbum(null); setPicked(new Set());
  };
  const setCatalogBatch = (list: UploadOut[], on: boolean) =>
    setRows((prev) => ({ ...prev, ...Object.fromEntries(list.map((u) => [u.id, { ...(prev[u.id] ?? rowFromUpload(u)), catalog: on, cover: on && u.match?.cover_url ? 'catalog' as const : 'file' as const }])) }));
  const flipCatalog = () => {
    const list = uploads.filter((u) => picked.has(u.id) && !!u.match?.ref);
    const off = list.some((u) => usesCatalog(u, rowOf(u)));
    setCatalogBatch(list, !off);
    toast(off ? `Как в файле: ${tracksWord(list.length)}` : `Данные каталога: ${tracksWord(list.length)}`, 'success');
  };
  const rematch = async (u: UploadOut, ref?: string | null) => {
    const next = await attempt(() => api.matchUpload(u.id, ref));
    if (!next) return;
    setUploads((prev) => prev.map((x) => (x.id === u.id ? next : x)));
    const taken = ref ? true : next.match?.state === 'found';
    setRow(u.id, { catalog: taken, cover: taken && next.match?.cover_url ? 'catalog' : 'file' });
  };
  const rematchPicked = async () => {
    const list = uploads.filter((u) => picked.has(u.id));
    toast(`Сверяю заново: ${tracksWord(list.length)}…`, 'info');
    for (const u of list) await rematch(u);
    toast('Сверка закончена', 'success');
  };
  const removeUpload = async (u: UploadOut) => {
    if (await confirmDialog({ title: 'Убрать файл?', body: u.orig_name, okLabel: 'Убрать', danger: true }) && await attempt(() => api.deleteUpload(u.id))) {
      setUploads((prev) => prev.filter((x) => x.id !== u.id));
    }
  };
  const removePicked = async () => {
    const out = uploads.filter((u) => picked.has(u.id));
    if (!(await confirmDialog({ title: `Убрать из списка: ${tracksWord(out.length)}?`, body: 'Эти загруженные файлы удалятся с сервера. Библиотеку и исходные файлы на вашем компьютере это не затронет.', okLabel: 'Убрать', danger: true }))) return;
    const gone = new Set<number>();
    for (const u of out) if (await attempt(() => api.deleteUpload(u.id))) gone.add(u.id);
    setUploads((prev) => prev.filter((u) => !gone.has(u.id)));
    setPicked(new Set());
  };

  return { picked, setPicked, pickRow, startDrag, wasDragged, rowClick, dragOver, gather, setCatalogBatch, flipCatalog, rematch, rematchPicked, removeUpload, removePicked };
}

async function runUploadCommit({
  order, ready, toFillCount, groups, chosen, rowOf, groupOf, albumConfirmed,
  playlists, like, tagIds, keepName, keep, setMoving, onChunkDone,
}: {
  order: UploadOut[];
  ready: UploadOut[];
  toFillCount: number;
  groups: Map<string, Group>;
  chosen: Record<string, AlbumChoice>;
  rowOf: (u: UploadOut) => RowState;
  groupOf: (u: UploadOut) => Group | null;
  albumConfirmed: (g: Group) => boolean;
  playlists: { id: string; name: string }[];
  like: boolean;
  tagIds: number[];
  keepName: string;
  keep: boolean;
  setMoving: (m: { done: number; of: number } | null) => void;
  onChunkDone: (doneIds: Set<number>) => void;
}) {
  const session = apiSessionSignal();
  const list = [...order.filter((u) => ready.includes(u)), ...ready.filter((u) => !order.includes(u))];
  const albums = new Map([...groups.values()].map((g) => [g.key, albumInOfGroup(g, chosen, rowOf)]));
  let imported = 0, weak = 0, doubts = 0;
  const tracks: number[] = [];
  setMoving({ done: 0, of: list.length });
  for (let i = 0; i < list.length; i += CHUNK) {
    if (session.aborted) return;
    const part = list.slice(i, i + CHUNK).map((u) => { const g = groupOf(u); return trackInOfUpload(u, rowOf(u), g, !!g && albumConfirmed(g)); });
    const res = await attempt(() => api.commitUploads({ tracks: part, albums: [...new Set(part.map((t) => t.album_key).filter((k): k is string => !!k))].map((k) => albums.get(k)!), playlist_ids: playlists.map((p) => p.id), star: like, tag_ids: tagIds, keep_in: keep ? keepName : null }, session));
    if (session.aborted) return;
    if (!res) break;
    imported += res.imported; weak += res.weak; doubts += res.unsure; tracks.push(...res.track_ids);
    onChunkDone(new Set(part.map((t) => t.upload_id)));
    setMoving({ done: Math.min(i + CHUNK, list.length), of: list.length });
  }
  setMoving(null);
  if (!imported) return;
  const whole = imported === list.length && !toFillCount;
  if (weak || doubts) {
    if (weak) await attempt(() => api.qualityStart(tracks));
    if (session.aborted) return;
    toast(`Перенесено: ${tracksWord(imported)}. Дальше — качество звука: ${[weak ? `слабых файлов ${weak}` : null, doubts ? `уточнить по звуку ${doubts}` : null].filter(Boolean).join(', ')}`, 'success');
    if (whole) navigate('/quality', { replace: true });
    return;
  }
  toast(`Перенесено: ${tracksWord(imported)}`, 'success');
  if (whole) navigate('/files', { replace: true });
}

function useUploadFormState(pendingRes: { data?: UploadOut[] | null; loading: boolean }) {
  const [uploads, setUploads] = useState<UploadOut[]>([]);
  const [rows, setRows] = useState<Record<number, RowState>>({});
  const [savedInitial] = useState<SavedForm>(savedForm);
  const [chosen, setChosen] = useState<Record<string, AlbumChoice>>(() => savedInitial.chosen);
  const [cols, setColsState] = useState<Columns>(() => {
    try { return { file: false, size: true, quality: true, ...(JSON.parse(localStorage.getItem(COLS_KEY) ?? '{}') as Partial<Columns>) }; }
    catch { return { file: false, size: true, quality: true }; }
  });
  const setCols = (next: Columns) => {
    setColsState(next);
    try { localStorage.setItem(COLS_KEY, JSON.stringify(next)); } catch { /* it lasts for this page then */ }
  };
  const [keep, setKeep] = useState(() => { try { return localStorage.getItem(KEEP_OFF) !== '1'; } catch { return true; } });
  const [keepName] = useState(() => `Загружено ${new Date().toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' }).replace(/\s*г\.$/, '')}`);
  const turnKeep = (on: boolean) => {
    setKeep(on);
    try { if (on) localStorage.removeItem(KEEP_OFF); else localStorage.setItem(KEEP_OFF, '1'); } catch { /* optional */ }
  };

  const addUploads = useCallback((list: UploadOut[]) => {
    setUploads((prev) => {
      const seen = new Set(prev.map((u) => u.id));
      return [...prev, ...list.filter((u) => !seen.has(u.id))];
    });
    setRows((prev) => {
      const next = { ...prev };
      for (const u of list) if (!next[u.id]) next[u.id] = { ...rowFromUpload(u), ...savedInitial.rows[u.id] };
      return next;
    });
  }, [savedInitial]);

  useEffect(() => {
    const list = pendingRes.data;
    if (!list) return;
    let alive = true;
    queueMicrotask(() => { if (alive) addUploads(list); });
    return () => { alive = false; };
  }, [pendingRes.data, addUploads]);

  useEffect(() => {
    if (pendingRes.loading) return;
    try {
      if (!uploads.length) { localStorage.removeItem(FORM_KEY); return; }
      const out: SavedForm = { rows: {}, chosen };
      for (const u of uploads) {
        const r = rows[u.id];
        if (!r) continue;
        const diff = rowDiffForStorage(u, r);
        if (Object.keys(diff).length) out.rows[u.id] = diff;
      }
      localStorage.setItem(FORM_KEY, JSON.stringify(out));
    } catch { /* no storage: the choices last for this page */ }
  }, [rows, chosen, uploads, pendingRes.loading]);

  return { uploads, setUploads, rows, setRows, chosen, setChosen, cols, setCols, keep, keepName, turnKeep, addUploads };
}

function UploadGroupsSection({
  desktop,
  cols,
  onCols,
  shownCount,
  needle,
  shownGroups,
  chosen,
  rowOf,
  albumConfirmed,
  choose,
  setCatalogBatch,
  picked,
  menu,
  setMenu,
  onPickRow,
  onRowClick,
  onDragStart,
  onDragOver,
  dragged,
  onPlay,
  setRow,
  setEditing,
  setToAlbum,
  setFinding,
  rematch,
  removeUpload,
}: {
  desktop: boolean;
  cols: Columns;
  onCols: (next: Columns) => void;
  shownCount: number;
  needle: string;
  shownGroups: { g: Group; files: UploadOut[] }[];
  chosen: Record<string, AlbumChoice>;
  rowOf: (u: UploadOut) => RowState;
  albumConfirmed: (g: Group) => boolean;
  choose: (g: Group, patch: AlbumChoice) => void;
  setCatalogBatch: (list: UploadOut[], on: boolean) => void;
  picked: Set<number>;
  menu: number | null;
  setMenu: (id: number | null) => void;
  onPickRow: (id: number) => void;
  onRowClick: (u: UploadOut, e: { ctrlKey: boolean; metaKey: boolean; shiftKey: boolean }) => boolean;
  onDragStart: (id: number) => void;
  onDragOver: (id: number) => void;
  dragged: () => boolean;
  onPlay: (u: UploadOut, g: Group) => void;
  setRow: (id: number, patch: Partial<RowState>) => void;
  setEditing: (id: number) => void;
  setToAlbum: (ids: number[]) => void;
  setFinding: (u: UploadOut) => void;
  rematch: (u: UploadOut) => void;
  removeUpload: (u: UploadOut) => void;
}) {
  return (
    <>
      {desktop && shownCount > 0 && <TableHead cols={cols} onCols={onCols} />}
      {shownCount === 0 && <div className="mx-4 mt-3 rounded-2xl bg-surface lg:mx-6"><Empty icon="search" title={needle ? 'Ничего не найдено' : 'Под эту метку ничего не подходит'} /></div>}
      {shownGroups.map(({ g, files }) => (
        <section key={g.key} className="mx-4 mt-3 rounded-2xl bg-surface lg:mx-6" aria-label={g.single ? `Сингл «${titleOfUpload(g.files[0], rowOf(g.files[0]))}»` : `Альбом «${albumOfGroup(g, chosen).title}»`}>
          <AlbumHead
            g={g} now={albumOfGroup(g, chosen)} confirmed={albumConfirmed(g)}
            name={g.single ? titleOfUpload(g.files[0], rowOf(g.files[0])) : albumOfGroup(g, chosen).title}
            versionTrack={g.single && usesCatalog(g.files[0], rowOf(g.files[0])) ? g.files[0].match : null}
            onChoose={(patch) => choose(g, patch)} shown={files.length}
            canLink={g.files.some((u) => !!u.match?.ref && !usesCatalog(u, rowOf(u)))}
            onUnlink={() => setCatalogBatch(g.files.filter((u) => !!u.match?.ref && usesCatalog(u, rowOf(u))), false)}
            onLink={() => setCatalogBatch(g.files.filter((u) => !!u.match?.ref && !usesCatalog(u, rowOf(u))), true)}
          />
          {files.map((u, i) => (
            <FileRow
              key={u.id} u={u} r={rowOf(u)} desktop={desktop} cols={cols} inAlbum={!g.single}
              number={!g.single ? ((usesCatalog(u, rowOf(u)) && u.match?.track_no) || toIntOrNull(str(u.tags.track_no))) : i + 1}
              picture={pictureOfUpload(u, rowOf(u), g, chosen)} picked={picked.has(u.id)} menu={menu === u.id}
              onMenu={(on) => setMenu(on ? u.id : null)}
              onPick={() => onPickRow(u.id)}
              onRowClick={(e) => onRowClick(u, e)}
              onDragStart={() => onDragStart(u.id)}
              onDragOver={() => onDragOver(u.id)} dragged={dragged}
              onPlay={() => onPlay(u, g)}
              onChange={(patch) => setRow(u.id, patch)}
              onEdit={() => {
                const r = rowOf(u);
                if (usesCatalog(u, r)) setRow(u.id, { catalog: false, cover: 'file', title: same(u.title, u.match?.title) ? u.title : (u.match?.title ?? r.title), artist: (u.match?.artists?.length ? u.match.artists : [u.match?.artist ?? r.artist]).join(', ') });
                setEditing(u.id);
              }}
              onAlbum={() => setToAlbum([u.id])} onFind={() => setFinding(u)} onAgain={() => rematch(u)} onRemove={() => removeUpload(u)}
            />
          ))}
        </section>
      ))}
    </>
  );
}

function UploadModals({
  uploads, editing, toAlbum, plPicker, finding, groups, chosen, readyCount, playlists, like,
  rowOf, setRow, setEditing, setToAlbum, setPlPicker, setFinding, setPlaylists, setLike, gather, rematch,
}: {
  uploads: UploadOut[]; editing: number | null; toAlbum: number[] | null; plPicker: boolean; finding: UploadOut | null;
  groups: Map<string, Group>; chosen: Record<string, AlbumChoice>; readyCount: number;
  playlists: { id: string; name: string }[]; like: boolean;
  rowOf: (u: UploadOut) => RowState; setRow: (id: number, patch: Partial<RowState>) => void;
  setEditing: (id: number | null) => void; setToAlbum: (ids: number[] | null) => void;
  setPlPicker: (open: boolean) => void; setFinding: (u: UploadOut | null) => void;
  setPlaylists: (list: { id: string; name: string }[]) => void; setLike: (liked: boolean) => void;
  gather: (ids: number[], into: { key: string } | { title: string; artist: string }) => void;
  rematch: (u: UploadOut, ref?: string | null) => Promise<void>;
}) {
  const edited = editing !== null ? uploads.find((u) => u.id === editing) : undefined;
  return (
    <>
      {edited && <EditNames u={edited} r={rowOf(edited)} onChange={(patch) => setRow(edited.id, patch)} onClose={() => setEditing(null)} />}
      {toAlbum && (
        <AlbumPick
          count={toAlbum.length}
          albums={[...groups.values()].filter((g) => !g.single).map((g) => ({ key: g.key, title: albumOfGroup(g, chosen).title, artist: albumOfGroup(g, chosen).artist, files: g.files.length }))}
          onClose={() => setToAlbum(null)}
          onPick={(into) => gather(toAlbum, into)}
        />
      )}
      {plPicker && (
        <PlaylistsPick title={`${tracksWord(readyCount)} — в плейлисты`} picked={playlists} liked={like} onClose={() => setPlPicker(false)}
          onDone={(list, liked) => { setPlaylists(list); setLike(liked); setPlPicker(false); }} />
      )}
      {finding && (
        <FindRecord u={finding} onClose={() => setFinding(null)} onPick={(ref) => { const u = finding; setFinding(null); void rematch(u, ref); }} />
      )}
    </>
  );
}

export function UploadPage() {
  const desktop = useWideTable();
  const pendingRes = useHubQuery({ queryKey: qk.system.uploads('uploaded'), queryFn: (s) => api.uploads('uploaded', s) });
  const { uploads, setUploads, rows, setRows, chosen, setChosen, cols, setCols, keep, keepName, turnKeep, addUploads } = useUploadFormState(pendingRes);
  const [only, setOnly] = useState<Only>('all');
  const sf = useSearchField('Название, исполнитель, альбом или имя файла');
  const [menu, setMenu] = useState<number | null>(null);
  const [editing, setEditing] = useState<number | null>(null);
  const [toAlbum, setToAlbum] = useState<number[] | null>(null);
  const [finding, setFinding] = useState<UploadOut | null>(null);
  const [playlists, setPlaylists] = useState<{ id: string; name: string }[]>([]);
  const [like, setLike] = useState(false);
  const [tagIds, setTagIds] = useState<number[]>([]);
  const [plPicker, setPlPicker] = useState(false);
  const [moving, setMoving] = useState<{ done: number; of: number } | null>(null);

  const { transfers, setTransfers, dragging, startUpload } = useUploadTransfers(addUploads);
  const setRow = (id: number, patch: Partial<RowState>) => setRows((prev) => ({ ...prev, [id]: { ...prev[id], ...patch } }));
  const rowOf = (u: UploadOut) => rows[u.id] ?? rowFromUpload(u);
  const all = useMemo(() => buildUploadGroups(uploads, rows), [uploads, rows]);
  const groupOf = (u: UploadOut): Group | null => { const k = all.keys.get(u.id); return k ? (all.groups.get(k) ?? null) : null; };
  const albumConfirmed = (g: Group) => !!g.release?.match?.album_ref || (!g.single && (chosen[g.key]?.confirmed ?? g.files.some((u) => rowOf(u).group === g.key)));
  const choose = (g: Group, patch: AlbumChoice) => setChosen((prev) => ({ ...prev, [g.key]: { ...prev[g.key], ...patch } }));

  const included = uploads.filter((u) => rowOf(u).include);
  const ready = included.filter((u) => valid(u, rowOf(u)));
  const toFill = included.filter((u) => !valid(u, rowOf(u)));
  const isNone = (u: UploadOut) => !u.match?.ref;
  const changes = (u: UploadOut) => usesCatalog(u, rowOf(u)) && changesOf(u, !groupOf(u)?.single).length > 0;
  const needle = sf.q.trim().toLocaleLowerCase('ru');
  const matches = (u: UploadOut) => !needle || [u.title, u.artist, u.orig_name, str(u.tags.album), u.match?.title, u.match?.artist, ...(u.match?.artists ?? []), u.match?.album].filter(Boolean).join(' ').toLocaleLowerCase('ru').includes(needle);
  const passes = (u: UploadOut) => matches(u) && (only === 'fill' ? rowOf(u).include && !valid(u, rowOf(u)) : only === 'doubt' ? unsure(u, rowOf(u)) : only === 'changes' ? changes(u) : only === 'none' ? isNone(u) : only === 'twin' ? !!u.twin : true);
  const shown = uploads.filter(passes);
  const inOrder = (files: UploadOut[]) => files.map((u, i) => ({ u, i, at: placeOfUpload(u, rowOf(u)) })).sort((a, b) => (a.at ?? Infinity) - (b.at ?? Infinity) || a.i - b.i).map((x) => x.u);
  const shownGroups = [...all.groups.values()].map((g) => ({ g, files: inOrder(g.files.filter(passes)) })).filter((x) => x.files.length).sort((a, b) => Number(a.g.single) - Number(b.g.single));
  const order = shownGroups.flatMap((x) => x.files);

  const { picked, setPicked, pickRow, startDrag, wasDragged, rowClick, dragOver, gather, setCatalogBatch, flipCatalog, rematch, rematchPicked, removeUpload, removePicked } = useUploadSelection(
    uploads, order, rowOf, setRow, setUploads, setRows, setChosen, setToAlbum,
  );

  const commit = () => void runUploadCommit({
    order, ready, toFillCount: toFill.length, groups: all.groups, chosen, rowOf, groupOf, albumConfirmed,
    playlists, like, tagIds, keepName, keep, setMoving,
    onChunkDone: (done) => setUploads((prev) => prev.filter((u) => !done.has(u.id))),
  });

  const totalSize = uploads.reduce((n, u) => n + u.size, 0);
  const chips: [Only, string, number, boolean?][] = [
    ['all', 'Все', uploads.length],
    ['fill', 'Нужно заполнить', toFill.length, true],
    ['changes', 'Изменится', uploads.filter(changes).length],
    ['doubt', 'Уточню на следующем шаге', uploads.filter((u) => unsure(u, rowOf(u))).length],
    ['none', 'Не найдено', uploads.filter(isNone).length],
    ['twin', 'Уже есть', uploads.filter((u) => u.twin).length],
  ];
  const canCommit = ready.length > 0 && !transfers.some((t) => !t.error) && !moving;

  return (
    <div className="pb-10">
      <PageHeader
        title="Загрузить файлы"
        back="/files"
        sub={uploads.length ? `${uploads.length} ${plural(uploads.length, ['файл', 'файла', 'файлов'])} · ${fmtSize(totalSize)}` : undefined}
        right={uploads.length > 0 ? (
          <span className="flex min-w-0 items-center gap-1.5 pr-1">
            {sf.open ? <span className="flex w-36 min-w-0 sm:w-56 md:w-80">{sf.field(needle ? shown.length : null)}</span> : <IconButton icon="search" label="Поиск по файлам (Ctrl+F)" onClick={sf.show} />}
            <Button variant="primary" small icon="check" busy={!!moving} disabled={!canCommit} onClick={commit} className={cx('shrink-0 whitespace-nowrap max-sm:px-2.5', sf.open && 'max-sm:hidden')}>
              {moving ? (
                <>
                  <span className="hidden sm:inline">Переношу {moving.done} из {moving.of}</span>
                  <span className="tabular-nums sm:hidden">{moving.done}/{moving.of}</span>
                </>
              ) : (
                <>
                  <span className="hidden sm:inline">Перенести {tracksWord(ready.length)}</span>
                  <span className="sm:hidden">Перенести</span>
                </>
              )}
            </Button>
          </span>
        ) : undefined}
        toolbar={uploads.length > 0 && <Steps at={1} />}
      />

      {dragging && (
        <div className="pointer-events-none fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-6" aria-hidden="true">
          <div className="flex flex-col items-center gap-3 rounded-2xl border-2 border-dashed border-accent bg-surface px-10 py-8 text-accent">
            <Icon name="upload" size={32} />
            <span className="font-semibold">Отпустите, чтобы загрузить</span>
          </div>
        </div>
      )}

      <UploadDropAndTransfers
        desktop={desktop}
        hasUploads={uploads.length > 0}
        transfers={transfers}
        onFiles={(files) => void startUpload(files)}
        onDismissTransfer={(key) => setTransfers((prev) => prev.filter((x) => x.key !== key))}
      />

      {uploads.length > 0 && (
        <AfterImport
          className="mx-4 mt-3 lg:mx-6" count={ready.length} like={like} onLike={setLike}
          playlists={playlists} onPlaylists={setPlaylists} onPickPlaylists={() => setPlPicker(true)}
          tagIds={tagIds} onTags={setTagIds} keepName={keepName} keep={keep} onKeep={turnKeep}
        />
      )}

      {pendingRes.loading && !uploads.length ? (
        <Loading text="Проверяю незавершённые загрузки…" />
      ) : pendingRes.error && !uploads.length ? (
        <ErrorState text={pendingRes.error} onRetry={() => pendingRes.reload()} />
      ) : uploads.length === 0 ? null : (
        <>
          <div className="flex flex-wrap items-center gap-2 px-4 pt-4 lg:px-6">
            <div className="min-w-0 flex-1">
              <Segmented
                label="Какие файлы показывать"
                value={only}
                onChange={(id) => setOnly(only === id ? 'all' : id)}
                options={chips.filter(([id, , n]) => id === 'all' || id === only || n > 0).map(([id, label, n, urgent]) => ({ value: id, label, count: n, urgent: !!urgent }))}
              />
            </div>
          </div>
          {toFill.length > 0 && (
            <p className="px-4 pt-2 text-xs text-muted lg:px-6">
              {tracksWord(toFill.length)} без названия или исполнителя не {plural(toFill.length, ['перенесётся', 'перенесутся', 'перенесутся'])}, пока вы {plural(toFill.length, ['его', 'их', 'их'])} не заполните — метка «Нужно заполнить». Остальные {ready.length} можно переносить.
            </p>
          )}
          {only === 'doubt' && <p className="px-4 pt-2 text-xs text-muted lg:px-6">В каталоге есть похожая запись, но не точно эта: другая длина или версия. Такие треки переносятся со своими тегами, а на следующем шаге запись каталога скачивается и сравнивается с вашим файлом по звуку.</p>}
          <UploadGroupsSection
            desktop={desktop} cols={cols} onCols={setCols} shownCount={shown.length} needle={needle} shownGroups={shownGroups}
            chosen={chosen} rowOf={rowOf} albumConfirmed={albumConfirmed} choose={choose} setCatalogBatch={setCatalogBatch}
            picked={picked} menu={menu} setMenu={setMenu}
            onPickRow={pickRow}
            onRowClick={rowClick}
            onDragStart={startDrag}
            onDragOver={dragOver} dragged={wasDragged}
            onPlay={(u, g) => listen(asListenTrack(u, rowOf(u), g, chosen, albumConfirmed(g)), order.map((x) => { const gx = groupOf(x); return asListenTrack(x, rowOf(x), gx, chosen, !!gx && albumConfirmed(gx)); }), 'upload')}
            setRow={setRow} setEditing={setEditing} setToAlbum={setToAlbum} setFinding={setFinding}
            rematch={(u) => void rematch(u)} removeUpload={(u) => void removeUpload(u)}
          />
        </>
      )}

      <UploadSelectionBar
        count={picked.size}
        anyCatalog={uploads.some((u) => picked.has(u.id) && usesCatalog(u, rowOf(u)))}
        onToAlbum={() => setToAlbum([...picked])}
        onFlipCatalog={flipCatalog}
        onRematch={() => void rematchPicked()}
        onRemove={() => void removePicked()}
        onClear={() => setPicked(new Set())}
      />
      <UploadModals
        uploads={uploads} editing={editing} toAlbum={toAlbum} plPicker={plPicker} finding={finding}
        groups={all.groups} chosen={chosen} readyCount={ready.length} playlists={playlists} like={like}
        rowOf={rowOf} setRow={setRow} setEditing={setEditing} setToAlbum={setToAlbum} setPlPicker={setPlPicker}
        setFinding={setFinding} setPlaylists={setPlaylists} setLike={setLike} gather={gather} rematch={rematch}
      />
    </div>
  );
}
