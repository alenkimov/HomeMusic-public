import { VirtualRows } from '../components/VirtualRows';
import { groupDownloads, isProblem, tabOf, type DownloadTab as Tab } from '../lib/downloadRows';
import { titleWithVersion } from '../lib/versionLabels';
import { TrackTitle } from '../components/TrackTitle';
import { TrackCell } from '../components/Track';
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { api } from '../api/client';
import type { DownloadGroupOut, DownloadItemOut } from '../api/types';
import { Icon, type IconName } from '../components/Icon';
import { ServiceBadge, ServiceIcon, ServiceText } from '../components/ServiceBadge';
import { ListBar } from '../components/ListBar';
import { useSearchField } from '../components/ListSearch';
import { Button, Checkbox, Cover, Empty, ErrorState, IconButton, ProgressBar, SkeletonRows, StatusChip, UnderlineTabs, buttonClass, cx } from '../components/ui';
import { useWideTable } from '../lib/desktop';
import { SOURCES } from './Import';
import { useHubConnected, useHubEvent } from '../lib/events';
import { DOWNLOAD_ACTIVE, fmtWhen, plural, warningText } from '../lib/format';
import { useInterval } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, navigate, useRoute } from '../lib/router';
import { attempt, confirmDialog, toast } from '../lib/ui';

const TAB_STATUS: Record<Tab, string> = { now: DOWNLOAD_ACTIVE.join(','), review: 'failed,needs_review', done: 'done,cancelled' };
const TABS: Tab[] = ['now', 'review', 'done'];
const GROUP_PAGE = 5; // a group opens with so many of its downloads; «Показать ещё» brings more
const MORE_PAGE = 50;
const downloadsWord = (n: number) => `${n} ${plural(n, ['загрузку', 'загрузки', 'загрузок'])}`;
const tracksWord = (n: number) => `${n.toLocaleString('ru')} ${plural(n, ['трек', 'трека', 'треков'])}`;

/** What went wrong, in a line that says what to do; the source's own words are a click away (`item.error`). */
function reason(item: DownloadItemOut): string {
  const e = item.error ?? '';
  if (!e) return item.status === 'needs_review' ? 'Хаб не уверен в найденном — выберите файл' : 'Не удалось скачать';
  if (/HTTP Error 403/i.test(e)) return 'Источник не отдал файл — обычно проходит при повторе';
  if (/не совпадает с ожидаемой/i.test(e)) return 'Длительность найденного файла не совпала — выберите файл';
  if (e.toLowerCase().startsWith('не найдено ни в одном источнике')) return 'Не нашлось ни в одном источнике — нужна своя ссылка';
  if (/^(Ни один кандидат не подошёл|Файл не подошёл)/i.test(e)) return 'Найденные файлы не подошли — выберите файл или вставьте ссылку';
  if (/все источники недоступны/i.test(e)) return 'Источники не отвечали — повторите позже';
  return e.length > 90 ? `${e.slice(0, 90)}…` : e;
}

/** «Загрузки»: one place for everything the Hub downloads. Three sections — under way, waiting for the user, done.
 * A transfer, a mix, the wave and the better files are a group each (a transfer alone has thousands of downloads:
 * the group shows its counts and opens on a few, by pages); the user's own downloads are a list under them, a table
 * on a computer and compact rows on a phone, with ticks for several at once. `?import=<id>` shows one transfer's group
 * alone (its page links here), `?tab=` opens a section. */
