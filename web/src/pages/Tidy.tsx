import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api, type TidyDecision } from '../api/client';
import type { ImportSource, TidyOverviewOut, TidyProgressOut, TidyProposalOut, TidyTab, TrackOut } from '../api/types';
import { TrackRow } from '../components/catalog';
import { LyricsExcerpt } from '../components/LyricsExcerpt';
import { ArtistAnswers } from '../components/ArtistNames';
import { EditionDetails, EditionPreview, EditionSources } from '../components/AlbumEditions';
import { catalogService } from '../components/CatalogSourceMarks';
import { Icon } from '../components/Icon';
import { ByMark, KIND_TITLE } from '../components/TidyMark';
import { ServiceBadge, serviceName } from '../components/ServiceBadge';
import { Button, Cover, Empty, ErrorState, IconButton, PageHeader, ProgressBar, SkeletonRows, Segmented, Spinner, cx } from '../components/ui';
import { useHubEvent } from '../lib/events';
import { fmtDuration, fmtWhen, parseTime, plural, tracksWord } from '../lib/format';
import { filePickerTarget, openFindFile } from '../lib/findFile';
import { useAsync, useInterval, useWindowEvent } from '../lib/hooks';
import { Link, albumPath, artistPath, goBack, navigate, useRoute } from '../lib/router';
import { dropMark } from '../lib/tidyMarks';
import { EDITED_EVENT } from '../lib/trackEdit';
import { attempt, toast } from '../lib/ui';
import { AlbumMergeSection } from './AlbumMerge';
import { ListenCard, ReplaceComparedFile } from './ListenCase';
import { AlbumEvidencePanel, WaitingForEvidence } from './TidyEvidence';
import { TwinCard } from './TwinCase';

const TABS: TidyTab[] = ['artists', 'albums', 'tracks', 'lyrics'];
/** the tabs of before, in links kept somewhere: what each is about now */
const WAS: Record<string, TidyTab> = { names: 'tracks', twins: 'artists', versions: 'tracks', imports: 'tracks' };
const tabOf = (x: string | null): TidyTab | null =>
  x && (TABS as string[]).includes(x) ? x as TidyTab : x && WAS[x] ? WAS[x] : null;
/** a tab of the page: what the questions are about, or every question at once */
type Tab = TidyTab | 'all';
type View = 'decide' | 'waiting' | 'fixed';

/** What a tab's questions are, in a line under its chips; what a chip's are, when one is picked. */
const ABOUT: Record<TidyTab, string> = {
  artists: 'Один исполнитель под разными написаниями или под двумя именами — с его альбомами и треками; русское имя, записанное латиницей; пустые страницы каталогов.',
  albums: 'Издания одного альбома, его синглы и релизы с ремиксами; альбом, разбитый на части; название альбома.',
  tracks: 'Лишнее в названиях и русские названия латиницей; другие записи той же песни (Sped Up, Live, Remix…); одна запись дважды; песни ваших импортов, для которых нашёлся похожий трек.',
  lyrics: 'Строки текста, которые не поются (ссылки, призывы подписаться, реклама), и слова, скрытые цензурой: «б***ь», «[цензура]».',
};
const FIX_ABOUT: Record<string, string> = {
  twins: 'Один человек под двумя именами — с его альбомами и треками. Объединяется всё сразу, по порядку: исполнитель, альбомы, треки. Что не нужно — снимите галочку.',
  merge: 'Один исполнитель под разными написаниями — объединить. Прежние написания останутся: по ним тоже найдётся.',
  names: 'Лишнее в названиях — «(Official Video)», «[Lyrics]», имя исполнителя — и русские названия, записанные латиницей.',
  versions: 'Другие записи той же песни (Sped Up, Live, Remix…) — связать с оригиналом как версии.',
  doubles: 'Одна запись дважды — объединить в один трек с лучшим файлом. Звучат похоже, но не наверняка — послушайте.',
  imports: 'Песни ваших импортов, для которых нашёлся похожий трек, но не наверняка: та ли это песня — «Совпадает», если нет — найти другой файл.',
  editions: 'Издания одного альбома, его синглы и релизы с ремиксами.',
  lines: 'Строки текста, которые не поются: ссылки, призывы подписаться, реклама, титры.',
  censored: 'Слова, скрытые цензурой: «б***ь», «[цензура]».',
};

/** The AI's month and the last look-through, in a line. */
function statusLine(o: TidyOverviewOut): string {
  const checked = o.running ? 'Проверяю…' : o.checked_at ? `Проверено ${fmtWhen(o.checked_at)}` : 'Ещё не проверялось';
  const money = (x: number) => `$${x.toFixed(x < 10 ? 2 : 0)}`;
  const ai = o.ai.state === 'off'
    ? 'ИИ не подключён — работают только правила'
    : o.ai.state === 'limit'
      ? `ИИ: лимит месяца исчерпан (${money(o.ai.spent_usd)} из ${money(o.ai.limit_usd)})`
      : `ИИ за месяц: ${money(o.ai.spent_usd)} из ${money(o.ai.limit_usd)}`;
  return `${checked} · ${ai}`;
}

/** A stretch of time in a few words: «меньше минуты», «12 мин», «1 ч 5 мин». */
function span(ms: number): string {
  const minutes = Math.round(ms / 60_000);
  if (minutes < 1) return 'меньше минуты';
  return minutes < 60 ? `${minutes} мин` : `${Math.floor(minutes / 60)} ч${minutes % 60 ? ` ${minutes % 60} мин` : ''}`;
}

const count = (n: number) => n.toLocaleString('ru-RU');

/** The look-through going on, as it goes: its step, how much of the step is done (where that is known) and how long
 * the rest will take, what it did by itself so far — sent by the worker as it changes (`tidy_progress`). */
function TidyProgress({ o, onOver }: { o: TidyOverviewOut; onOver: () => void }) {
  const [live, setLive] = useState<TidyProgressOut | null>(o.progress);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => setLive(o.progress), [o.progress]);
  useInterval(() => setNow(Date.now()), 5_000);
  useHubEvent('tidy_progress', (d) => {
    if ('step' in d && d.step) setLive(d as TidyProgressOut);
    else onOver();
  });
  if (!live) {
    return <p className="flex items-center gap-2 pt-2 text-xs text-muted"><Spinner size={12} />Проверяю…</p>;
  }
  const total = live.total ?? 0;
  const stepFor = live.step_started_at ? now - parseTime(live.step_started_at).getTime() : 0;
  // the rest of the step at the pace it went so far: said once there is pace enough to tell
  const left = total > live.done && live.done > 0 && stepFor > 20_000 ? (total - live.done) * (stepFor / live.done) : null;
  return (
    <section aria-label="Ход проверки" className="mt-2 max-w-xl rounded-2xl bg-surface px-4 py-3">
      <p className="flex min-w-0 items-center gap-2 text-[14px]">
        <Spinner size={14} className="shrink-0 text-accent" />
        <span className="font-semibold">Проверка</span>
        <span className="truncate text-muted">· шаг {live.step} из {live.steps} · {live.title}</span>
      </p>
      {total > 0 && <>
        <ProgressBar value={live.done / total} className="mt-2.5" label={`${live.title}: ${live.done} из ${total}`} />
        <p className="mt-1 text-xs tabular-nums text-muted">{count(live.done)} из {count(total)}</p>
      </>}
      {live.did.length > 0 && (
        <p className="mt-1.5 text-xs">
          <span className="text-muted">Сделано само: </span>
          {live.did.map((x) => `${x.title} — ${count(x.count)}`).join(' · ')}
        </p>
      )}
      <p className="mt-1.5 flex items-center gap-2 text-xs text-muted">
        <span className="tabular-nums">идёт {span(now - parseTime(live.started_at).getTime())}{left != null && ` · осталось ≈ ${span(left)}`}</span>
        {live.did.length > 0 && <Link to="/tidy/journal" className="ml-auto font-semibold text-accent hover:underline">Журнал</Link>}
      </p>
    </section>
  );
}

