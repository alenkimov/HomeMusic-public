import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, apiSessionSignal, errorMessage, uploadCoverUrl } from '../api/client';
import type { UploadAlbumIn, UploadOut, UploadTrackIn } from '../api/types';
import { Icon } from '../components/Icon';
import { useSearchField } from '../components/ListSearch';
import { PlaylistsPick } from '../components/PlaylistsButton';
import { Button, Empty, ErrorState, IconButton, Loading, PageHeader, ProgressBar, Segmented, cx } from '../components/ui';
import { useWideTable } from '../lib/desktop';
import { fmtSize, plural, toIntOrNull, tracksWord } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { imageUrl } from '../lib/img';
import { listen } from '../lib/listen';
import { type ListenTrack } from '../lib/listenTrack';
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
  byCount,
  catAlbum,
  changesOf,
  filesFromDrop,
  isAudioFile,
  isVersion,
  low,
  rowFromUpload,
  same,
  savedForm,
  str,
  unsure,
  usesCatalog,
  valid,
  type AlbumChoice,
  type Columns,
  type Group,
  type Only,
  type Picture,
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

export function UploadPage() {
  const desktop = useWideTable();
  const pendingRes = useHubQuery({
    queryKey: qk.system.uploads('uploaded'),
    queryFn: (s) => api.uploads('uploaded', s),
  });
  const [uploads, setUploads] = useState<UploadOut[]>([]);
  const [rows, setRows] = useState<Record<number, RowState>>({});
  const saved = useRef<SavedForm>(savedForm());
  const [chosen, setChosen] = useState<Record<string, AlbumChoice>>(() => saved.current.chosen); // by an album's key
  const [transfers, setTransfers] = useState<Transfer[]>([]);
  const [dragging, setDragging] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const folderRef = useRef<HTMLInputElement>(null);
  const [only, setOnly] = useState<Only>('all');
  const sf = useSearchField('Название, исполнитель, альбом или имя файла');
  const [menu, setMenu] = useState<number | null>(null); // the row whose menu is open
  const [editing, setEditing] = useState<number | null>(null); // the file whose names are being written
  const [toAlbum, setToAlbum] = useState<number[] | null>(null); // the files an album is being chosen for
  const [cols, setColsState] = useState<Columns>(() => {
    try {
      return { file: false, size: true, quality: true, ...(JSON.parse(localStorage.getItem(COLS_KEY) ?? '{}') as Partial<Columns>) };
    } catch {
      return { file: false, size: true, quality: true };
    }
  });
  const setCols = (next: Columns) => {
    setColsState(next);
    try { localStorage.setItem(COLS_KEY, JSON.stringify(next)); } catch { /* it lasts for this page then */ }
  };
  const [finding, setFinding] = useState<UploadOut | null>(null); // the file a record is being picked for
  const [playlists, setPlaylists] = useState<{ id: string; name: string }[]>([]);
  const [like, setLike] = useState(false);
  // What is uploaded is kept together in a playlist of the day («Загружено 14 ноября»), so that tracks nobody put
  // anywhere can still be found as one list. Turned off, it stays off on this device.
  const [keep, setKeep] = useState(() => { try { return localStorage.getItem(KEEP_OFF) !== '1'; } catch { return true; } });
  const keepName = useMemo(() => `Загружено ${new Date().toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' }).replace(/\s*г\.$/, '')}`, []);
  const turnKeep = (on: boolean) => {
    setKeep(on);
    try { if (on) localStorage.removeItem(KEEP_OFF); else localStorage.setItem(KEEP_OFF, '1'); } catch { /* the choice lasts for this page then */ }
  };
  const [tagIds, setTagIds] = useState<number[]>([]); // the imported tracks get these tags of one's own
  const [plPicker, setPlPicker] = useState(false);
  const [moving, setMoving] = useState<{ done: number; of: number } | null>(null);
  const [picked, setPicked] = useState<Set<number>>(new Set()); // the files picked to act on together
  const drag = useRef<{ from: number; moved: boolean } | null>(null); // a drag from a row's number picks the rows passed
  const anchor = useRef<number | null>(null); // the row a Shift+click picks from

  const addUploads = useCallback((list: UploadOut[]) => {
    setUploads((prev) => {
      const seen = new Set(prev.map((u) => u.id));
      return [...prev, ...list.filter((u) => !seen.has(u.id))];
    });
    setRows((prev) => {
      const next = { ...prev };
      for (const u of list) if (!next[u.id]) next[u.id] = { ...rowFromUpload(u), ...saved.current.rows[u.id] };
      return next;
    });
  }, []);

  useEffect(() => {
    if (pendingRes.data) addUploads(pendingRes.data);
  }, [pendingRes.data, addUploads]);

  // what was chosen is kept on the device (`savedForm`): once the waiting files are known — of them only
  useEffect(() => {
    if (pendingRes.loading) return;
    try {
      if (!uploads.length) {
        localStorage.removeItem(FORM_KEY);
        return;
      }
      const out: SavedForm = { rows: {}, chosen };
      for (const u of uploads) {
        const r = rows[u.id];
        if (!r) continue;
        const own = rowFromUpload(u);
        const diff = Object.fromEntries(Object.entries(r).filter(([k, v]) => v !== (own as unknown as Record<string, unknown>)[k]));
        if (Object.keys(diff).length) out.rows[u.id] = diff;
      }
      localStorage.setItem(FORM_KEY, JSON.stringify(out));
    } catch {
      /* no storage: the choices last for this page */
    }
  }, [rows, chosen, uploads, pendingRes.loading]);

  // a folder is picked by an input of its own: the attribute is not one React knows
  useEffect(() => folderRef.current?.setAttribute('webkitdirectory', ''), []);

  const startUpload = useCallback(
    async (files: File[]) => {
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
      // Sequential: one slow mobile uplink is better used by one file at a time.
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
    },
    [addUploads],
  );

  useEffect(() => {
    if (handoff.length) {
      const files = handoff;
      handoff = [];
      void startUpload(files);
    }
  }, [startUpload]);

  // Files dropped anywhere on the page.
  useEffect(() => {
    let depth = 0;
    const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes('Files');
    const enter = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth++;
      setDragging(true);
    };
    const over = (e: DragEvent) => hasFiles(e) && e.preventDefault();
    const leave = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (!depth) setDragging(false);
    };
    const drop = (e: DragEvent) => {
      if (!hasFiles(e) || !e.dataTransfer) return;
      e.preventDefault();
      depth = 0;
      setDragging(false);
      void filesFromDrop(e.dataTransfer).then((files) => { if (files.length) void startUpload(files); });
    };
    window.addEventListener('dragenter', enter);
    window.addEventListener('dragover', over);
    window.addEventListener('dragleave', leave);
    window.addEventListener('drop', drop);
    return () => {
      window.removeEventListener('dragenter', enter);
      window.removeEventListener('dragover', over);
      window.removeEventListener('dragleave', leave);
      window.removeEventListener('drop', drop);
    };
  }, [startUpload]);

  const setRow = (id: number, patch: Partial<RowState>) => setRows((prev) => ({ ...prev, [id]: { ...prev[id], ...patch } }));
  const rowOf = (u: UploadOut) => rows[u.id] ?? rowFromUpload(u);

  const removeUpload = async (u: UploadOut) => {
    const ok = await confirmDialog({ title: 'Убрать файл?', body: u.orig_name, okLabel: 'Убрать', danger: true });
    if (!ok) return;
    if (await attempt(() => api.deleteUpload(u.id))) setUploads((prev) => prev.filter((x) => x.id !== u.id));
  };

  /** The picked files go off the list — and off the server: they were only waiting here. */
  const removePicked = async () => {
    const out = uploads.filter((u) => picked.has(u.id));
    const ok = await confirmDialog({ title: `Убрать из списка: ${tracksWord(out.length)}?`, body: 'Эти загруженные файлы удалятся с сервера. Библиотеку и исходные файлы на вашем компьютере это не затронет.', okLabel: 'Убрать', danger: true });
    if (!ok) return;
    const gone = new Set<number>();
    for (const u of out) if (await attempt(() => api.deleteUpload(u.id))) gone.add(u.id);
    setUploads((prev) => prev.filter((u) => !gone.has(u.id)));
    setPicked(new Set());
  };

  /** The record of the catalog a file is, picked by hand (or looked for again): the row is the catalog's then. */
  const rematch = async (u: UploadOut, ref?: string | null) => {
    const next = await attempt(() => api.matchUpload(u.id, ref));
    if (!next) return;
    setUploads((prev) => prev.map((x) => (x.id === u.id ? next : x)));
    const taken = ref ? true : next.match?.state === 'found';
    setRow(u.id, { catalog: taken, cover: taken && next.match?.cover_url ? 'catalog' : 'file' });
  };

  /** Every file's album: the catalog's release when its record is taken; else the file's own album — the same one
   * when a release of that name and artist is among the files (a track the catalog does not know stays with its
   * album); none — a single. */
  const all = useMemo(() => {
    const row = (u: UploadOut) => rows[u.id] ?? rowFromUpload(u);
    const releases = new Map<string, string>(); // name|artist -> the release's key
    const keys = new Map<number, string | null>();
    // what a file itself calls its album: files that say the same are one album, whatever the catalog calls its artist
    const ownAlbum = (u: UploadOut) => (u.single || !str(u.tags.album).trim() ? null : `${low(str(u.tags.album))}|${low(str(u.tags.album_artist) || u.artists?.[0])}`);
    for (const u of uploads) {
      const a = usesCatalog(u, row(u)) ? catAlbum(u) : null;
      if (!a) continue;
      const k = `c|${low(a)}|${low(u.match?.album_artist ?? u.match?.artist)}`;
      keys.set(u.id, k);
      releases.set(`${low(a)}|${low(u.match?.album_artist ?? u.match?.artist)}`, k);
      const own = ownAlbum(u);
      // …so a file's own album leads to the release its neighbours went into — when the release is of that name
      if (own && same(str(u.tags.album), a) && !releases.has(own)) releases.set(own, k);
    }
    for (const u of uploads) {
      if (keys.has(u.id)) continue;
      const r = row(u);
      const a = r.album.trim();
      // a single: an «album» of its own. So is a file filed by a record of the catalog that stands on no album —
      // whatever album its own tags name: the record is what it goes in by
      if (!a || same(a, r.title) || usesCatalog(u, r)) {
        keys.set(u.id, `s|${u.id}`);
        continue;
      }
      const by = str(u.tags.album_artist) || u.artists?.[0] || r.artist;
      keys.set(u.id, releases.get(`${low(a)}|${low(by)}`) ?? (same(a, str(u.tags.album)) ? releases.get(ownAlbum(u) ?? '') : undefined) ?? `o|${low(a)}|${low(by)}`);
    }
    // …and a file put into an album by hand is of that album, whatever it says
    const natural = new Map(keys);
    for (const u of uploads) {
      const said = row(u).group;
      if (said !== undefined) keys.set(u.id, said);
    }
    const groups = new Map<string, Group>();
    for (const u of uploads) {
      const k = keys.get(u.id);
      if (!k) continue;
      const g = groups.get(k) ?? groups.set(k, { key: k, single: k.startsWith('s|'), files: [], release: null, titles: [], artists: [], years: [], cat: { title: null, artist: null, year: null }, agree: { title: false, artist: false, year: false }, pictures: [], title: '', artist: '', year: '', cover: null }).get(k)!;
      g.files.push(u);
    }
    for (const g of groups.values()) {
      // the release is the album's own files' — not that of a file brought in from elsewhere by hand
      const taken = g.files.filter((u) => usesCatalog(u, row(u)) && (g.single || !!catAlbum(u)) && natural.get(u.id) === g.key);
      g.release = taken[0] ?? null;
      const m = g.release?.match;
      const own = g.single ? g.files : g.files.filter((u) => !u.single);
      g.titles = byCount([m ? catAlbum(g.release!) : null, ...own.map((u) => str(u.tags.album))]);
      // the release's main artist, everyone it is credited to as one line («Medoi The Maid, Lieath»), and what the files say
      g.artists = byCount([m?.album_artist ?? (g.single ? m?.artist : null) ?? null, (m?.album_artists?.length ?? 0) > 1 ? m!.album_artists!.join(', ') : null, ...own.map((u) => str(u.tags.album_artist) || u.artists?.[0])]);
      g.years = byCount([m?.year ? String(m.year) : null, ...own.map((u) => str(u.tags.year).slice(0, 4))]);
      g.title = (m ? catAlbum(g.release!) : null) ?? g.titles[0] ?? '';
      g.artist = m?.album_artist ?? (g.single ? m?.artist : null) ?? g.artists[0] ?? '';
      g.year = m?.year ? String(m.year) : (g.years[0] ?? '');
      g.cat = { title: m ? catAlbum(g.release!) : null, artist: m ? (m.album_artist ?? (g.single ? (m.artist ?? null) : null)) : null, year: m?.year ? String(m.year) : null };
      g.agree = {
        title: own.some((u) => same(str(u.tags.album), g.cat.title)),
        artist: own.some((u) => same(str(u.tags.album_artist) || u.artists?.[0], g.cat.artist)),
        year: own.some((u) => str(u.tags.year).slice(0, 4) === g.cat.year),
      };
      const pics = new Map<string, Picture>();
      const withCat = taken.find((u) => u.match?.cover_url);
      if (withCat) pics.set('catalog', { key: 'catalog', url: imageUrl(withCat.match!.cover_url!) as string, from: 'catalog', upload: withCat.id, count: 0 });
      for (const u of g.files) {
        const info = u.tags.cover_info;
        if (!u.tags.has_cover) continue;
        const key = `f:${info?.hash ?? u.id}`;
        const p = pics.get(key);
        if (p) p.count++;
        else pics.set(key, { key, url: uploadCoverUrl(u.id), from: 'file', upload: u.id, count: 1, info });
      }
      g.pictures = [...pics.values()].sort((a, b) => Number(b.from === 'catalog') - Number(a.from === 'catalog') || b.count - a.count);
      g.cover = g.pictures[0]?.key ?? null;
    }
    return { keys, groups };
  }, [uploads, rows]);

  const albumOf = (g: Group) => {
    const c = chosen[g.key] ?? {};
    // the catalog's release is called as the catalog calls it: a name of one's own is for an album taken off it
    if (g.release) return { title: g.title, artist: g.artist, year: g.year, cover: g.pictures.find((p) => p.key === (c.cover ?? g.cover)) ?? null };
    return { title: c.title ?? g.title, artist: c.artist ?? g.artist, year: c.year ?? g.year, cover: g.pictures.find((p) => p.key === (c.cover ?? g.cover)) ?? null };
  };
  const choose = (g: Group, patch: AlbumChoice) => setChosen((prev) => ({ ...prev, [g.key]: { ...prev[g.key], ...patch } }));
  const albumConfirmed = (g: Group) => !!g.release?.match?.album_ref
    || (!g.single && (chosen[g.key]?.confirmed ?? g.files.some((u) => rowOf(u).group === g.key)));
  const groupOf = (u: UploadOut): Group | null => {
    const k = all.keys.get(u.id);
    return k ? (all.groups.get(k) ?? null) : null;
  };

  const included = uploads.filter((u) => rowOf(u).include);
  const ready = included.filter((u) => valid(u, rowOf(u)));
  const toFill = included.filter((u) => !valid(u, rowOf(u)));
  const isNone = (u: UploadOut) => !u.match?.ref;
  const changes = (u: UploadOut) => usesCatalog(u, rowOf(u)) && changesOf(u, !groupOf(u)?.single).length > 0;
  const counts = {
    fill: toFill.length,
    doubt: uploads.filter((u) => unsure(u, rowOf(u))).length,
    changes: uploads.filter(changes).length,
    none: uploads.filter(isNone).length,
    twin: uploads.filter((u) => u.twin).length,
  };
  // the search of the page: by what a file is called here — its own names, the catalog's, its album, the file's name
  const needle = sf.q.trim().toLocaleLowerCase('ru');
  const matches = (u: UploadOut) => !needle || [u.title, u.artist, u.orig_name, str(u.tags.album), u.match?.title, u.match?.artist, ...(u.match?.artists ?? []), u.match?.album].filter(Boolean).join(' ').toLocaleLowerCase('ru').includes(needle);
  const passes = (u: UploadOut) =>
    matches(u) && (only === 'fill' ? rowOf(u).include && !valid(u, rowOf(u)) : only === 'doubt' ? unsure(u, rowOf(u)) : only === 'changes' ? changes(u) : only === 'none' ? isNone(u) : only === 'twin' ? !!u.twin : true);
  const shown = uploads.filter(passes);
  // the albums, then the singles — each in the order its files came
  /** A file's place in its album: the catalog's where its record is taken, else the file's own (none: not said). */
  const placeOf = (u: UploadOut): number | null => {
    const r = rowOf(u);
    const disc = toIntOrNull(str(u.tags.disc_no)) ?? 1;
    const no = (usesCatalog(u, r) && u.match?.track_no) || toIntOrNull(str(u.tags.track_no));
    return no ? disc * 1000 + no : null;
  };
  // an album's files stand as its tracks do: by their numbers, the ones without a number after them, as they came
  const inOrder = (files: UploadOut[]) => files.map((u, i) => ({ u, i, at: placeOf(u) })).sort((a, b) => (a.at ?? Infinity) - (b.at ?? Infinity) || a.i - b.i).map((x) => x.u);
  const shownGroups = [...all.groups.values()].map((g) => ({ g, files: inOrder(g.files.filter(passes)) })).filter((x) => x.files.length).sort((a, b) => Number(a.g.single) - Number(b.g.single));

  /** The picture a file is shown with — and filed with: its album's, or a single's own choice. */
  const pictureOf = (u: UploadOut): string | null => {
    const g = groupOf(u);
    if (g) return albumOf(g).cover?.url ?? null;
    const r = rowOf(u);
    const theirs = usesCatalog(u, r) && u.match?.cover_url ? (imageUrl(u.match.cover_url) as string) : null;
    const mine = u.tags.has_cover ? uploadCoverUrl(u.id) : null;
    return r.cover === 'catalog' ? (theirs ?? mine) : (mine ?? theirs);
  };
  /** The files as the tracks of the app's player: a tap on a cover plays from that file on, down the page. */
  const asTrack = (u: UploadOut): ListenTrack => {
    const r = rowOf(u);
    const by = usesCatalog(u, r);
    const g = groupOf(u);
    return {
      ref: `up:${u.id}`,
      title: by ? (same(u.title, u.match?.title) ? u.title : (u.match?.title ?? u.title)) : r.title || u.title,
      artist: by ? (u.match?.artists?.length ? u.match.artists.join(', ') : (u.match?.artist ?? '')) : r.artist,
      cover_url: pictureOf(u),
      cover_small_url: pictureOf(u),
      album: g && albumConfirmed(g) ? albumOf(g).title : undefined,
      duration_s: u.duration_s ? Math.round(u.duration_s) : null,
    };
  };
  const order = shownGroups.flatMap((x) => x.files);
  const play = (u: UploadOut) => listen(asTrack(u), order.map(asTrack), 'upload');

  /** Put these files into one album: one of the page's, or a new one of this name. */
  const gather = (ids: number[], into: { key: string } | { title: string; artist: string }) => {
    const key = 'key' in into ? into.key : `m|${Date.now()}`;
    setChosen((prev) => ({ ...prev, [key]: { ...prev[key], ...('key' in into ? {} : { title: into.title, artist: into.artist }), confirmed: true } }));
    setRows((prev) => ({ ...prev, ...Object.fromEntries(ids.map((id) => [id, { ...(prev[id] ?? rowFromUpload(uploads.find((u) => u.id === id)!)), group: key }])) }));
    setToAlbum(null);
    setPicked(new Set());
  };
  /** An album's files off the catalog's records (it is an album of one's own then, written by hand) — or back on them. */
  const linkAlbum = (g: Group, on: boolean) => {
    const list = g.files.filter((u) => !!u.match?.ref && usesCatalog(u, rowOf(u)) !== on);
    setRows((prev) => ({ ...prev, ...Object.fromEntries(list.map((u) => [u.id, { ...(prev[u.id] ?? rowFromUpload(u)), catalog: on, cover: on && u.match?.cover_url ? 'catalog' as const : 'file' as const }])) }));
  };
  const chosenFiles = () => uploads.filter((u) => picked.has(u.id));
  /** The picked files as the files say, or — when none of them is the catalog's just now — as the catalog says. */
  const flipCatalog = () => {
    const list = chosenFiles().filter((u) => !!u.match?.ref);
    const off = list.some((u) => usesCatalog(u, rowOf(u)));
    setRows((prev) => ({ ...prev, ...Object.fromEntries(list.map((u) => [u.id, { ...(prev[u.id] ?? rowFromUpload(u)), catalog: !off, cover: !off && u.match?.cover_url ? 'catalog' as const : 'file' as const }])) }));
    toast(off ? `Как в файле: ${tracksWord(list.length)}` : `Данные каталога: ${tracksWord(list.length)}`, 'success');
  };
  const rematchPicked = async () => {
    const list = chosenFiles();
    toast(`Сверяю заново: ${tracksWord(list.length)}…`, 'info');
    for (const u of list) await rematch(u);
    toast('Сверка закончена', 'success');
  };
  /** A click on a row while rows are being picked, or with Ctrl / Shift: it picks, as in a playlist. */
  const rowClick = (u: UploadOut, e: { ctrlKey: boolean; metaKey: boolean; shiftKey: boolean }) => {
    if (e.shiftKey && anchor.current !== null) {
      const ids = order.map((x) => x.id);
      const a = ids.indexOf(anchor.current);
      const b = ids.indexOf(u.id);
      if (a >= 0 && b >= 0) setPicked((prev) => new Set([...prev, ...ids.slice(Math.min(a, b), Math.max(a, b) + 1)]));
      return true;
    }
    if (e.ctrlKey || e.metaKey || picked.size > 0) {
      anchor.current = u.id;
      togglePick(u.id);
      return true;
    }
    return false;
  };
  const togglePick = (id: number) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  /** The rows from the one the drag began at to this one, as they stand on the page. */
  const dragOver = (id: number) => {
    const d = drag.current;
    if (!d || (id === d.from && !d.moved)) return;
    d.moved = true;
    const ids = order.map((u) => u.id);
    const a = ids.indexOf(d.from);
    const b = ids.indexOf(id);
    if (a < 0 || b < 0) return;
    setPicked((prev) => new Set([...prev, ...ids.slice(Math.min(a, b), Math.max(a, b) + 1)]));
  };
  // the page's own keys: Ctrl+A picks every file shown, Esc drops the pick; a drag ends wherever the button is let go
  const shownIds = order.map((u) => u.id).join(',');
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement | null)?.closest('input, textarea, select, [contenteditable="true"]') || document.querySelector('[role="dialog"]');
      if (typing) return;
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.code === 'KeyA' && shownIds) {
        e.preventDefault();
        setPicked(new Set(shownIds.split(',').map(Number)));
      } else if (e.key === 'Escape') setPicked(new Set());
    };
    const up = () => window.setTimeout(() => (drag.current = null), 0); // after the click that ends the drag
    window.addEventListener('keydown', key);
    window.addEventListener('pointerup', up);
    return () => {
      window.removeEventListener('keydown', key);
      window.removeEventListener('pointerup', up);
    };
  }, [shownIds]);

  const uploadingNow = transfers.some((t) => !t.error);
  const canCommit = ready.length > 0 && !uploadingNow && !moving;

  const trackIn = (u: UploadOut): UploadTrackIn => {
    const r = rowOf(u);
    const g = groupOf(u);
    return {
      upload_id: u.id, catalog: usesCatalog(u, r), also_title: r.also && usesCatalog(u, r) && !same(u.title, u.match?.title) ? u.title : null, version_of_match: isVersion(u, r), no_check: !!r.skip && !usesCatalog(u, r), title: r.title.trim(), artist: r.artist.trim(), year: toIntOrNull(r.year),
      album_key: g && albumConfirmed(g) ? g.key : null, cover: r.cover, replace_track_id: r.replace && u.twin ? u.twin.track_id : null,
    };
  };
  /** What a file is called once it is in: the catalog's name where its record is taken (in the file's own case). */
  const titleOf = (u: UploadOut) => {
    const r = rowOf(u);
    return (usesCatalog(u, r) ? (same(u.title, u.match?.title) ? u.title : (u.match?.title ?? u.title)) : r.title.trim() || u.title) || u.orig_name;
  };
  const albumIn = (g: Group): UploadAlbumIn => {
    const a = albumOf(g);
    return {
      key: g.key, single: g.single, title: g.single ? titleOf(g.files[0]) : a.title.trim() || g.title, album_artist: a.artist.trim() || g.artist || 'Various Artists', year: toIntOrNull(a.year), release_of: g.release?.id ?? null,
      cover_of_match: a.cover?.from === 'catalog' ? a.cover.upload : null, cover_of_file: a.cover?.from === 'file' ? a.cover.upload : null,
    };
  };

  /** The files go in by parts, so that the page says how far it has got; what went in leaves the list. The ones
   * that lack a name stay on the page. Then the second step: the weak files are looked for anew there, and the
   * records that were only like their files are settled by the sound. */
  const commit = async () => {
    const session = apiSessionSignal();
    const list = [...order.filter((u) => ready.includes(u)), ...ready.filter((u) => !order.includes(u))]; // an album's files together
    const albums = new Map([...all.groups.values()].map((g) => [g.key, albumIn(g)]));
    let imported = 0;
    let weak = 0;
    let doubts = 0;
    const tracks: number[] = [];
    setMoving({ done: 0, of: list.length });
    for (let i = 0; i < list.length; i += CHUNK) {
      if (session.aborted) return;
      const part = list.slice(i, i + CHUNK).map(trackIn);
      const res = await attempt(() =>
        api.commitUploads({ tracks: part, albums: [...new Set(part.map((t) => t.album_key).filter((k): k is string => !!k))].map((k) => albums.get(k)!), playlist_ids: playlists.map((p) => p.id), star: like, tag_ids: tagIds, keep_in: keep ? keepName : null }, session));
      if (session.aborted) return;
      if (!res) break;
      imported += res.imported;
      weak += res.weak;
      doubts += res.unsure;
      tracks.push(...res.track_ids);
      const done = new Set(part.map((t) => t.upload_id));
      setUploads((prev) => prev.filter((u) => !done.has(u.id)));
      setMoving({ done: Math.min(i + CHUNK, list.length), of: list.length });
    }
    setMoving(null);
    if (!imported) return;
    const whole = imported === list.length && !toFill.length;
    if (weak || doubts) {
      if (weak) await attempt(() => api.qualityStart(tracks));
      if (session.aborted) return;
      toast(`Перенесено: ${tracksWord(imported)}. Дальше — качество звука: ${[weak ? `слабых файлов ${weak}` : null, doubts ? `уточнить по звуку ${doubts}` : null].filter(Boolean).join(', ')}`, 'success');
      if (whole) navigate('/quality', { replace: true });
      return;
    }
    toast(`Перенесено: ${tracksWord(imported)}`, 'success');
    if (whole) navigate('/files', { replace: true });
  };

  const totalSize = uploads.reduce((n, u) => n + u.size, 0);
  const chips: [Only, string, number, boolean?][] = [
    ['all', 'Все', uploads.length],
    ['fill', 'Нужно заполнить', counts.fill, true],
    ['changes', 'Изменится', counts.changes],
    ['doubt', 'Уточню на следующем шаге', counts.doubt],
    ['none', 'Не найдено', counts.none],
    ['twin', 'Уже есть', counts.twin],
  ];

  const importButton = uploads.length > 0 && (
    <span className="flex min-w-0 items-center gap-1.5">
      {/* the page's own search, in the browser's find's place (Ctrl+F): that one sees only the rows drawn */}
      {sf.open ? <span className="flex w-40 min-w-0 md:w-80">{sf.field(needle ? shown.length : null)}</span> : <IconButton icon="search" label="Поиск по файлам (Ctrl+F)" onClick={sf.show} />}
      <Button variant="primary" small icon="check" busy={!!moving} disabled={!canCommit} onClick={commit}>
        {moving ? `Переношу ${moving.done} из ${moving.of}` : `Перенести ${tracksWord(ready.length)}`}
      </Button>
    </span>
  );

  const pick = (label: string, ref: React.RefObject<HTMLInputElement | null>) => (
    <Button small onClick={() => ref.current?.click()}>
      {label}
    </Button>
  );

  const row = (u: UploadOut, g: Group | null, at: number) => (
    <FileRow
      key={u.id}
      u={u}
      r={rowOf(u)}
      desktop={desktop}
      cols={cols}
      inAlbum={!!g && !g.single}
      number={g && !g.single ? ((usesCatalog(u, rowOf(u)) && u.match?.track_no) || toIntOrNull(str(u.tags.track_no))) : at + 1}
      picture={pictureOf(u)}
      picked={picked.has(u.id)}
      menu={menu === u.id}
      onMenu={(on) => setMenu(on ? u.id : null)}
      onPick={() => {
        anchor.current = u.id;
        togglePick(u.id);
      }}
      onRowClick={(e) => rowClick(u, e)}
      onDragStart={() => (drag.current = { from: u.id, moved: false })}
      onDragOver={() => dragOver(u.id)}
      dragged={() => !!drag.current?.moved}
      onPlay={() => play(u)}
      onChange={(patch) => setRow(u.id, patch)}
      onEdit={() => {
        const r = rowOf(u);
        // the names are written by hand from what the row shows now: the catalog's, where its record was taken
        if (usesCatalog(u, r)) setRow(u.id, { catalog: false, cover: 'file', title: same(u.title, u.match?.title) ? u.title : (u.match?.title ?? r.title), artist: (u.match?.artists?.length ? u.match.artists : [u.match?.artist ?? r.artist]).join(', ') });
        setEditing(u.id);
      }}
      onAlbum={() => setToAlbum([u.id])}
      onFind={() => setFinding(u)}
      onAgain={() => void rematch(u)}
      onRemove={() => void removeUpload(u)}
    />
  );

  return (
    <div className="pb-10">
      <PageHeader title="Загрузить файлы" back="/files" sub={uploads.length ? `${uploads.length} ${plural(uploads.length, ['файл', 'файла', 'файлов'])} · ${fmtSize(totalSize)}` : undefined}
        right={importButton || undefined} toolbar={uploads.length > 0 && <Steps at={1} />} />

      {dragging && (
        <div className="pointer-events-none fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-6" aria-hidden="true">
          <div className="flex flex-col items-center gap-3 rounded-2xl border-2 border-dashed border-accent bg-surface px-10 py-8 text-accent">
            <Icon name="upload" size={32} />
            <span className="font-semibold">Отпустите, чтобы загрузить</span>
          </div>
        </div>
      )}

      <div className="px-4 lg:px-6">
        {[fileRef, folderRef].map((ref, i) => (
          <input
            key={i}
            ref={ref}
            type="file"
            multiple
            accept={i === 0 ? AUDIO_ACCEPT : undefined}
            className="hidden"
            onChange={(e) => {
              const files = Array.from(e.target.files ?? []).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
              e.target.value = '';
              if (files.length) void startUpload(files);
            }}
          />
        ))}
        <div className={cx('flex items-center gap-3 rounded-2xl border-2 border-dashed border-line bg-surface', uploads.length ? 'px-4 py-3' : 'flex-col px-4 py-8 text-center')}>
          <span className={cx('flex shrink-0 items-center justify-center rounded-full bg-accent text-on-accent', uploads.length ? 'h-9 w-9' : 'h-12 w-12')}>
            <Icon name="upload" size={uploads.length ? 18 : 24} />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block font-semibold">{uploads.length ? 'Добавить ещё' : 'Перетащите сюда аудиофайлы или папку'}</span>
            <span className="block text-xs text-muted">{uploads.length ? 'Перетащите файлы или папку в любое место страницы' : 'MP3, M4A, FLAC, OGG/Opus, WAV · до 500 МБ на файл · папка читается вместе с подпапками'}</span>
          </span>
          <span className="flex shrink-0 flex-wrap justify-center gap-2">
            {pick('Выбрать файлы', fileRef)}
            {desktop && pick('Выбрать папку', folderRef)}
          </span>
        </div>
      </div>

      {transfers.length > 0 && (
        <div className="mx-4 mt-3 rounded-2xl bg-surface p-3 lg:mx-6" aria-label="Передача файлов">
          {(() => {
            const going = transfers.find((t) => !t.error);
            const failed = transfers.filter((t) => t.error);
            return (
              <>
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
                    <IconButton icon="x" size={16} label="Убрать" onClick={() => setTransfers((prev) => prev.filter((x) => x.key !== t.key))} />
                  </div>
                ))}
              </>
            );
          })()}
        </div>
      )}

      {uploads.length > 0 && (
        <AfterImport
          className="mx-4 mt-3 lg:mx-6"
          count={ready.length}
          like={like}
          onLike={setLike}
          playlists={playlists}
          onPlaylists={setPlaylists}
          onPickPlaylists={() => setPlPicker(true)}
          tagIds={tagIds}
          onTags={setTagIds}
          keepName={keepName}
          keep={keep}
          onKeep={turnKeep}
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

          {desktop && shown.length > 0 && <TableHead cols={cols} onCols={setCols} />}
          {shown.length === 0 && <div className="mx-4 mt-3 rounded-2xl bg-surface lg:mx-6"><Empty icon="search" title={needle ? 'Ничего не найдено' : 'Под эту метку ничего не подходит'} /></div>}
          {shownGroups.map(({ g, files }) => (
            <section key={g.key} className="mx-4 mt-3 rounded-2xl bg-surface lg:mx-6" aria-label={g.single ? `Сингл «${titleOf(g.files[0])}»` : `Альбом «${albumOf(g).title}»`}>
              <AlbumHead g={g} now={albumOf(g)} confirmed={albumConfirmed(g)} name={g.single ? titleOf(g.files[0]) : albumOf(g).title} versionTrack={g.single && usesCatalog(g.files[0], rowOf(g.files[0])) ? g.files[0].match : null} onChoose={(patch) => choose(g, patch)} shown={files.length} canLink={g.files.some((u) => !!u.match?.ref && !usesCatalog(u, rowOf(u)))} onUnlink={() => linkAlbum(g, false)} onLink={() => linkAlbum(g, true)} />
              {files.map((u, i) => row(u, g, i))}
            </section>
          ))}
        </>
      )}

      {picked.size > 0 && (
        <div className="pointer-events-none fixed bottom-[calc(var(--tabbar-h)+var(--player-h,0px)+12px+env(safe-area-inset-bottom))] left-(--side-w) right-0 z-40 flex justify-center px-3" role="region" aria-label="Выбранные файлы">
          <div className="anim-up pointer-events-auto flex max-w-full items-center gap-1 rounded-2xl border border-line bg-raised py-1.5 pl-4 pr-1.5 shadow-2xl">
            <span className="mr-2 whitespace-nowrap text-sm font-semibold">{picked.size} {plural(picked.size, ['файл', 'файла', 'файлов'])}</span>
            <IconButton icon="folder" size={20} label="В один альбом…" onClick={() => setToAlbum([...picked])} className="!h-10 !w-10 text-muted hover:text-fg" />
            <IconButton icon="note" size={20} label={chosenFiles().some((u) => usesCatalog(u, rowOf(u))) ? 'Оставить как в файле' : 'Взять данные каталога'} onClick={flipCatalog} className="!h-10 !w-10 text-muted hover:text-fg" />
            <IconButton icon="refresh" size={20} label="Сверить с каталогом заново" onClick={() => void rematchPicked()} className="!h-10 !w-10 text-muted hover:text-fg" />
            <IconButton icon="trash" size={20} label="Убрать из списка" onClick={() => void removePicked()} className="!h-10 !w-10 text-muted hover:text-danger" />
            <span className="mx-1 h-6 w-px bg-line" aria-hidden="true" />
            <IconButton icon="x" size={18} label="Снять выделение" onClick={() => setPicked(new Set())} className="!h-10 !w-10 text-muted hover:text-fg" />
          </div>
        </div>
      )}
      {editing !== null && uploads.some((u) => u.id === editing) && (
        <EditNames u={uploads.find((u) => u.id === editing)!} r={rowOf(uploads.find((u) => u.id === editing)!)} onChange={(patch) => setRow(editing, patch)} onClose={() => setEditing(null)} />
      )}
      {toAlbum && (
        <AlbumPick
          count={toAlbum.length}
          albums={[...all.groups.values()].filter((g) => !g.single).map((g) => ({ key: g.key, title: albumOf(g).title, artist: albumOf(g).artist, files: g.files.length }))}
          onClose={() => setToAlbum(null)}
          onPick={(into) => gather(toAlbum, into)}
        />
      )}
      {plPicker && (
        <PlaylistsPick
          title={`${tracksWord(ready.length)} — в плейлисты`}
          picked={playlists}
          liked={like}
          onClose={() => setPlPicker(false)}
          onDone={(list, liked) => {
            setPlaylists(list);
            setLike(liked);
            setPlPicker(false);
          }}
        />
      )}
      {finding && (
        <FindRecord
          u={finding}
          onClose={() => setFinding(null)}
          onPick={(ref) => {
            const u = finding;
            setFinding(null);
            void rematch(u, ref);
          }}
        />
      )}
    </div>
  );
}