export function DownloadsPage() {
  const desktop = useWideTable();
  const route = useRoute();
  const onlyImport = Number(route.query.get('import')) || null;
  const asked = route.query.get('tab');
  const res = useHubQuery({
    queryKey: qk.downloads.list(),
    queryFn: (s) => api.downloads(undefined, 5000, s, true),
    enabled: !onlyImport,
  });
  const overview = useHubQuery({
    queryKey: qk.downloads.overview(),
    queryFn: (s) => api.downloadsOverview(s),
  });
  const connected = useHubConnected();
  const [initial, setInitial] = useState<Tab | null>(null);
  const tab = TABS.includes(asked as Tab) ? asked as Tab : initial;
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState<string | null>(null);
  const [open, setOpen] = useState<Set<number>>(new Set()); // rows whose full error is shown

  // Live updates: upsert the item; unknown items (new batches) are prepended; one taken off the list is dropped.
  // The groups' counts follow by a fresh overview, at most once a second and a half.
  const dirty = useRef(false);
  // During imports group the SSE burst into one list update per frame.
  const changes = useRef(new Map<number, DownloadItemOut>());
  const frame = useRef<number | null>(null);
  useEffect(() => () => {
    if (frame.current != null) cancelAnimationFrame(frame.current);
    frame.current = null;
    changes.current.clear();
  }, []);
  useHubEvent('download', (d) => {
    dirty.current = true;
    if (d.quiet || onlyImport) return;
    changes.current.set(d.id, d);
    if (frame.current != null) return;
    frame.current = requestAnimationFrame(() => {
      frame.current = null;
      const batch = changes.current;
      changes.current = new Map();
      res.setData((prev) => {
        if (!prev) return prev;
        const rows: DownloadItemOut[] = [];
        for (const item of prev) {
          const update = batch.get(item.id);
          if (!update) rows.push(item);
          else {
            batch.delete(item.id);
            if (!update.hidden) rows.push({ ...item, ...update, candidates: item.candidates });
          }
        }
        return [...Array.from(batch.values()).reverse().filter((item) => !item.hidden), ...rows];
      });
    });
  });
  useHubEvent('import', () => (dirty.current = true));
  useHubEvent('reconnect', () => {
    if (!onlyImport) res.reload(true);
    dirty.current = true;
  });
  useInterval(() => {
    if (!dirty.current || overview.loading || document.visibilityState === 'hidden') return;
    dirty.current = false;
    overview.reload(true);
  }, 1500);

  // the bar's search: by the track's name, its artist and its album — the user's own downloads
  const sf = useSearchField('Название, исполнитель или альбом');
  const needle = onlyImport ? '' : sf.q.trim();
  const { byTab, total } = useMemo(() => groupDownloads(onlyImport ? [] : res.data ?? [], needle), [res.data, needle, onlyImport]);
  const groups = useMemo(
    () => (overview.data?.groups ?? []).filter((g) => g.key !== 'own' && (!onlyImport || g.import_id === onlyImport)),
    [overview.data, onlyImport],
  );
  const count = (t: Tab) => byTab[t].length + (needle ? 0 : groups.reduce((n, g) => n + g[t], 0));
  // the first look: what needs the user, else what is going on now, else the finished ones
  const loaded = (!res.loading || !!onlyImport) && !overview.loading;
  const first: Tab = count('review') ? 'review' : count('now') ? 'now' : 'done';
  if (tab === null && loaded) setInitial(first); // kept from then on: the page does not jump as downloads finish
  const at: Tab = tab ?? first;
  const shown = byTab[at];
  const shownGroups = needle ? [] : groups.filter((g) => g[at] > 0);
  const chosen = picked.size ? shown.filter((x) => picked.has(x.id)) : [];

  const choose = (next: Tab) => {
    const query = new URLSearchParams(route.query);
    query.set('tab', next);
    navigate('/downloads?' + query, { replace: true });
    setPicked(new Set());
  };
  const merge = (r: DownloadItemOut) => res.setData((prev) => prev?.map((x) => (x.id === r.id ? { ...x, ...r, candidates: x.candidates } : x)));
  const one = async (item: DownloadItemOut, kind: 'retry' | 'cancel', done: (r: DownloadItemOut) => void) => {
    setBusy(`${kind}:${item.id}`);
    const r = await attempt(() => (kind === 'retry' ? api.retry(item.id) : api.cancel(item.id)));
    setBusy(null);
    if (r) done(r);
  };
  const retry = async (list: DownloadItemOut[], key: string) => {
    if (!list.length) return;
    setBusy(key);
    const r = await attempt(() => api.retryDownloads(list.map((x) => x.id)));
    setBusy(null);
    if (!r) return;
    toast(`Ищу заново: ${downloadsWord(r.queued)}`, 'success');
    setPicked(new Set());
    res.reload(true);
  };
  const retryGroup = async (key: string) => {
    setBusy(`group:${key}`);
    const r = await attempt(() => api.retryDownloadGroup(key));
    setBusy(null);
    if (!r) return;
    toast(`Ищу заново: ${downloadsWord(r.queued)}`, 'success');
    overview.reload(true);
  };
  const remove = async (list: DownloadItemOut[], key: string) => {
    if (!list.length) return;
    const unfinished = list.filter((x) => x.status !== 'done' && x.status !== 'cancelled').length;
    if (list.length > 1 || unfinished) {
      const ok = await confirmDialog({
        title: list.length > 1 ? `Убрать ${downloadsWord(list.length)}?` : `Убрать «${titleWithVersion(list[0].title, list[0])}»?`,
        body: unfinished
          ? `${unfinished === list.length ? 'Эти треки' : `${unfinished} из них`} скачаны не будут. Если они ждали места в плейлисте — плейлист соберётся без них.`
          : 'Они исчезнут только из этого списка. Треки останутся в библиотеке.',
        okLabel: 'Убрать',
        danger: unfinished > 0,
      });
      if (!ok) return;
    }
    setBusy(key);
    const ids = new Set(list.map((x) => x.id));
    const r = await attempt(() => api.removeDownloads([...ids]));
    setBusy(null);
    if (!r) return;
    res.setData((prev) => prev?.filter((x) => !ids.has(x.id)));
    setPicked(new Set());
  };

  const pick = (id: number, on: boolean) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  const toggleOpen = (id: number) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  /** A row's props; `update`: where the answer of its action goes. */
  const rowFor = (item: DownloadItemOut, update: (r: DownloadItemOut) => void, pickable: boolean): RowProps => ({
    item,
    picked: pickable ? picked.has(item.id) : undefined,
    onPick: pickable ? (v) => pick(item.id, v) : undefined,
    busy: busy?.endsWith(`:${item.id}`) ? busy.split(':')[0] : null,
    open: open.has(item.id),
    onOpen: () => toggleOpen(item.id),
    onRetry: () => void one(item, 'retry', update),
    onCancel: () => void one(item, 'cancel', update),
    onRemove: () => void remove([item], `remove:${item.id}`),
  });

  const tabs: Array<{ value: Tab; label: string; count: number | null }> = TABS.map((t) => {
    const n = count(t);
    const label = { now: 'Сейчас', review: 'Разобрать', done: 'История' }[t];
    return { value: t, label, count: n || null };
  });
  const empty: Record<Tab, [string, string]> = {
    now: ['Сейчас ничего не качается', 'Найдите трек или альбом в поиске и нажмите «Скачать».'],
    review: ['Ничего не ждёт вашего выбора', 'Здесь появляются загрузки, которым нужен ваш выбор: файл или ссылка.'],
    done: ['Готовых загрузок нет', 'Скачанные треки остаются здесь, пока вы их не уберёте из списка.'],
  };
  const filteredGroup = onlyImport ? (overview.data?.groups ?? []).find((g) => g.import_id === onlyImport) : null;

  return (
    <div className="pb-6">
      <ListBar plain title="Загрузки" back="/settings" search={onlyImport ? undefined : { found: null, open: sf.open, alone: sf.alone, show: sf.show, close: sf.close, field: sf.field(needle ? total : null) }} />
      {/* the list keeps itself up to date over a live line; said only when the line is down */}
      {!connected && !res.error && !res.loading && <p className="px-4 pb-2 text-xs text-muted lg:px-6">Нет связи с сервером — переподключаюсь, список может отставать.</p>}
      <div className="mb-4 px-4 lg:px-6">
        <UnderlineTabs<Tab>
          label="Раздел"
          value={at}
          onChange={choose}
          options={tabs.map((t) => ({ ...t, urgent: t.value === 'review' }))}
          right={onlyImport ? (
            <Button
              small
              variant="secondary"
              onClick={() => navigate(`/downloads?tab=${at}`, { replace: true })}
              title="Показать все загрузки"
              className="max-w-52"
            >
              <span className="truncate">Только {groupTitle(filteredGroup ?? null).toLocaleLowerCase('ru')}</span>
              <Icon name="x" size={14} className="shrink-0" />
            </Button>
          ) : undefined}
        />
      </div>


      {(res.error || overview.error) && <ErrorState text={res.error ?? overview.error ?? ''} onRetry={() => { res.reload(); overview.reload(); }} />}
      {!shown.length && !shownGroups.length && !loaded ? (
        <SkeletonRows />
      ) : !shown.length && !shownGroups.length && (res.error || overview.error) ? null : shown.length === 0 && !shownGroups.length && needle ? (
        <Empty icon="search" title="Ничего не найдено" text="В этом разделе таких загрузок нет — посмотрите в соседних." />
      ) : shown.length === 0 && !shownGroups.length ? (
        <Empty icon="download" title={empty[at][0]} text={empty[at][1]}>
          {at === 'now' && !total && !onlyImport && (
            <Link to="/search" className={buttonClass('primary', false, 'mt-2')}>
              Перейти к поиску
            </Link>
          )}
        </Empty>
      ) : (
        <div className="space-y-4">
          {shownGroups.map((g) => (
            <Group
              key={`${at}:${g.key}`}
              group={g}
              tab={at}
              desktop={desktop}
              rowFor={rowFor}
              retrying={busy === `group:${g.key}`}
              onRetryAll={() => void retryGroup(g.key)}
            />
          ))}
          {shown.length > 0 && (
            <section aria-label="Мои загрузки" className="mx-4 lg:mx-6">
              <div className="mb-2 flex flex-wrap items-center justify-end gap-2 px-1">
                {shownGroups.length > 0 && <h2 className="mr-auto text-[13px] font-semibold tracking-tight text-muted max-sm:w-full">Мои загрузки</h2>}
                {at === 'review' && (
                  <Button small variant="ghost" icon="refresh" busy={busy === 'retry:all'} onClick={() => void retry(shown, 'retry:all')}>
                    Повторить все
                  </Button>
                )}
                {at !== 'now' && (
                  <Button small variant="ghost" icon="trash" busy={busy === 'remove:all'} onClick={() => void remove(shown, 'remove:all')}>
                    Убрать все
                  </Button>
                )}
              </div>
              <div className="overflow-hidden rounded-2xl border border-line/70 bg-surface">
                <DownloadRows
                  items={shown}
                  desktop={desktop}
                  contained
                  label="Мои загрузки"
                  row={(item) => rowFor(item, merge, true)}
                  header={<div className={cx(GRID, 'border-b border-line/50 bg-fg/[0.02] py-1.5 text-xs text-muted')}>
                    <Checkbox checked={chosen.length === shown.length} onChange={(v) => setPicked(v ? new Set(shown.map((x) => x.id)) : new Set())} label="Выбрать все" />
                    <span>Трек</span>
                    <span className="hidden @[64rem]:block">Альбом</span>
                    <span className="hidden @[54rem]:block">Источник</span>
                    <span>{at === 'now' ? 'Состояние' : 'Когда'}</span>
                    <span />
                  </div>}
                />
              </div>
            </section>
          )}
        </div>
      )}

      {chosen.length > 0 && (
        <div className="sticky bottom-[calc(var(--tabbar-h)+var(--player-h,0px)+env(safe-area-inset-bottom))] z-10 mt-3 flex flex-wrap items-center gap-1 bg-raised px-3 py-2">
          <span className="text-sm"><span className="max-sm:sr-only">Выбрано </span>{chosen.length}</span>
          <span className="flex-1" />
          {chosen.some((x) => isProblem(x) || x.status === 'cancelled') && (
            <Button small className="min-h-11 max-sm:px-2!" icon="refresh" busy={busy === 'retry:picked'} onClick={() => void retry(chosen.filter((x) => isProblem(x) || x.status === 'cancelled'), 'retry:picked')}>
              Повторить
            </Button>
          )}
          <Button small className="min-h-11 max-sm:px-2!" icon="trash" busy={busy === 'remove:picked'} onClick={() => void remove(chosen, 'remove:picked')}>
            Убрать
          </Button>
          <IconButton icon="x" size={18} label="Снять выделение" onClick={() => setPicked(new Set())} />
        </div>
      )}
    </div>
  );
}