/** «Наведение порядка» (from «Меню»): what the Hub puts right in the library by itself, and what it asks. On top, what
 * was done by itself this week (to «Журнал», where it is taken back) and what waits for an answer; then the questions —
 * all at once, or a tab's — what they are about — and within it what is to be done. «Доверие» says what is done by itself, asked or not looked for. The admins start a
 * look-through by hand; it also runs every night. */
export function TidyPage() {
  const route = useRoute();
  const asked = route.query.get('tab');
  const fix = route.query.get('fix');
  // come from a mark on a page (`lib/tidyMarks`): that proposal, lit, and the way back
  const focus = Number(route.query.get('p')) || null;
  const viewParam = route.query.get('view');
  const view: View = viewParam === 'waiting' || viewParam === 'fixed' ? viewParam : 'decide';
  const setView = (value: View) => navigate(value === 'decide' ? '/tidy' : `/tidy?view=${value}`, { replace: true });
  const overview = useAsync((s) => api.tidy(s), [], true, 'tidy');
  const o = overview.data;
  // the tab asked for, else every question at once; within it, what is to be done, or all of it
  const tab: Tab = tabOf(asked) ?? 'all';
  const pick = (id: Tab, what: string | null = null) =>
    navigate(`/tidy?tab=${id}${what ? `&fix=${what}` : ''}${focus ? `&p=${focus}` : ''}`, { replace: true });
  const shownTab = tab === 'all' ? null : o?.sections.find((x) => x.id === tab) ?? null;
  const shownFix = shownTab?.fixes.find((f) => f.id === fix) ?? null;
  const [scanning, setScanning] = useState(false);

  useHubEvent('tidy', () => overview.reload(true));
  // while a look-through goes, its end is asked for now and then too (an event may be missed)
  useEffect(() => {
    if (!o?.running) return;
    const t = window.setInterval(() => overview.reload(true), 5000);
    return () => window.clearInterval(t);
  }, [o?.running, overview]);

  const scan = async () => {
    setScanning(true);
    await attempt(() => api.tidyScan(), 'Проверка началась — это займёт пару минут');
    setScanning(false);
    overview.reload(true);
  };

  return (
    <div className="pb-10">
      <PageHeader
        title="Наведение порядка"
        back="/more"
        right={
          // a phone has the room for the title only: the buttons are their icons there
          <>
            {o?.can_scan && (
              <>
                <Button small icon="refresh" busy={scanning || o.running} disabled={o.running} onClick={scan} className="mr-1 whitespace-nowrap max-sm:hidden">
                  {o.running ? 'Проверяю' : 'Проверить сейчас'}
                </Button>
                <IconButton icon="refresh" label="Проверить сейчас" busy={scanning || o.running} disabled={o.running} onClick={scan} className="sm:hidden" />
              </>
            )}
            <IconButton icon="sliders" label="Доверие" title="Доверие: что делать самому, о чём спрашивать" onClick={() => navigate('/tidy/trust')} />
            <IconButton icon="history" label="Журнал" title="Журнал: сделанное само и решённое" onClick={() => navigate('/tidy/journal')} className="mr-1" />
          </>
        }
      />
      {!o ? (
        overview.error ? <ErrorState text={overview.error} onRetry={() => overview.reload()} /> : <SkeletonRows n={6} />
      ) : (
        <>
          <div className="px-4 pt-4 lg:px-6">
            <Segmented<View> label="Состояние проверки" value={view} onChange={setView} options={[
              { value: 'decide', label: 'Нужно решение', count: o.total || null },
              { value: 'waiting', label: 'Ждём данных' },
              { value: 'fixed', label: 'Исправлено' },
            ]} />
            {o.running ? <TidyProgress o={o} onOver={() => overview.reload(true)} />
              : <p className="pt-2 text-xs text-muted">{statusLine(o)}</p>}
            {o.reading_texts > 0 && (
              <p className="pt-1 text-xs text-muted">Сверяю тексты с другими источниками · осталось {count(o.reading_texts)}</p>
            )}
          </div>
          {view === 'waiting' && <WaitingForEvidence />}
          {view === 'fixed' && <TidyHistory applied />}
          {view === 'decide' && <>
          <div className="px-4 pt-3 lg:px-6">
            <Segmented<Tab>
              label="О чём вопросы"
              value={tab}
              onChange={(id) => pick(id)}
              options={[{ value: 'all' as Tab, label: 'Все', count: o.total || null },
                        ...o.sections.map((x) => ({ value: x.id as Tab, label: x.title, count: x.count || null }))]}
            />
            {shownTab && shownTab.fixes.length > 1 && (
              <div role="group" aria-label="Что сделать" className="mt-2 flex flex-wrap gap-1.5">
                {[{ id: null as string | null, title: 'Всё', count: shownTab.count }, ...shownTab.fixes].map((f) => (
                  <button key={f.id ?? 'all'} type="button" aria-pressed={(shownFix?.id ?? null) === f.id}
                    onClick={() => pick(shownTab.id, f.id)}
                    className={cx('min-h-8 rounded-full px-3 text-[13px] font-medium transition',
                      (shownFix?.id ?? null) === f.id ? 'bg-fg text-bg' : 'bg-fg/8 text-muted hover:bg-fg/15 hover:text-fg')}>
                    {f.title}{f.count ? <span className="ml-1.5 tabular-nums opacity-70">{f.count}</span> : null}
                  </button>
                ))}
              </div>
            )}
          </div>
          {focus && (
            <button type="button" onClick={() => goBack('/tidy')} className="mx-4 mt-3 flex min-h-9 items-center gap-1 text-[13px] font-semibold text-ai hover:underline lg:mx-6">
              <Icon name="chevron" size={16} className="rotate-180" />
              Вернуться
            </button>
          )}
          <Proposals
              key={`${tab}:${shownFix?.id ?? ''}`}
              tab={tab === 'all' ? null : tab}
              fix={shownFix?.id ?? null}
              sure={shownFix ? shownFix.sure : shownTab?.sure ?? 0}
              focus={focus}
              checked={o.checked_at}
              onChange={() => overview.reload(true)}
          />
          {tab === 'albums' && !shownFix && <AlbumMergeSection onChange={() => overview.reload(true)} />}
          </>}
        </>
      )}
    </div>
  );
}

/** A tab's proposals (of what is to be done in it, if one is picked). A decided one stays where it was, dimmed, with «Отменить», until the list is asked anew
 * (another tab, a look-through done). */
/** The tracks the proposals are about, as every list shows them: their cards, asked in one request. */
/** The other track a proposal is about: a double's copy that stays, a version's original — its row is on the card
 * too. */
