import { useEffect, useRef, useState } from 'react';
import { api, type TidyDecision } from '../api/client';
import type { TidyOverviewOut, TidyProgressOut, TidyProposalOut, TidyTab } from '../api/types';
import { EditionDetails, EditionPreview, EditionSources } from '../components/AlbumEditions';
import { Icon } from '../components/Icon';
import { KIND_TITLE } from '../components/TidyMark';
import { Button, Empty, ErrorState, IconButton, PageHeader, ProgressBar, Segmented, Spinner, cx } from '../components/ui';
import { SettingsCardsSkeleton, cascadeProps, useCascadeOnce } from '../components/Skeletons';
import { useHubEvent } from '../lib/events';
import { fmtWhen, parseTime, plural } from '../lib/format';
import { useInterval } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, albumPath, goBack, navigate, useRoute } from '../lib/router';
import { dropMark } from '../lib/tidyMarks';
import { attempt, toast } from '../lib/ui';
import { AlbumMergeSection } from './AlbumMerge';
import { AudioIntelPanel } from '../components/AudioIntelPanel';
import { AlbumEvidencePanel, WaitingForEvidence } from './TidyEvidence';
import { CardsFailed, ProposalCard, useTrackCards } from './TidyProposalCard';
import { TidyReportsTab, TidyUploadsTab } from './TidyReports';

const TABS: TidyTab[] = ['artists', 'albums', 'tracks', 'lyrics'];
/** the tabs of before, in links kept somewhere: what each is about now */
const WAS: Record<string, TidyTab> = { names: 'tracks', twins: 'artists', versions: 'tracks', imports: 'tracks' };
const tabOf = (x: string | null): Tab | null =>
  x === 'reports' || x === 'uploads' ? x : x && (TABS as string[]).includes(x) ? x as TidyTab : x && WAS[x] ? WAS[x] : null;
/** a tab of the page: what the questions are about, or every question at once */
type Tab = TidyTab | 'all' | 'reports' | 'uploads';
type View = 'decide' | 'no_clean' | 'waiting' | 'fixed';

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
  no_clean_audio: 'Сервер уже проверил все доступные площадки и убедился, что студийной записи без цензуры в интернете нет (цензура вшита в единственный официальный мастер). Раз в месяц такие треки автоматически перепроверяются в фоне — при желании можно подобрать файл вручную или оставить текущую запись.',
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
  const [prevProgress, setPrevProgress] = useState(o.progress);
  if (prevProgress !== o.progress) {
    setPrevProgress(o.progress);
    setLive(o.progress);
  }
  const [now, setNow] = useState(() => Date.now());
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
  const view: View = viewParam === 'no_clean' || viewParam === 'waiting' || viewParam === 'fixed' ? viewParam : 'decide';
  const setView = (value: View) => navigate(value === 'decide' ? '/tidy' : `/tidy?view=${value}`, { replace: true });
  const overview = useHubQuery({
    queryKey: qk.tidy.overview(),
    queryFn: (s) => api.tidy(s),
    keep: 'tidy',
  });
  const o = overview.data;
  // the tab asked for, else every question at once; within it, what is to be done, or all of it
  const tab: Tab = tabOf(asked) ?? 'all';
  const pick = (id: Tab, what: string | null = null) =>
    navigate(`/tidy?tab=${id}${what ? `&fix=${what}` : ''}${focus ? `&p=${focus}` : ''}`, { replace: true });
  const shownTab = tab === 'all' || tab === 'reports' || tab === 'uploads' ? null : o?.sections.find((x) => x.id === tab) ?? null;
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
        back="/admin?tab=curator"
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
        overview.error ? <ErrorState text={overview.error} onRetry={() => overview.reload()} /> : <SettingsCardsSkeleton cards={4} className="max-w-4xl px-4 pt-3 lg:px-6" />
      ) : (
        <>
          <div className="px-4 pt-4 lg:px-6">
            <Segmented<View> label="Состояние проверки" value={view} onChange={setView} options={[
              { value: 'decide', label: 'Нужно решение', count: o.total || null },
              ...(((o.no_clean_audio ?? 0) > 0 || view === 'no_clean')
                ? [{ value: 'no_clean' as View, label: 'Чистой версии не нашлось', count: o.no_clean_audio || null }]
                : []),
              { value: 'waiting', label: 'Ждём данных' },
              { value: 'fixed', label: 'Исправлено' },
            ]} />
            {o.running ? <TidyProgress o={o} onOver={() => overview.reload(true)} />
              : <p className="pt-2 text-xs text-muted">{statusLine(o)}</p>}
            {o.reading_texts > 0 && (
              <p className="pt-1 text-xs text-muted">Сверяю тексты с другими источниками · осталось {count(o.reading_texts)}</p>
            )}
            <AudioIntelPanel onPick={(nextTab, nextFix) => pick(nextTab, nextFix)} />
          </div>
          {view === 'no_clean' && (
            <Proposals
              key="no_clean_audio"
              tab="tracks"
              fix="no_clean_audio"
              sure={0}
              focus={focus}
              checked={o.checked_at}
              onChange={() => overview.reload(true)}
            />
          )}
          {view === 'waiting' && <WaitingForEvidence />}
          {view === 'fixed' && <TidyHistory applied />}
          {view === 'decide' && <>
          <div className="px-4 pt-3 lg:px-6">
            <Segmented<Tab>
              label="О чём вопросы"
              value={tab}
              onChange={(id) => pick(id)}
              options={[
                { value: 'all' as Tab, label: 'Все', count: o.total || null },
                ...o.sections.map((x) => ({ value: x.id as Tab, label: x.title, count: x.count || null })),
                { value: 'reports' as Tab, label: 'Жалобы', count: o.reports_open || null },
                { value: 'uploads' as Tab, label: 'Загрузки', count: o.uploads_pending || null },
              ]}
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
          {tab === 'reports' ? (
            <TidyReportsTab onChange={() => overview.reload(true)} />
          ) : tab === 'uploads' ? (
            <TidyUploadsTab onChange={() => overview.reload(true)} />
          ) : (
            <>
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
            </>
          )}
          </>}
        </>
      )}
    </div>
  );
}