function groupTitle(g: DownloadGroupOut | null): string {
  if (!g || g.origin === 'import') {
    const page = g?.source ? SOURCES[g.source]?.page : null;
    return page ? `${page}${g?.title ? ` · ${g.title}` : ''}` : 'Перенос музыки';
  }
  return { mix: 'Микс дня', wave: 'Моя волна', upgrade: 'Замена файлов на лучшие' }[g.origin ?? 'mix'] ?? 'Загрузки хаба';
}

const GROUP_ICON: Record<string, IconName> = { import: 'transfer', mix: 'sparkle', wave: 'wave', upgrade: 'refresh' };

/** A group of «Загрузки» in one section: its counts in the head, its downloads under it by pages. Kept up to date
 * by the live line: a row changes in place and leaves when it leaves the section; a new count brings the first page
 * again (as many as are open). */
function Group({ group, tab, desktop, rowFor, retrying, onRetryAll }: {
  group: DownloadGroupOut;
  tab: Tab;
  desktop: boolean;
  rowFor: (item: DownloadItemOut, update: (r: DownloadItemOut) => void, pickable: boolean) => RowProps;
  retrying: boolean;
  onRetryAll: () => void;
}) {
  const [open, setOpen] = useState(tab !== 'done');
  const [failed, setFailed] = useState(false);
  const [attemptNo, setAttemptNo] = useState(0);
  const [rows, setRows] = useState<DownloadItemOut[] | null>(null);
  const [loading, setLoading] = useState(false);
  const total = group[tab];
  const want = useRef(GROUP_PAGE);

  const groupReqKey = `${open ? '1' : '0'}|${group.key}|${tab}|${total}`;
  const [prevGroupReqKey, setPrevGroupReqKey] = useState(groupReqKey);
  if (prevGroupReqKey !== groupReqKey) {
    setPrevGroupReqKey(groupReqKey);
    if (open) setLoading(true);
  }

  useEffect(() => {
    if (!open) return;
    const ctl = new AbortController();
    api.downloadGroup(group.key, TAB_STATUS[tab], want.current, undefined, ctl.signal)
      .then((list) => { if (!ctl.signal.aborted) { setFailed(false); setRows(list); } })
      .catch(() => {
        if (!ctl.signal.aborted) setFailed(true);
      })
      .finally(() => !ctl.signal.aborted && setLoading(false));
    return () => ctl.abort();
  }, [open, group.key, tab, total, attemptNo]);

  useHubEvent('download', (d) => {
    setRows((prev) => {
      if (!prev) return prev;
      const i = prev.findIndex((x) => x.id === d.id);
      if (i < 0) return prev;
      if (d.hidden || tabOf(d) !== tab) return prev.filter((x) => x.id !== d.id);
      const next = prev.slice();
      next[i] = { ...prev[i], ...d };
      return next;
    });
  });

  const more = async () => {
    if (!rows?.length) return;
    setLoading(true);
    const next = await attempt(() => api.downloadGroup(group.key, TAB_STATUS[tab], MORE_PAGE, rows[rows.length - 1].id));
    setLoading(false);
    if (!next) return;
    setRows((prev) => {
      const known = new Set(prev?.map((row) => row.id));
      return [...(prev ?? []), ...next.filter((row) => !known.has(row.id))];
    });
    want.current += next.length;
  };
  const update = (r: DownloadItemOut) => {
    setRows((prev) => {
      if (!prev) return prev;
      if (r.hidden || tabOf(r) !== tab) return prev.filter((x) => x.id !== r.id);
      return prev.map((x) => x.id === r.id ? { ...x, ...r } : x);
    });
  };

  const all = group.now + group.review + group.done;
  const sub = group.origin === 'import'
    ? tab === 'now'
      ? `скачано ${group.done.toLocaleString('ru')} из ${all.toLocaleString('ru')} · качается и ждёт очереди ${group.now.toLocaleString('ru')}`
      : tab === 'review'
        ? `скачано ${group.done.toLocaleString('ru')} из ${all.toLocaleString('ru')}`
        : tracksWord(group.done)
    : `${tracksWord(total)}${tab === 'now' ? ' в работе' : ''}`;
  const left = total - (rows?.length ?? 0);

  return (
    <section aria-label={groupTitle(group)} className="mx-4 overflow-hidden rounded-2xl border border-line/70 bg-surface lg:mx-6">
      <div className="flex flex-wrap items-center gap-3 border-b border-line/50 bg-fg/[0.02] px-4 py-3">
        <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} className="flex min-w-0 flex-1 basis-60 items-center gap-3 text-left">
          <span className={cx('flex h-11 w-11 shrink-0 items-center justify-center rounded-xl', group.origin === 'import' ? 'bg-accent/15 text-accent' : 'bg-fg/10 text-muted')}>
            {group.origin === 'import' && group.source ? <ServiceIcon service={group.source} size={22} /> : <Icon name={GROUP_ICON[group.origin ?? 'mix'] ?? 'download'} size={22} />}
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate font-semibold">{groupTitle(group)}</span>
            <span className="block text-sm text-muted">
              {sub}
              {tab === 'review' && <span className="text-warn"> · не скачалось {group.review.toLocaleString('ru')}</span>}
            </span>
            {group.origin === 'import' && tab === 'now' && all > 0 && <ProgressBar label={`Перенос: скачано ${group.done} из ${all}`} value={group.done / all} className="mt-2 max-w-md" />}
          </span>
          <Icon name="down" size={18} className={cx('shrink-0 text-dim transition-transform', open && 'rotate-180')} />
        </button>
        {(tab === 'review' || group.import_id) && (
          <span className="flex items-center gap-2 max-sm:w-full">
            {tab === 'review' && (
              <Button small icon="refresh" busy={retrying} onClick={onRetryAll} className="max-sm:flex-1">
                Повторить все
              </Button>
            )}
            {group.import_id && (
              <Link to={`/import/${group.import_id}`} className="flex min-h-9 items-center rounded-full px-3 text-sm text-muted hover:bg-hover hover:text-fg">
                К переносу
              </Link>
            )}
          </span>
        )}
      </div>
      {open && (
        <div>
          {failed && <ErrorState text="Не удалось обновить группу" onRetry={() => { setLoading(true); setAttemptNo((n) => n + 1); }} />}
          {rows === null ? (!failed && <SkeletonRows n={3} />) : (
            <DownloadRows desktop={desktop} contained label={groupTitle(group)} items={rows} row={(item) => rowFor(item, update, false)} />
          )}
          {rows !== null && left > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line/50 bg-fg/[0.02] px-4 py-2.5 text-sm text-muted">
              <span>Ещё {left.toLocaleString('ru')}{tab === 'now' && group.origin === 'import' ? ' — пойдут по порядку' : ''}</span>
              <Button small busy={loading} onClick={() => void more()}>
                Показать ещё
              </Button>
            </div>
          )}
        </div>
      )}
    </section>
  );
}