const pairOf = (p: TidyProposalOut) => (p.kind === 'double' || p.kind === 'listen' ? p.show.keep_id : p.kind === 'version' ? p.show.of_id : null) ?? null;

/** The cards of a list's tracks not had: said once, over the list, with the way to ask again. */
function CardsFailed({ cards }: { cards: TrackCards }) {
  if (cards.state !== 'failed') return null;
  return (
    <div className="mx-2 mt-3 flex flex-wrap items-center gap-3 rounded-xl bg-danger/10 px-3 py-3 sm:px-4 lg:mx-4" role="alert">
      <Icon name="alert" size={20} className="shrink-0 text-danger" />
      <span className="min-w-0 flex-1 text-[14px]">
        <span className="block font-medium">Не удалось загрузить треки</span>
        <span className="block text-[13px] text-muted">{cards.error ?? 'Хаб не ответил'}. Без них предложения не показать.</span>
      </span>
      <Button small variant="outline" icon="refresh" onClick={cards.retry}>Повторить</Button>
    </div>
  );
}

/** How long the cards of a list's tracks are waited for. */
const CARDS_WAIT_MS = 30_000;

/** How the cards of a list's tracks came: still asked, not had (the Hub did not answer), or here. */
type CardsState = 'loading' | 'failed' | 'ready';

interface TrackCards {
  get: (id: number | null | undefined) => TrackOut | undefined;
  state: CardsState;
  error?: string;
  retry: () => void;
}

function useTrackCards(rows: readonly TidyProposalOut[] | null | undefined): TrackCards {
  const ids = [...new Set((rows ?? []).flatMap((p) => [
    ...(p.subject_type === 'track' ? [p.subject_id] : []),
    ...(pairOf(p) ? [pairOf(p) as number] : []), // a double's copy that stays, a version's original
  ]))].sort((a, b) => a - b);
  const key = ids.join(',');
  const res = useAsync(async (signal) => {
    if (!ids.length) return [];
    try {
      return await api.trackCards(ids, AbortSignal.any([signal, AbortSignal.timeout(CARDS_WAIT_MS)]));
    } catch (e) {
      // waited for long enough: the Hub is stuck on them — said, not waited for without end
      if (!signal.aborted && e instanceof DOMException && e.name === 'TimeoutError') throw new Error('Хаб не ответил');
      throw e;
    }
  }, [key], true, `tidy:cards:${key}`);
  const map = new Map((res.data ?? []).filter((t) => t.library_track_id != null).map((t) => [t.library_track_id as number, t]));
  return {
    get: (id) => (id == null ? undefined : map.get(id)),
    state: res.data ? 'ready' : res.error ? 'failed' : 'loading',
    error: res.error,
    retry: () => res.reload(),
  };
}

function proposalCards(proposals: TidyProposalOut[]) {
  const cards: TidyProposalOut[][] = [];
  const albums = new Map<number, TidyProposalOut[]>();
  for (const proposal of proposals) {
    const target = proposal.kind === 'album_edition' ? proposal.show.target_edition?.id : undefined;
    const grouped = target != null ? albums.get(target) : undefined;
    if (grouped) {
      grouped.push(proposal);
    } else {
      const card = [proposal];
      cards.push(card);
      if (target != null) albums.set(target, card);
    }
  }
  return cards;
}

function EditionProposalCard({ proposals, lit, busy, onDecide }: {
  proposals: TidyProposalOut[];
  lit: boolean;
  busy: number | 'sure' | 'more' | null;
  onDecide: (proposals: TidyProposalOut[], what: TidyDecision) => void;
}) {
  const target = proposals[0].show.target_edition!;
  return <section className={cx('rounded-2xl bg-surface p-3 sm:p-4', lit && 'ring-2 ring-info')}>
    <h3 className="mb-2 text-base font-semibold">{proposals.every((p) => p.show.attachment) ? 'Добавить релиз к альбому?' : 'Связать издания?'}</h3>
    <div className="rounded-lg bg-raised p-2">
      <Link to={albumPath({ ref: '', release_id: target.id })} className="flex items-center gap-3 hover:underline">
        <EditionDetails album={{ ...target, count: target.tracks }} />
        <span className="shrink-0 text-xs text-muted">Основное издание</span>
      </Link>
      <div className="mt-1 pl-[3.75rem]">
        <EditionSources links={target.links} sources={target.sources} />
      </div>
    </div>
    <ul className="mt-2 divide-y divide-line">
      {proposals.map((proposal) => {
        const edition = proposal.show.source_edition!;
        return <li key={proposal.id} className="py-2">
          <div className="flex items-center gap-2 sm:gap-3">
            <Link to={albumPath({ ref: '', release_id: edition.id })} className="flex min-w-0 flex-1 items-center gap-3 hover:underline">
              <EditionDetails album={{ ...edition, count: edition.tracks }} />
            </Link>
          </div>
          <div className="mt-1 space-y-1 px-2">
            <EditionSources links={edition.links} sources={edition.sources} />
            <p className="text-xs text-muted">{proposal.why}</p>
            {proposal.show.edition_warning && <p className="text-xs text-warn">{proposal.show.edition_warning}</p>}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <EditionPreview release={String(edition.id)} compareWith={target.id} label="Сравнить треклисты" />
              {proposal.state === 'open'
                ? <div className="flex flex-wrap gap-2">
                  <Button small variant="outline" disabled={busy !== null} onClick={() => onDecide([proposal], 'reject')}>Оставить отдельно</Button>
                  <Button small variant={proposal.show.edition_warning ? 'outline' : 'primary'} busy={busy === proposal.id}
                    disabled={busy !== null} onClick={() => onDecide([proposal], 'accept')}>
                    {proposal.show.attachment ? 'Добавить к альбому' : 'Связать издания'}
                  </Button>
                </div>
                : <div className="flex items-center gap-2 text-xs text-muted">
                  <span role="status">{proposal.state === 'accepted' ? (proposal.show.attachment ? 'Добавлено к альбому' : 'Объединено') : proposal.state === 'rejected' ? 'Оставлено отдельно' : 'Отменено'}</span>
                  <button type="button" disabled={busy !== null} className="min-h-8 px-2 underline"
                    onClick={() => onDecide([proposal], proposal.state === 'accepted' ? 'revert' : 'reopen')}>
                    {proposal.state === 'reverted' ? 'Вернуть на рассмотрение' : 'Отменить'}
                  </button>
                </div>}
            </div>
          </div>
        </li>;
      })}
    </ul>
  </section>;
}

const PROPOSALS_PAGE = 32;

