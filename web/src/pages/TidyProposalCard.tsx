import { type ReactNode } from 'react';
import { api, type TidyDecision } from '../api/client';
import type { ImportSource, TidyProposalOut, TrackOut } from '../api/types';
import { ArtistAnswers } from '../components/ArtistNames';
import { CensorWaveform } from '../components/CensorWaveform';
import { catalogService } from '../components/CatalogSourceMarks';
import { Icon } from '../components/Icon';
import { LyricsExcerpt } from '../components/LyricsExcerpt';
import { ServiceBadge, serviceName } from '../components/ServiceBadge';
import { ByMark } from '../components/TidyMark';
import { TrackRow } from '../components/catalog';
import { Button, Cover, SkeletonRows, cx } from '../components/ui';
import { filePickerTarget, openFindFile } from '../lib/findFile';
import { fmtDuration, fmtWhen, plural, tracksWord } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, albumPath, artistPath } from '../lib/router';
import { ListenCard, ReplaceComparedFile } from './ListenCase';
import { TwinCard } from './TwinCase';

/** The other track a proposal is about: a double's copy that stays, a version's original — its row is on the card
 * too. */
export const pairOf = (p: TidyProposalOut) => (p.kind === 'double' || p.kind === 'listen' ? p.show.keep_id : p.kind === 'version' ? p.show.of_id : null) ?? null;

/** How long the cards of a list's tracks are waited for. */
const CARDS_WAIT_MS = 30_000;

/** How the cards of a list's tracks came: still asked, not had (the Hub did not answer), or here. */
type CardsState = 'loading' | 'failed' | 'ready';

export interface TrackCards {
  get: (id: number | null | undefined) => TrackOut | undefined;
  state: CardsState;
  error?: string;
  retry: () => void;
}