// The sidebar takes space even on a wide monitor. Size columns against the list itself.
const GRID = 'grid grid-cols-[2.75rem_minmax(0,1fr)_7.5rem_12.5rem] @[54rem]:grid-cols-[2.75rem_minmax(0,1fr)_6.5rem_7.5rem_12.5rem] @[64rem]:grid-cols-[2.75rem_minmax(0,2fr)_minmax(0,1fr)_6.5rem_7.5rem_12.5rem] items-center gap-2 pr-3';

function DownloadRows({ items, row, desktop, label, header, contained }: {
  items: DownloadItemOut[]; row: (item: DownloadItemOut) => RowProps; desktop: boolean; label: string; header?: ReactNode; contained?: boolean;
}) {
  const container = useRef<HTMLDivElement>(null);
  const [wide, setWide] = useState(false);
  useLayoutEffect(() => {
    const el = container.current;
    if (!desktop || !el) return;
    const measure = () => setWide(el.clientWidth >= 40 * parseFloat(getComputedStyle(document.documentElement).fontSize));
    const observer = new ResizeObserver(measure);
    measure();
    observer.observe(el);
    return () => observer.disconnect();
  }, [desktop]);
  const table = desktop && wide;
  return (
    <div ref={container} className={cx('@container', !contained && 'lg:mx-3')} role="group" aria-label={label}>
      {table && header}
      <VirtualRows items={items} estimate={table ? 64 : 84} rowKey={(item) => String(item.id)}
        render={(item) => table ? <TableRow {...row(item)} /> : <CompactRow {...row(item)} />} />
    </div>
  );
}