function Proposals({ tab, fix, sure, focus, checked, onChange }: { tab: TidyTab | null; fix: string | null; sure: number; focus: number | null; checked: string | null; onChange: () => void }) {
  const res = useAsync((s) => api.tidyProposals({ tab, fix }, { limit: PROPOSALS_PAGE, focus }, s), [tab, fix, focus]);
  const [rows, setRows] = useState<TidyProposalOut[] | null>(null);
  const [offset, setOffset] = useState(0);
  const [more, setMore] = useState(false);
  const [busy, setBusy] = useState<number | 'sure' | 'more' | null>(null);
  useEffect(() => {
    if (!res.data) return;
    const count = proposalCards(res.data).length;
    setRows(res.data);
    setOffset(count);
    setMore(count === PROPOSALS_PAGE);
  }, [res.data]);
  useHubEvent('tidy', (d) => { if (d.kind === 'checked' || d.kind === 'answered') res.reload(true); });
  useWindowEvent(EDITED_EVENT, () => res.reload(true));

  // the proposal a mark led to is brought into view once the list is there
  const lit = useRef<HTMLLIElement>(null);
  const seen = useRef<number | null>(null);
  useEffect(() => {
    if (!focus || seen.current === focus || !lit.current) return;
    seen.current = focus;
    lit.current.scrollIntoView({ block: 'center', behavior: 'smooth' });
  });

  const decide = async (proposals: TidyProposalOut[], what: TidyDecision, skip?: string[]) => {
    setBusy(proposals[0].id);
    for (const p of proposals) {
      try {
        const next = await api.tidyDecide(p.id, what, skip);
        if (next.state === 'accepted' || next.state === 'rejected') dropMark(p.id);
        setRows((xs) => next.state === 'open' ? (xs ?? []).map((x) => (x.id === p.id ? next : x))
          : (xs ?? []).filter((x) => x.id !== p.id));
      } catch (e) {
        toast(e instanceof Error ? e.message : 'Не получилось', 'error');
        if ((e as { status?: number }).status === 409) setRows((xs) => (xs ?? []).filter((x) => x.id !== p.id));
      }
    }
    setBusy(null);
    res.reload(true);
    onChange();
  };

  const loadMore = async () => {
    setBusy('more');
    const page = await attempt(() => api.tidyProposals({ tab, fix }, { offset, limit: PROPOSALS_PAGE, focus }));
    setBusy(null);
    if (!page) return;
    const added = proposalCards(page).length;
    setOffset((start) => start + added);
    setMore(added === PROPOSALS_PAGE);
    setRows((current) => [...(current ?? []), ...page.filter((row) => !current?.some((p) => p.id === row.id))]);
  };

  const acceptSure = async () => {
    setBusy('sure');
    if (!tab) return;
    const r = await attempt(() => api.tidyAcceptSure(tab, fix));
    setBusy(null);
    if (r) {
      toast(r.failed ? `Принято: ${r.accepted}. Не получилось: ${r.failed} — уже изменились.` : `Принято: ${r.accepted}`, 'success');
      res.reload(true);
      onChange();
    }
  };

  const shown = rows ?? res.data;
  const tracks = useTrackCards(shown);
  const waiting = (shown ?? []).filter((p) => p.state === 'open' && p.sure).length;
  if (tab === 'albums' && !fix && shown?.length === 0) return null;
  return (
    <div className="max-w-4xl">
      <div className="flex flex-wrap items-center gap-3 px-4 pt-3 lg:px-6">
        {tab && <p className="min-w-0 flex-1 text-[13px] leading-snug text-muted max-sm:basis-full">{(fix && FIX_ABOUT[fix]) || ABOUT[tab]}</p>}
        {sure > 0 && waiting > 0 && (
          <Button small variant="primary" icon="check" busy={busy === 'sure'} onClick={acceptSure} className="whitespace-nowrap max-sm:w-full">
            Принять уверенные · {sure}
          </Button>
        )}
      </div>
      {!shown ? (
        res.error ? <ErrorState text={res.error} onRetry={() => res.reload()} /> : <SkeletonRows n={5} />
      ) : shown.length === 0 ? (
        <Empty icon="check" title={tab ? 'Здесь всё в порядке' : 'Вопросов нет'}
          text={checked ? `Последняя проверка ${fmtWhen(checked)}` : undefined} />
      ) : (
        <>
          <CardsFailed cards={tracks} />
          <ul className="mt-3 space-y-2 px-2 lg:px-4">
            {proposalCards(shown).map((group) => {
              const proposal = group[0];
              const active = group.some((p) => p.id === focus);
              return <li key={proposal.id} ref={active ? lit : undefined}>
                {proposal.kind === 'album_edition' && proposal.show.target_edition && proposal.show.source_edition
                  ? <EditionProposalCard proposals={group} lit={active} busy={busy} onDecide={decide} />
                  : <ProposalCard p={proposal} lit={active} busy={busy === proposal.id}
                    onDecide={(what, skip) => decide(group, what, skip)} cards={tracks} />}
              </li>;
            })}
          </ul>
          {more && <div className="px-4 pt-4 lg:px-6">
            <Button small variant="outline" disabled={busy !== null && busy !== 'more'} busy={busy === 'more'} onClick={loadMore}>Показать ещё</Button>
          </div>}
        </>
      )}
    </div>
  );
}

/** Where the subject leads: a track and an album — to their album, an artist — to their page. */
function subjectLink(p: TidyProposalOut): string | null {
  if (p.subject_type === 'release') return albumPath({ ref: '', release_id: p.subject_id });
  if (p.subject_type === 'artist') return artistPath({ ref: '', hub_artist_id: p.show.artist_id ?? p.subject_id });
  return p.show.album_id ? albumPath({ ref: `lib:${p.show.album_id}` }) : null;
}

const WHAT: Record<TidyProposalOut['subject_type'], string> = { track: 'Трек', album: 'Альбом', artist: 'Исполнитель', release: 'Релиз' };