/** The cards of a list's tracks not had: said once, over the list, with the way to ask again. */
export function CardsFailed({ cards }: { cards: TrackCards }) {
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

/** The tracks the proposals are about, as every list shows them: their cards, asked in one request. */
export function useTrackCards(rows: readonly TidyProposalOut[] | null | undefined): TrackCards {
  const ids = [...new Set((rows ?? []).flatMap((p) => [
    ...(p.subject_type === 'track' ? [p.subject_id] : []),
    ...(pairOf(p) ? [pairOf(p) as number] : []), // a double's copy that stays, a version's original
  ]))].sort((a, b) => a - b);
  const key = ids.join(',');
  const res = useHubQuery({
    queryKey: qk.tidy.cards(key),
    queryFn: async (signal) => {
      if (!ids.length) return [];
      try {
        return await api.trackCards(ids, AbortSignal.any([signal, AbortSignal.timeout(CARDS_WAIT_MS)]));
      } catch (e) {
        // waited for long enough: the Hub is stuck on them — said, not waited for without end
        if (!signal.aborted && e instanceof DOMException && e.name === 'TimeoutError') throw new Error('Хаб не ответил');
        throw e;
      }
    },
    keep: `tidy:cards:${key}`,
  });
  const map = new Map((res.data ?? []).filter((t) => t.library_track_id != null).map((t) => [t.library_track_id as number, t]));
  return {
    get: (id) => (id == null ? undefined : map.get(id)),
    state: res.data ? 'ready' : res.error ? 'failed' : 'loading',
    error: res.error,
    retry: () => res.reload(),
  };
}

/** Where the subject leads: a track and an album — to their album, an artist — to their page. */
function subjectLink(p: TidyProposalOut): string | null {
  if (p.subject_type === 'release') return albumPath({ ref: '', release_id: p.subject_id });
  if (p.subject_type === 'artist') return artistPath({ ref: '', hub_artist_id: p.show.artist_id ?? p.subject_id });
  return p.show.album_id ? albumPath({ ref: `lib:${p.show.album_id}` }) : null;
}

const WHAT: Record<TidyProposalOut['subject_type'], string> = { track: 'Трек', album: 'Альбом', artist: 'Исполнитель', release: 'Релиз' };

/** The subject as the proposal names it: its picture, what it is and whose; then «было → станет» in the kind's words. */
export function ProposalCard({ p, busy, onDecide, journal, lit, cards }: {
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
        <span className="mt-1 block wrap-anywhere text-[13px] font-semibold">{p.to}</span>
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
  const showWithPreview: TidyProposalOut['show'] & { preview_sim?: number | null } = p.show;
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
      <span className="mt-0.5 block wrap-anywhere text-[13px] font-semibold">{p.to}</span>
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
  ) : p.kind === 'wrong_file' || p.kind === 'censored_audio' || p.kind === 'truncated_audio' ? (
    <span className={cx('block text-[14px] font-semibold', p.kind === 'truncated_audio' ? 'text-warn' : 'text-danger')}>
      {p.kind === 'censored_audio'
        ? 'В аудиофайле обнаружена цензура'
        : p.kind === 'truncated_audio'
          ? 'Похоже, аудиофайл обрезан'
          : showWithPreview.preview_sim == null && /текст|вокал/i.test(p.why ?? '')
            ? 'Вокал в файле не совпадает с текстом песни'
            : 'Файл в библиотеке не похож на запись из каталога'}
    </span>
  ) : p.kind === 'wrong_lyrics' ? (
    <span className="block text-[14px] font-semibold text-warn">
      Текст не совпадает с вокалом в записи
    </span>
  ) : (
    <>
      <span className="line-clamp-2 block break-words text-[14px] text-muted line-through decoration-danger/70">{p.was}</span>
      <span className="line-clamp-2 block break-words text-[15px] font-semibold"><span className="text-dim">→ </span>{p.to}</span>
    </>
  );

  const double = p.kind === 'double';
  const merged = p.show.answer === 'duplicate';
  const done = p.auto ? (p.by === 'ai' ? 'Сделано само · решил ИИ' : 'Сделано само') :
    double || merged || p.kind === 'album_edition' ? 'Объединено' : p.kind === 'version' ? 'Связаны как версии' :
    p.kind === 'wrong_file' ? 'Подтверждено как верная запись' :
    p.kind === 'censored_audio' ? (p.auto ? 'Заменено на версию без цензуры' : 'Оставлено как есть') :
    p.kind === 'truncated_audio' ? 'Оставлено как есть' :
    p.kind === 'wrong_lyrics' ? 'Чужой текст убран' : 'Принято';
  const stateWord = p.state === 'accepted' ? done : p.state === 'rejected' ? (p.show.answer === 'different_song' ? 'Разные песни' : 'Отклонено') :
    p.state === 'reverted' ? (double ? 'Разъединено' : 'Откачено') : journal ? 'Снова на рассмотрении' : '';
  const actions = journal ? (
    p.state !== 'open' && (
      <span className="flex flex-wrap gap-2 max-sm:w-full">
        {p.state === 'accepted' && (
          <Button small variant="outline" disabled={busy} onClick={() => onDecide('revert')} className="max-sm:flex-1">Откатить</Button>
        )}
        <Button small variant="outline" busy={busy} onClick={() => onDecide('review')} className="max-sm:flex-1"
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
  ) : p.kind === 'wrong_file' || p.kind === 'censored_audio' || p.kind === 'truncated_audio' ? (
    <span className="flex flex-wrap gap-2 max-sm:w-full">
      <Button small variant="outline" busy={busy} onClick={() => onDecide('accept')} className="max-sm:flex-1">
        {p.kind === 'wrong_file' ? 'Это та запись' : 'Оставить как есть'}
      </Button>
      <Button small variant="primary" disabled={busy} onClick={() => openFindFile(track ? { ...track, has_file: true } : {
        library_track_id: p.subject_id,
        title: p.show.title_now ?? '',
        artist: p.show.artist ?? '',
        has_file: true,
      })} className="max-sm:flex-1">Найти другой файл</Button>
    </span>
  ) : p.kind === 'wrong_lyrics' ? (
    <span className="flex flex-wrap gap-2 max-sm:w-full">
      <Button small variant="outline" disabled={busy} onClick={() => onDecide('reject')} className="max-sm:flex-1">Оставить текущий</Button>
      <Button small variant="primary" busy={busy} onClick={() => onDecide('accept')} className="max-sm:flex-1">Убрать чужой текст</Button>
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
          <p className="min-w-0 wrap-anywhere text-[13px] text-muted">{p.why}</p>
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
      <ArtistAnswers busy={busy} className="w-full sm:w-auto sm:min-w-0"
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
      <p className={cx('px-3 pt-2 wrap-anywhere text-[12px] font-semibold sm:px-4', tone)}>{text}{more ? <span className="font-normal text-muted"> · {more}</span> : null}</p>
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
    const censorHits = p.kind === 'censored_audio' ? (p.show.hits ?? []) : [];
    const showCensorWave = p.kind === 'censored_audio' && !journal && censorHits.length > 0;
    return (
      <div className={cx('rounded-xl bg-raised/60 pb-2 pt-1 transition', lit && 'bg-ai/10 ring-2 ring-ai', decided && !journal && 'opacity-60')}>
        {row(track, p.show.title_now)}
        <div className="mt-2 px-2 sm:px-3">
          {text && !journal && track ? (
            <LyricsExcerpt p={p} track={track} actions={actions} />
          ) : showCensorWave ? (
            <div className="space-y-3 rounded-xl bg-raised px-3 py-3 sm:px-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="flex min-w-0 items-center gap-2">
                  <span className="text-[14px] font-semibold text-danger">Цензура в аудио</span>
                  <ByMark p={p} />
                </span>
                <span className="text-xs text-dim">Нажмите на красный участок, чтобы послушать</span>
              </div>
              <CensorWaveform
                trackId={p.subject_id}
                fileUid={p.show.file_uid ?? null}
                durationS={track?.duration_s ?? p.show.duration_s ?? null}
                hits={censorHits}
              />
              {actions && <div className="flex justify-end max-sm:w-full">{actions}</div>}
            </div>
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
      {actions && <div className="shrink-0 max-sm:w-full">{actions}</div>}
    </div>
  );
}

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
        <p className="wrap-anywhere text-muted">
          Файл копии{p.show.file ? ` (${p.show.file})` : ''} уйдёт в корзину — его можно вернуть в{' '}
          {p.show.keep_id ? <Link to={`/file/${p.show.keep_id}`} className="underline hover:text-fg">«Файлах трека»</Link> : '«Файлах трека»'}
        </p>
      </div>
    </div>
  );
}

/** The row of a track the Hub has no more, drawn as a list draws a track: the picture, the name, whose — dimmed,
 * nothing to play. */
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