interface RowProps {
  item: DownloadItemOut;
  /** a row of the user's own list can be ticked; a group's cannot */
  picked?: boolean;
  onPick?: (v: boolean) => void;
  /** which of its actions is under way: retry / cancel / remove */
  busy: string | null;
  open: boolean;
  onOpen: () => void;
  onRetry: () => void;
  onCancel: () => void;
  onRemove: () => void;
}

/** The reason of a problem: a line that says what to do; a click shows the source's own words under it. */
function Why({ item, open, onOpen }: { item: DownloadItemOut; open: boolean; onOpen: () => void }) {
  const short = reason(item);
  const full = item.error && item.error !== short ? item.error : null;
  return (
    <div className="min-w-0 text-xs">
      {full ? (
        <button type="button" onClick={onOpen} aria-expanded={open} title={open ? 'Скрыть подробности' : 'Показать подробности'} className="inline-flex max-w-full items-center gap-1 py-0.5 text-left text-warn hover:underline pointer-coarse:min-h-11">
          <span className="truncate"><ServiceText text={short} /></span>
          <Icon name={open ? 'down' : 'chevron'} size={12} className="shrink-0" />
        </button>
      ) : (
        <span className="block wrap-anywhere text-warn"><ServiceText text={short} /></span>
      )}
      {open && full && <div className="mt-1 select-text whitespace-pre-wrap break-words rounded-md bg-fg/5 px-2 py-1.5 font-mono text-[11px] text-muted"><ServiceText text={full} /></div>}
    </div>
  );
}