/** The subject as the proposal names it: its picture, what it is and whose; then «было → станет» in the kind's words. */
function ProposalCard({ p, busy, onDecide, journal, lit, cards }: {
  p: TidyProposalOut; busy: boolean; onDecide: (what: TidyDecision, skip?: string[]) => void; journal?: boolean;
  /** the one a mark on a page led to */
  lit?: boolean;
  /** the tracks of the list as every list shows a track (`useTrackCards`): the track it is about heads the card;
   * the other one (`pairOf`) — a double's copy that stays, under the one that goes, or a version's original, above
   * the version — has its row too; each row plays, to be compared */
  cards: TrackCards;
}) {
  const track = p.subject_type === 'track' ? cards.get(p.subject_id) : undefined;
  const pair = cards.get(pairOf(p));
  const frame = cx('rounded-xl bg-raised/60 pb-2 pt-1 transition', lit && 'bg-ai/10 ring-2 ring-ai', p.state !== 'open' && !journal && 'opacity-60');
  const lacking = p.subject_type === 'track' && (!track || (pairOf(p) != null && !pair));
  if (lacking && cards.state === 'loading') {
    return <div className={frame} aria-busy="true"><SkeletonRows n={pairOf(p) != null ? 2 : 1} /></div>;
  }
  if (lacking && cards.state === 'failed') {
    // the rows are what is compared: without them there is nothing to answer — said so, not drawn some other way
    return (
      <div className={cx(frame, 'flex flex-wrap items-center gap-3 px-3 py-3 sm:px-4')} role="alert">
        <Icon name="alert" size={20} className="shrink-0 text-dim" />
        <span className="min-w-0 flex-1 text-[14px]">
          <span className="block text-muted">Не загрузилось</span>
          <span className="block truncate text-[13px] text-muted">{[p.show.title_now || p.show.title || p.was, p.show.line].filter(Boolean).join(' · ')}</span>
        </span>
      </div>
    );
  }
  // a track the Hub has no more (the copy a double deleted, in the journal): its row as the proposal names it
  const row = (t: TrackOut | undefined, title: string | null | undefined, artist = p.show.line, cover = p.show.cover) => t
    ? <TrackRow track={t} showAlbum />
    : <GoneRow title={title || p.was} artist={artist} cover={cover} />;
  const to = subjectLink(p);
  const head = [WHAT[p.subject_type], p.show.line].filter(Boolean).join(' · ');
  const decided = p.state !== 'open';
  const picture = p.subject_type === 'artist'
    ? <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-raised text-lg font-bold uppercase text-muted">{(p.show.name || p.was).slice(0, 1)}</span>
    : <Cover src={p.show.cover} size={48} />;

  let body: ReactNode;
  if (p.kind === 'lyrics') {
    body = (
      <>
        <span className="block truncate text-[15px] font-semibold">{p.show.title_now}</span>
        <span className="mt-1 block space-y-0.5">
          {(p.show.lines ?? []).map((line, i) => (
            <span key={i} className="block truncate text-[13px] text-muted line-through decoration-danger/70">{line}</span>
          ))}
        </span>
        <span className="mt-1 block text-[13px] font-semibold">{p.to}</span>
      </>
    );
  } else if (p.kind === 'uncensor') {
    body = (
      <>
        <span className="block truncate text-[15px] font-semibold">{p.show.title_now}</span>
        <span className="mt-1 block space-y-1">
          {(p.show.pairs ?? []).map((x, i) => (
            <span key={i} className="block">
              <span className="block break-words text-[13px] text-muted line-through decoration-danger/70">{x.was}</span>
              <span className="block break-words text-[13px] font-semibold"><span className="text-dim">→ </span>{x.to}</span>
              {x.source && <span className="block text-xs text-dim">{x.source}</span>}
            </span>
          ))}
        </span>
      </>
    );
  } else {
    body = (
      <>
        <span className="line-clamp-2 block break-words text-[14px] text-muted line-through decoration-danger/70">{p.was}</span>
        <span className="line-clamp-2 block break-words text-[15px] font-semibold"><span className="text-dim">→ </span>{p.to}</span>
        {p.kind === 'artist' && p.show.into_line && <span className="block text-[12px] text-dim">{p.show.line} → {p.show.into_line}</span>}
      </>
    );
  }

  // what changes, without the track's name: under the track's own row
  const coverage = p.show.coverage;
  const change: ReactNode = p.kind === 'lyrics' ? (
    <>
      {(p.show.lines ?? []).map((line, i) => {
        const proof = p.show.evidence?.find((item) => item.line === p.show.drop_at?.[i]);
        return (
          <span key={i} className="block">
            <s className="block truncate text-[13px] text-muted decoration-danger/70">{line}</s>
            {!!proof?.sources.length && (
              <span className="block text-xs text-dim">
                Сверено с {proof.sources.map((entry) => serviceName(entry.source)).join(', ')}
              </span>
            )}
          </span>
        );
      })}
      <span className="mt-0.5 block text-[13px] font-semibold">{p.to}</span>
    </>
  ) : p.kind === 'uncensor' ? (
    <>
      {coverage && <span className="block text-xs text-muted">Восстановлено строк {coverage.fixed} из {coverage.total}</span>}
      {(p.show.pairs ?? []).map((x, i) => (
      <span key={i} className="block">
        <s className="block break-words text-[13px] text-muted decoration-danger/70">{x.was}</s>
        <span className="block break-words text-[13px] font-semibold"><span className="text-dim">→ </span>{x.to}</span>
        {x.source && <span className="block text-xs text-dim">{x.source}</span>}
      </span>
      ))}
    </>
  ) : (
    <>
      <span className="line-clamp-2 block break-words text-[14px] text-muted line-through decoration-danger/70">{p.was}</span>
      <span className="line-clamp-2 block break-words text-[15px] font-semibold"><span className="text-dim">→ </span>{p.to}</span>
    </>
  );

  const double = p.kind === 'double';
  const merged = p.show.answer === 'duplicate';
  const done = p.auto ? (p.by === 'ai' ? 'Сделано само · решил ИИ' : 'Сделано само') :
    double || merged || p.kind === 'album_edition' ? 'Объединено' : p.kind === 'version' ? 'Связаны как версии' : 'Принято';
  const stateWord = p.state === 'accepted' ? done : p.state === 'rejected' ? (p.show.answer === 'different_song' ? 'Разные песни' : 'Отклонено') :
    p.state === 'reverted' ? (double ? 'Разъединено' : 'Откачено') : journal ? 'Снова на рассмотрении' : '';
  const actions = journal ? (
    p.state !== 'open' && (
      <span className="flex flex-wrap gap-2 max-sm:w-full">
        {p.state === 'accepted' && (
          <Button small variant="outline" disabled={busy} onClick={() => onDecide('revert')} className="whitespace-nowrap max-sm:flex-1">Откатить</Button>
        )}
        <Button small variant="outline" busy={busy} onClick={() => onDecide('review')} className="whitespace-nowrap max-sm:flex-1"
          title={p.state === 'accepted' ? 'Откатить и снова показать в «Наведении порядка»' : 'Снова показать в «Наведении порядка»'}>
          Вернуть на рассмотрение
        </Button>
      </span>
    )
  ) : decided ? (
    <span className="flex items-center gap-2 text-[13px] text-muted">
      {stateWord}
      <button type="button" disabled={busy} onClick={() => onDecide(p.state === 'accepted' ? 'revert' : 'reopen')} className="min-h-9 px-2 underline hover:text-fg disabled:opacity-50">
        Отменить
      </button>
    </span>
  ) : p.kind === 'version' ? (
    <span className="flex flex-wrap gap-2 max-sm:w-full max-sm:flex-col">
      <Button small variant="outline" disabled={busy} onClick={() => onDecide('reject')}>Это разные песни</Button>
      <Button small variant="outline" disabled={busy} onClick={() => onDecide('duplicate')} title="Объединить в один трек и оставить лучший файл">Это одна песня (дубликат)</Button>
      <Button small variant="primary" disabled={busy} onClick={() => onDecide('accept')}>Это две версии одного трека</Button>
    </span>
  ) : (
    <span className="flex gap-2 max-sm:w-full">
      <Button small variant="outline" disabled={busy} onClick={() => onDecide('reject')} className="max-sm:flex-1">{p.kind === 'album_edition' ? 'Оставить отдельно' : 'Отклонить'}</Button>
      <Button small variant="primary" busy={busy} onClick={() => onDecide('accept')} className="max-sm:flex-1">{double || p.kind === 'album_edition' ? 'Объединить' : 'Принять'}</Button>
    </span>
  );

  if (p.kind === 'album_edition' && p.show.target_edition && p.show.source_edition) {
    return (
      <div className={cx(frame, 'p-3 sm:p-4')}>
        <div className="grid gap-2 sm:grid-cols-2">
          {[p.show.target_edition, p.show.source_edition].map((edition) => (
            <Link key={edition.id} to={albumPath({ ref: '', release_id: edition.id })}
              className="flex min-w-0 items-center gap-3 rounded-lg bg-raised p-2 hover:bg-hover">
              <Cover src={edition.cover} size={48} icon="disc" />
              <span className="min-w-0 flex-1">
                <span className="block truncate font-semibold">{edition.title}</span>
                <span className="block truncate text-xs text-muted">{edition.artist} · {tracksWord(edition.tracks)}</span>
                {edition.id === p.show.target_edition?.id && <span className="text-xs text-accent">Основной</span>}
              </span>
              <ServiceBadge service={catalogService(edition.source)} />
            </Link>
          ))}
        </div>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          <p className="text-[13px] text-muted">{p.why}</p>
          {actions}
        </div>
      </div>
    );
  }

  if (p.kind === 'listen') {
    return <ListenCard p={p} track={track} pair={pair} busy={busy} onDecide={onDecide} journal={journal} lit={lit} actions={journal ? actions : (
      <button type="button" disabled={busy} onClick={() => onDecide(p.state === 'accepted' ? 'revert' : 'reopen')} className="min-h-9 px-2 text-[13px] text-muted underline hover:text-fg disabled:opacity-50">
        Отменить
      </button>
    )} />;
  }

  if (p.kind === 'twin') {
    return <TwinCard p={p} busy={busy} onDecide={onDecide} journal={journal} lit={lit} actions={journal ? actions : (
      <span className="flex items-center gap-2 text-[13px] text-muted">
        <button type="button" disabled={busy} onClick={() => onDecide(p.state === 'accepted' ? 'revert' : 'reopen')} className="min-h-9 px-2 underline hover:text-fg disabled:opacity-50">
          Отменить
        </button>
      </span>
    )} />;
  }

  if (p.kind === 'artist' && p.show.into_id) {
    // two artists that are one: the two photos overlapping, their names and tracks, an arrow, the one they become;
    // answered as the artist's window answers it (`ArtistAnswers`): one artist, his project, another person
    const said = p.state === 'accepted' ? (p.show.answer === 'project' ? 'Его проект' : 'Объединено')
      : p.state === 'rejected' ? 'Это другой' : stateWord;
    const answers = journal ? actions : decided ? (
      <span className="flex items-center gap-2 text-[13px] text-muted">
        {said}
        <button type="button" disabled={busy} onClick={() => onDecide(p.state === 'accepted' ? 'revert' : 'reopen')} className="min-h-9 px-2 underline hover:text-fg disabled:opacity-50">
          Отменить
        </button>
      </span>
    ) : (
      <ArtistAnswers busy={busy} className="w-full sm:w-auto sm:min-w-[420px]"
        onMerge={() => onDecide('accept')} onProject={() => onDecide('project')} onApart={() => onDecide('reject')} />
    );
    const count = (line?: string | null) => Number(/\d+/.exec(line ?? '')?.[0] ?? 0);
    const total = count(p.show.line) + count(p.show.into_line);
    const ring = 'rounded-full ring-[3px] ring-surface';
    const other = artistPath({ ref: '', hub_artist_id: p.show.artist_id ?? p.subject_id });
    const into = artistPath({ ref: '', hub_artist_id: p.show.into_id });
    return (
      <div className={cx('rounded-xl bg-raised/60 p-4 transition sm:p-5', lit && 'bg-ai/10 ring-2 ring-ai', decided && !journal && 'opacity-60')}>
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:gap-6">
          <div className="flex min-w-0 flex-1 items-center gap-4">
            <span className="relative h-14 w-[92px] shrink-0">
              <Cover src={p.show.picture} size={56} round icon="user" className={cx('absolute left-0 top-0', ring)} />
              <Cover src={p.show.into_picture} size={56} round icon="user" className={cx('absolute left-9 top-0', ring)} />
            </span>
            <span className="flex min-w-0 flex-col gap-1">
              <Link to={other} className="flex min-w-0 items-baseline gap-2 text-[15px] font-semibold hover:underline">
                <span className="truncate">{p.show.name || p.was}</span>
                <span className="shrink-0 text-[12px] font-medium text-muted">{count(p.show.line)}</span>
              </Link>
              <Link to={into} className="flex min-w-0 items-baseline gap-2 text-[15px] font-semibold hover:underline">
                <span className="truncate">{p.show.into_name || p.to}</span>
                <span className="shrink-0 text-[12px] font-medium text-muted">{count(p.show.into_line)}</span>
              </Link>
            </span>
          </div>
          <Icon name="chevron" size={28} className="shrink-0 self-center text-ai max-sm:rotate-90" />
          <Link to={into} className="flex min-w-0 flex-1 items-center gap-4">
            <Cover src={p.show.into_picture} size={64} round icon="user" className="shrink-0 rounded-full ring-2 ring-ai ring-offset-[3px] ring-offset-surface" />
            <span className="flex min-w-0 flex-col gap-1">
              <span className="truncate text-lg font-bold">{p.show.into_name || p.to}</span>
              {total > 0 && <span className="text-[13px] font-semibold text-ai">{total} {plural(total, ['трек', 'трека', 'треков'])}</span>}
            </span>
          </Link>
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <span className="flex min-w-0 flex-1 basis-40 flex-col gap-1">
            <span title={p.why || undefined} className="w-fit"><ByMark p={p} /></span>
            {journal && (
              <span className="text-[12px] text-dim">
                {said}{p.decided_by ? ` · ${p.decided_by}` : ''}{p.decided_at ? ` · ${fmtWhen(p.decided_at)}` : ''}
              </span>
            )}
          </span>
          {answers && <div className="shrink-0 max-sm:w-full">{answers}</div>}
        </div>
      </div>
    );
  }

  if (p.kind === 'import_match') {
    const review = { source: (p.show.source ?? 'yandex') as ImportSource, title: p.show.title ?? '', artist: p.show.artist ?? '',
      duration_s: p.show.duration_s ?? null, cover_url: p.show.cover ?? null };
    const separated = p.show.separated_track_id;
    const target = separated ? filePickerTarget({ ...review, library_track_id: separated }) : null;
    const label = (text: ReactNode, tone: string) => <p className={cx('px-3 pt-2 text-[12px] font-semibold sm:px-4', tone)}>{text}</p>;
    const answers = target ? (
      <Button small variant="outline" onClick={() => openFindFile(target)}>Найти файл для записи из импорта</Button>
    ) : journal || decided ? actions : (
      <span className="flex flex-wrap gap-2 max-sm:w-full">
        <Button small variant="outline" busy={busy} onClick={() => onDecide('reject')} className="max-sm:flex-1">Разные записи</Button>
        <Button small variant="primary" busy={busy} onClick={() => onDecide('accept')} className="max-sm:flex-1">Совпадает</Button>
      </span>
    );
    return (
      <div className={cx('rounded-xl bg-raised/60 pb-2 pt-1 transition', lit && 'bg-ai/10 ring-2 ring-ai', decided && !journal && 'opacity-60')}>
        {label(<>В импорте · <ServiceBadge service={review.source} size={12} /></>, 'text-muted')}
        <div className="flex min-h-14 items-center gap-3 px-3 py-1.5 sm:px-4">
          <Cover src={review.cover_url} size={40} icon="note" />
          <span className="min-w-0 flex-1">
            <span className="block truncate text-[15px]">{review.title}</span>
            <span className="block truncate text-[13px] text-muted">{review.artist}</span>
          </span>
          {review.duration_s ? <span className="shrink-0 text-[13px] text-muted tabular-nums">{fmtDuration(review.duration_s)}</span> : null}
        </div>
        {label(p.state === 'accepted' ? 'Совпадает' : separated ? 'Другая запись' : 'Взято из библиотеки', p.state === 'accepted' ? 'text-accent' : 'text-ai')}
        {row(track, p.show.title_now)}
        <div className="mt-1 flex flex-wrap items-center gap-3 px-3 sm:px-4">
          <div className="min-w-0 flex-1 basis-60">
            <span className="flex min-w-0 items-center gap-2">
              <ByMark p={p} />
              {p.why && <span className="truncate text-[12px] text-dim">{p.why}</span>}
            </span>
            {journal && (
              <span className="mt-1 block text-[12px] text-dim">
                {p.state === 'accepted' ? 'Совпадает' : separated ? 'Записи разделены' : stateWord}{p.decided_by ? ` · ${p.decided_by}` : ''}{p.decided_at ? ` · ${fmtWhen(p.decided_at)}` : ''}
              </span>
            )}
          </div>
          {answers && <div className="shrink-0 max-sm:w-full">{answers}</div>}
        </div>
      </div>
    );
  }

  if (p.subject_type === 'track' && pairOf(p) != null) {
    // both tracks as rows: a double's copy that goes and the one that stays, a version's original and the version
    const label = (text: string, more: string | null | undefined, tone: string) => (
      <p className={cx('px-3 pt-2 text-[12px] font-semibold sm:px-4', tone)}>{text}{more ? <span className="font-normal text-muted"> · {more}</span> : null}</p>
    );
    const version = p.kind === 'version';
    const originalKept = p.show.keep_id === p.show.of_id;
    return (
      <div className={cx('rounded-xl bg-raised/60 pb-2 pt-1 transition', lit && 'bg-ai/10 ring-2 ring-ai', decided && !journal && 'opacity-60')}>
        {version ? (
          <>
            {label(merged ? (originalKept ? 'Остался этот трек' : 'Был дубликатом') : 'Оригинал', undefined, 'text-muted')}
            {row(merged && !originalKept ? undefined : pair, p.show.of_title, p.show.of_artist, pair?.cover_small_url ?? pair?.cover_url ?? null)}
            {merged ? label(originalKept ? 'Был дубликатом' : 'Остался этот трек', undefined, 'text-muted') :
              label(p.state === 'accepted' ? 'Его версия' : p.show.answer === 'different_song' ? 'Другая песня' : 'Похоже на его версию',
                p.show.answer !== 'different_song' && p.show.label ? `«${p.show.label}»` : undefined, 'text-ai')}
            {row(merged && originalKept ? undefined : track, p.show.title_now)}
          </>
        ) : (
          <>
            {label(p.state === 'accepted' ? 'Была копией' : 'Копия', p.show.file, 'text-muted')}
            {row(track, p.show.title_now)}
            {!decided && !journal && <div className="flex justify-end px-3 sm:px-4"><ReplaceComparedFile track={track} busy={busy} /></div>}
            {label(p.state === 'accepted' ? 'Стали этим треком' : 'Остаётся', p.show.keep_file, 'text-accent')}
            {row(pair, p.show.keep_title || p.show.title_now)}
            {!decided && !journal && <div className="flex justify-end px-3 sm:px-4"><ReplaceComparedFile track={pair} busy={busy} /></div>}
            {!decided && <JoinedInto p={p} />}
          </>
        )}
        <div className="mt-1 flex flex-wrap items-center gap-3 px-3 sm:px-4">
          <div className="min-w-0 flex-1 basis-60">
            <span className="flex min-w-0 items-center gap-2">
              <ByMark p={p} />
              {p.why && <span className={cx('truncate text-[12px]', p.by === 'ai' && !p.sure ? 'text-warn' : 'text-dim')}>{p.why}</span>}
            </span>
            {journal && (
              <span className="mt-1 block text-[12px] text-dim">
                {stateWord}{p.decided_by ? ` · ${p.decided_by}` : ''}{p.decided_at ? ` · ${fmtWhen(p.decided_at)}` : ''}
              </span>
            )}
          </div>
          {actions && <div className={cx('shrink-0 max-sm:w-full', version && 'max-w-full')}>{actions}</div>}
        </div>
      </div>
    );
  }

  if (p.subject_type === 'track') {
    // the track's own row, as in a playlist or an album; under it what changes
    const text = p.kind === 'lyrics' || p.kind === 'uncensor';
    return (
      <div className={cx('rounded-xl bg-raised/60 pb-2 pt-1 transition', lit && 'bg-ai/10 ring-2 ring-ai', decided && !journal && 'opacity-60')}>
        {row(track, p.show.title_now)}
        <div className="mt-2 px-2 sm:px-3">
          {text && !journal && track ? (
            <LyricsExcerpt p={p} track={track} actions={actions} />
          ) : (
            <div className="flex flex-wrap items-center gap-3 rounded-xl bg-raised px-3 py-2.5 sm:px-4">
              <div className="min-w-0 flex-1 basis-60">
                {change}
                <span className="mt-1 flex min-w-0 items-center gap-2">
                  <ByMark p={p} />
                  {p.why && <span className={cx('truncate text-[12px]', p.by === 'ai' && !p.sure ? 'text-warn' : 'text-dim')}>{p.why}</span>}
                </span>
                {journal && (
                  <span className="mt-1 block text-[12px] text-dim">
                    {stateWord}{p.decided_by ? ` · ${p.decided_by}` : ''}{p.decided_at ? ` · ${fmtWhen(p.decided_at)}` : ''}
                  </span>
                )}
              </div>
              {actions && <div className="shrink-0 max-sm:w-full">{actions}</div>}
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className={cx('flex items-start gap-3 rounded-xl bg-raised/60 p-3 transition max-sm:flex-wrap sm:items-center', lit && 'bg-ai/10 ring-2 ring-ai', decided && !journal && 'opacity-60')}>
      {to ? <Link to={to} className="shrink-0">{picture}</Link> : picture}
      <div className="min-w-0 flex-1">
        <span className="block truncate text-[12px] text-dim">{head}</span>
        {body}
        <span className="mt-1 flex min-w-0 items-center gap-2">
          <ByMark p={p} />
          {p.why && <span className={cx('truncate text-[12px]', p.by === 'ai' && !p.sure ? 'text-warn' : 'text-dim')}>{p.why}</span>}
        </span>
        {journal && (
          <span className="mt-1 block text-[12px] text-dim">
            {stateWord}{p.decided_by ? ` · ${p.decided_by}` : ''}{p.decided_at ? ` · ${fmtWhen(p.decided_at)}` : ''}
          </span>
        )}
      </div>
      {actions && <div className="shrink-0 max-sm:w-full max-sm:pl-[60px]">{actions}</div>}
    </div>
  );
}

/** The row of a track the Hub has no more, drawn as a list draws a track: the picture, the name, whose — dimmed,
 * nothing to play. */
/** What joining a double does, in the listener's words: the two become one track — the one that stays; what was
 * the copy's moves to it (counted: the ♥, the playlists, the listens), the copy's file goes to the trash folder as a
 * file of that track, brought back from its «Файлы трека». Nothing of the listener's is deleted. */
function JoinedInto({ p }: { p: TidyProposalOut }) {
  const m = p.show.moves;
  const moves = [
    m?.liked && '♥',
    m?.playlists ? `${m.playlists} ${plural(m.playlists, ['плейлист', 'плейлиста', 'плейлистов'])}` : null,
    m?.plays ? `${m.plays} ${plural(m.plays, ['прослушивание', 'прослушивания', 'прослушиваний'])}` : null,
  ].filter(Boolean);
  return (
    <div className="mx-3 mt-2 flex gap-3 rounded-xl bg-raised px-3 py-2.5 text-[13px] sm:mx-4 sm:px-4">
      <Icon name="merge" size={18} className="mt-0.5 shrink-0 text-accent" />
      <div className="min-w-0 space-y-0.5">
        <p className="font-semibold">Станут одним треком</p>
        <p className="text-muted">{moves.length ? `Перейдут на него: ${moves.join(', ')}` : 'Всё, что есть у копии, перейдёт на него'}</p>
        <p className="text-muted">
          Файл копии{p.show.file ? ` (${p.show.file})` : ''} уйдёт в корзину — его можно вернуть в{' '}
          {p.show.keep_id ? <Link to={`/file/${p.show.keep_id}`} className="underline hover:text-fg">«Файлах трека»</Link> : '«Файлах трека»'}
        </p>
      </div>
    </div>
  );
}

function GoneRow({ title, artist, cover }: { title: string; artist?: string | null; cover?: string | null }) {
  return (
    <div className="flex min-h-14 items-center gap-3 px-3 py-1.5 opacity-60 sm:px-4">
      <Cover src={cover} size={40} icon="note" />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[15px]">{title}</span>
        <span className="block truncate text-[13px] text-muted">{[artist, 'трека уже нет в библиотеке'].filter(Boolean).join(' · ')}</span>
      </span>
    </div>
  );
}

const PAGE = 50;

/** «Журнал» of «Наведение порядка»: everything done and decided, the latest first — what was done by itself (and by
 * whom: a rule, the AI), what somebody answered. On top, the latest look-throughs that did something by themselves,
 * each taken back at once by an admin; each accepted one with «Откатить», and each with «Вернуть на рассмотрение». */
type Who = 'all' | 'auto' | 'ai' | 'person';
const WHO: { value: Who; label: string; test: (p: TidyProposalOut) => boolean }[] = [
  { value: 'all', label: 'Все', test: () => true },
  { value: 'auto', label: 'Само', test: (p) => p.auto },
  { value: 'ai', label: 'Решил ИИ', test: (p) => p.auto && p.by === 'ai' },
  { value: 'person', label: 'Ответили вы', test: (p) => !p.auto },
];

/** The latest look-throughs that did something by themselves: when, how much, of what; «Откатить всю проверку». */
function Runs({ canUndo, onUndone }: { canUndo: boolean; onUndone: () => void }) {
  const res = useAsync((s) => api.tidyRuns(s), []);
  const [busy, setBusy] = useState<number | null>(null);
  const runs = (res.data ?? []).filter((r) => Object.keys(r.kinds).length > 0).slice(0, 5);
  if (!runs.length) return null;
  const undo = async (id: number) => {
    setBusy(id);
    const r = await attempt(() => api.tidyRevertRun(id));
    setBusy(null);
    if (r) {
      toast(r.failed ? `Откачено: ${r.reverted}. Не получилось: ${r.failed} — уже изменились.` : `Откачено: ${r.reverted}`, 'success');
      res.reload(true);
      onUndone();
    }
  };
  return (
    <section aria-label="Проверки" className="mx-4 mt-3 overflow-hidden rounded-2xl bg-raised/60 lg:mx-6">
      {runs.map((r) => {
        const n = Object.values(r.kinds).reduce((a, b) => a + b, 0);
        return (
          <div key={r.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 border-line px-4 py-3 [&+&]:border-t">
            <span className="min-w-0 flex-1 basis-60">
              <span className="block text-[15px] font-semibold">Проверка {fmtWhen(r.started_at)} · сделано само {n}</span>
              <span className="block truncate text-[13px] text-dim">
                {Object.entries(r.kinds).map(([kind, k]) => `${KIND_TITLE[kind as TidyProposalOut['kind']] ?? kind} ${k}`).join(' · ')}
              </span>
            </span>
            {canUndo && (
              <Button small variant="outline" busy={busy === r.id} disabled={busy !== null} onClick={() => void undo(r.id)} className="whitespace-nowrap">
                Откатить всю проверку
              </Button>
            )}
          </div>
        );
      })}
    </section>
  );
}

export function TidyJournalPage() {
  return <div className="pb-10">
    <PageHeader title="Журнал" back="/tidy?view=fixed" sub="Наведение порядка" />
    <TidyHistory />
  </div>;
}

function TidyHistory({ applied = false }: { applied?: boolean }) {
  const first = useAsync((s) => api.tidyJournal(undefined, s, applied), [applied]);
  const trust = useAsync((s) => api.tidyTrust(s), []);
  const [who, setWho] = useState<Who>('all');
  const [rows, setRows] = useState<TidyProposalOut[] | null>(null);
  const [more, setMore] = useState(true);
  const [busy, setBusy] = useState<number | 'more' | null>(null);
  const tracks = useTrackCards(rows);
  useHubEvent('tidy', () => first.reload(true));
  useEffect(() => {
    if (first.data) {
      setRows(first.data);
      setMore(first.data.length >= PAGE);
    }
  }, [first.data]);

  const decide = async (p: TidyProposalOut, what: TidyDecision) => {
    setBusy(p.id);
    const next = await attempt(() => api.tidyDecide(p.id, what), what === 'review' ? 'Снова в «Наведении порядка»' : 'Откачено');
    setBusy(null);
    if (next) setRows((xs) => (xs ?? []).map((x) => (x.id === p.id ? next : x)));
  };

  const loadMore = async () => {
    const last = rows?.[rows.length - 1];
    if (!last) return;
    setBusy('more');
    const next = await attempt(() => api.tidyJournal(last.id, undefined, applied));
    setBusy(null);
    if (next) {
      setRows((xs) => [...(xs ?? []), ...next]);
      setMore(next.length >= PAGE);
    }
  };

  return (
    <div className="max-w-4xl">
      {applied && <AlbumEvidencePanel />}
      {!rows ? (
        first.error ? <ErrorState text={first.error} onRetry={() => first.reload()} /> : <SkeletonRows n={6} />
      ) : rows.length === 0 ? (
        <Empty icon="history" title={applied ? 'В журнале пока нет применённых правок' : 'Пока ничего не решено'} />
      ) : (
        <div className="max-w-4xl">
          <Runs canUndo={!!trust.data?.can_edit} onUndone={() => first.reload(true)} />
          <div className="px-4 pt-4 lg:px-6">
            <Segmented<Who> label="Кто решил" value={who} onChange={setWho}
              options={WHO.map((w) => ({ value: w.value, label: w.label, count: w.value === 'all' ? null : rows.filter(w.test).length || null }))} />
          </div>
          <p className="px-4 pt-3 text-[13px] text-muted lg:px-6">{rows.length} {plural(rows.length, ['изменение', 'изменения', 'изменений'])}{more ? ' и раньше' : ''}</p>
          <CardsFailed cards={tracks} />
          <ul className="mt-3 space-y-2 px-2 lg:px-4">
            {rows.filter(WHO.find((w) => w.value === who)!.test).map((p) => (
              <li key={p.id}><ProposalCard p={p} journal busy={busy === p.id} onDecide={(what) => void decide(p, what)}
                cards={tracks} /></li>
            ))}
          </ul>
          {more && (
            <div className="px-4 pt-4 lg:px-6">
              <Button small busy={busy === 'more'} onClick={loadMore}>Показать ещё</Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