/** A tab's proposals (of what is to be done in it, if one is picked). A decided one stays where it was, dimmed, with «Отменить», until the list is asked anew
 * (another tab, a look-through done). */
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
      <Link to={albumPath({ ref: '', release_id: target.id })} className="flex min-w-0 items-center gap-3 hover:underline">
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
            <p className="wrap-anywhere text-xs text-muted">{proposal.why}</p>
            {proposal.show.edition_warning && <p className="wrap-anywhere text-xs text-warn">{proposal.show.edition_warning}</p>}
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
  const res = useHubQuery({
    queryKey: qk.tidy.proposals(tab, fix, focus),
    queryFn: (s) => api.tidyProposals({ tab, fix }, { limit: PROPOSALS_PAGE, focus }, s),
  });
  const [rows, setRows] = useState<TidyProposalOut[] | null>(null);
  const [offset, setOffset] = useState(0);
  const [more, setMore] = useState(false);
  const [busy, setBusy] = useState<number | 'sure' | 'more' | null>(null);
  const [prevData, setPrevData] = useState(res.data);
  if (prevData !== res.data) {
    setPrevData(res.data);
    if (res.data) {
      const count = proposalCards(res.data).length;
      setRows(res.data);
      setOffset(count);
      setMore(count === PROPOSALS_PAGE);
    }
  }
  useHubEvent('tidy', (d) => { if (d.kind === 'checked' || d.kind === 'answered') res.reload(true); });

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
  const cascade = useCascadeOnce(Boolean(shown?.length), `${tab}:${fix ?? ''}`);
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
        res.error ? <ErrorState text={res.error} onRetry={() => res.reload()} /> : <SettingsCardsSkeleton cards={4} className="px-2 pt-3 lg:px-4" />
      ) : shown.length === 0 ? (
        <Empty icon="check" title={tab ? 'Здесь всё в порядке' : 'Вопросов нет'}
          text={checked ? `Последняя проверка ${fmtWhen(checked)}` : undefined} />
      ) : (
        <>
          <CardsFailed cards={tracks} />
          <ul className="mt-3 space-y-2 px-2 lg:px-4">
            {proposalCards(shown).map((group, i) => {
              const proposal = group[0];
              const active = group.some((p) => p.id === focus);
              const cp = cascadeProps(i, cascade);
              return <li key={proposal.id} ref={active ? lit : undefined} className={cp.className} style={cp.style}>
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
  const res = useHubQuery({
    queryKey: qk.tidy.runs(),
    queryFn: (s) => api.tidyRuns(s),
  });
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
  const first = useHubQuery({
    queryKey: qk.tidy.journal(applied),
    queryFn: (s) => api.tidyJournal(undefined, s, applied),
  });
  const trust = useHubQuery({
    queryKey: qk.tidy.trust(),
    queryFn: (s) => api.tidyTrust(s),
  });
  const [who, setWho] = useState<Who>('all');
  const [rows, setRows] = useState<TidyProposalOut[] | null>(null);
  const [more, setMore] = useState(true);
  const [busy, setBusy] = useState<number | 'more' | null>(null);
  const tracks = useTrackCards(rows);
  useHubEvent('tidy', () => first.reload(true));
  const [prevFirstData, setPrevFirstData] = useState(first.data);
  if (prevFirstData !== first.data) {
    setPrevFirstData(first.data);
    if (first.data) {
      setRows(first.data);
      setMore(first.data.length >= PAGE);
    }
  }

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
        first.error ? <ErrorState text={first.error} onRetry={() => first.reload()} /> : <SettingsCardsSkeleton cards={4} className="px-2 pt-3 lg:px-4" />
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