function Actions({ item, busy, onRetry, onCancel, onRemove }: RowProps) {
  const cls = 'text-muted hover:text-fg';
  if (DOWNLOAD_ACTIVE.includes(item.status)) return <IconButton icon="x" size={18} label="Отменить" busy={busy === 'cancel'} onClick={onCancel} className={cls} />;
  return (
    <>
      {isProblem(item) && (
        <Button small variant="secondary" onClick={() => navigate(`/downloads/${item.id}`)} className="mr-1 whitespace-nowrap">
          Выбрать файл…
        </Button>
      )}
      {item.status !== 'done' && <IconButton icon="refresh" size={18} label="Повторить поиск" busy={busy === 'retry'} onClick={onRetry} className={cls} />}
      <IconButton icon="trash" size={18} label={item.status === 'done' ? 'Убрать из списка' : 'Убрать: не скачивать'} busy={busy === 'remove'} onClick={onRemove} className={cls} />
    </>
  );
}

function Notes({ item }: { item: DownloadItemOut }) {
  const warnings = (item.warnings ?? []).map(warningText);
  if (!warnings.length) return null;
  return (
    <>
      {warnings.map((w, i) => (
        <div key={i} className="flex items-center gap-1 text-xs text-warn">
          <Icon name="alert" size={13} className="shrink-0" />
          <span className="truncate"><ServiceText text={w} /></span>
        </div>
      ))}
    </>
  );
}

const name = (item: DownloadItemOut): ReactNode => (
  <>
    <span className="block truncate text-sm text-fg"><TrackTitle title={item.title} track={{ ...item, page_url: item.chosen?.page_url }} /></span>
    <span className="block truncate text-xs text-muted">{item.artist}</span>
  </>
);

function TableRow(p: RowProps) {
  const { item } = p;
  const active = DOWNLOAD_ACTIVE.includes(item.status);
  const hasNotes = isProblem(item) || item.status === 'downloading' || (item.warnings ?? []).length > 0;
  return (
    <div className={cx('border-b border-line/40 py-2 last:border-0 hover:bg-hover/60', p.picked && 'bg-accent/10')}>
      <div className={GRID}>
        {p.onPick ? <Checkbox checked={!!p.picked} onChange={p.onPick} label={`Выбрать «${item.title}»`} /> : <span />}
        <div className="min-w-0">
          <Link to={`/downloads/${item.id}`} className="flex min-w-0 items-center gap-3" aria-label={`Подробности: ${item.artist} — ${item.title}`}>
            <TrackCell track={{ title: item.title, artist: item.artist, cover: item.chosen?.cover_url, identity: { ...item, page_url: item.chosen?.page_url } }} size={40} />
          </Link>
          {hasNotes && (
            <div className="mt-1 space-y-1 pl-[3.25rem]">
              {item.status === 'downloading' && <ProgressBar value={item.progress} className="max-w-md" />}
              <Notes item={item} />
              {isProblem(item) && <Why item={item} open={p.open} onOpen={p.onOpen} />}
            </div>
          )}
        </div>
        <span className="hidden truncate text-sm text-muted @[64rem]:block">{item.album || null}</span>
        <span className="hidden truncate text-xs text-muted @[54rem]:block">{item.provider ? <ServiceBadge service={item.provider} /> : null}</span>
        <span className="min-w-0 text-xs text-dim">
          {active || item.status === 'cancelled' ? <StatusChip status={item.status} progress={item.progress} /> : fmtWhen(item.updated_at)}
        </span>
        <span className="flex items-center justify-end gap-0.5">
          <Actions {...p} />
        </span>
      </div>
    </div>
  );
}

function CompactRow(p: RowProps) {
  const { item } = p;
  const active = DOWNLOAD_ACTIVE.includes(item.status);
  const problem = isProblem(item);
  return (
    <div className={cx('border-b border-line/40 py-2.5 pl-4 pr-2 last:border-0 hover:bg-hover/60', p.picked && 'bg-accent/10')}>
      <div className="flex items-center">
        <Link to={`/downloads/${item.id}`} className="flex min-w-0 flex-1 items-center gap-3" aria-label={`Подробности: ${item.artist} — ${item.title}`}>
          <Cover src={item.chosen?.cover_url} size={44} alt="" />
          <span className="min-w-0">
            {name(item)}
            <span className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-xs text-muted">
              {(active || item.status === 'cancelled') && <StatusChip status={item.status} progress={item.progress} />}
              {item.provider && <ServiceBadge service={item.provider} />}
              <span>{fmtWhen(item.updated_at)}</span>
            </span>
          </span>
        </Link>
        {p.onPick && <Checkbox checked={!!p.picked} onChange={p.onPick} label={`Выбрать «${item.title}»`} />}
        {!problem && <Actions {...p} />}
      </div>
      {item.status === 'downloading' && <ProgressBar value={item.progress} className="mt-2 mr-3" />}
      <div className="mr-3 mt-1 space-y-1 pl-[3.5rem] empty:hidden">
        <Notes item={item} />
        {problem && <Why item={item} open={p.open} onOpen={p.onOpen} />}
      </div>
      {problem && (
        <div className="mt-1.5 flex items-center gap-1 pl-[3.5rem]">
          <Button small variant="secondary" onClick={() => navigate(`/downloads/${item.id}`)} className="mr-auto">
            Выбрать файл…
          </Button>
          <IconButton icon="refresh" size={18} label="Повторить поиск" busy={p.busy === 'retry'} onClick={p.onRetry} className="text-muted" />
          <IconButton icon="trash" size={18} label="Убрать из списка" busy={p.busy === 'remove'} onClick={p.onRemove} className="text-muted" />
        </div>
      )}
    </div>
  );
}
