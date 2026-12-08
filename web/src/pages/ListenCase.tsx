import type { ReactNode } from 'react';
import type { TidyProposalOut, TrackOut } from '../api/types';
import { listenTrack } from '../components/catalog';
import { Icon } from '../components/Icon';
import { Button, Cover, cx } from '../components/ui';
import { pause, listenFrom, useListen } from '../lib/listen';
import { fmtWhen } from '../lib/format';
import { filePickerTarget, openFindFile } from '../lib/findFile';

export function ReplaceComparedFile({ track, busy }: { track?: TrackOut; busy: boolean }) {
  const target = track && filePickerTarget(track);
  if (!target) return null;
  return (
    <Button small variant="outline" disabled={busy} className="whitespace-nowrap"
      aria-label={`Заменить файл — ${target.title}`}
      onClick={() => openFindFile({ ...target, has_file: true })}>Заменить файл</Button>
  );
}

/** «Послушайте»: two tracks that sound alike but not surely the same (a remaster, another master, a radio edit) —
 * the numbers cannot tell, the ears can. A and B side by side, each played from where the other one is: going from A
 * to B and back, the difference is heard at once. «Одна запись» joins them as a double is (the better file plays);
 * «Разные» is remembered. Decided (or in «Журнал»), the card is the two and the answer. */
export function ListenCard({ p, track, pair, busy, onDecide, journal, lit, actions }: {
  p: TidyProposalOut; track?: TrackOut; pair?: TrackOut; busy: boolean; journal?: boolean; lit?: boolean;
  onDecide: (what: 'accept' | 'reject') => void;
  /** the answers of a decided card, as every card of the list has them */
  actions: ReactNode;
}) {
  const decided = p.state !== 'open';
  const playing = useListen((s) => (s.phase === 'playing' || s.phase === 'loading' || s.phase === 'resolving' ? s.track?.ref ?? null : null));
  const position = useListen((s) => s.position);
  const sides: { name: 'A' | 'B'; t?: TrackOut; title?: string | null; file?: string | null; album?: string | null }[] = [
    { name: 'A', t: track, title: p.show.title || p.show.title_now, file: p.show.file, album: p.show.album },
    { name: 'B', t: pair, title: p.show.keep_title || p.show.title_now, file: p.show.keep_file, album: p.show.keep_album },
  ];
  const refs = new Set(sides.map((x) => x.t?.ref).filter(Boolean));
  const play = (t: TrackOut | undefined) => {
    if (!t) return;
    if (playing === t.ref) return pause();
    // from where the other one is: the same place of the song, heard in the other recording
    listenFrom(listenTrack(t), playing && refs.has(playing) ? position : 0);
  };

  return (
    <article aria-label="Послушайте: одна запись или разные"
      className={cx('rounded-2xl bg-raised/60 p-4 transition sm:p-5', lit && 'bg-ai/10 ring-2 ring-ai', decided && !journal && 'opacity-60')}>
      <h3 className="flex items-center gap-2 text-base font-semibold">
        <Icon name="headphones" size={17} className="shrink-0 text-info" />
        {decided ? 'Сравнение файлов' : 'Это одна запись?'}
      </h3>
      {p.why && <p className="mt-1 wrap-anywhere text-sm text-muted">{p.why}</p>}

      <div className="mt-3 grid gap-2 sm:grid-cols-2">
        {sides.map((x) => {
          const on = !!x.t && playing === x.t.ref;
          return (
            <div key={x.name} className="flex min-w-0 flex-wrap items-center gap-3 rounded-xl bg-raised px-3 py-3">
              <button type="button" disabled={!x.t} onClick={() => play(x.t)} aria-label={on ? `Пауза ${x.name}` : `Слушать ${x.name}`}
                className={cx('flex h-11 w-11 shrink-0 items-center justify-center rounded-full disabled:opacity-40',
                  on ? 'bg-accent text-bg' : 'border border-line text-fg hover:bg-fg/10')}>
                <Icon name={on ? 'pause' : 'play'} size={18} />
              </button>
              <Cover src={x.t?.cover_small_url ?? x.t?.cover_url} size={44} />
              <span className="min-w-0 flex-1 basis-28">
                <span className={cx('block text-[12px] font-bold', on ? 'text-accent' : 'text-muted')}>{x.name}</span>
                <span className="block wrap-anywhere text-[15px] font-semibold">{x.title ?? x.t?.title}</span>
                <span className="block truncate text-[13px] text-muted">
                  {[x.t?.artist, x.album ? `«${x.album}»` : null, x.file].filter(Boolean).join(' · ')}
                </span>
              </span>
              {!decided && !journal && <ReplaceComparedFile track={x.t} busy={busy} />}
            </div>
          );
        })}
      </div>

      {decided || journal ? (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <span className="min-w-0 flex-1 text-[12px] text-dim">
            {[p.state === 'accepted' ? 'Одна запись — объединено' : p.state === 'rejected' ? 'Разные' : p.state === 'reverted' ? 'Разъединено' : '',
              p.decided_by, p.decided_at ? fmtWhen(p.decided_at) : null].filter(Boolean).join(' · ')}
          </span>
          {actions && <div className="shrink-0 max-sm:w-full">{actions}</div>}
        </div>
      ) : (
        <>
          <p className="mt-3 text-[13px] text-muted">Если один файл попал не к тому треку, замените его на нужной карточке.</p>
          <div className="mt-2 flex flex-wrap justify-end gap-2">
            <Button small variant="outline" disabled={busy} onClick={() => onDecide('reject')} className="max-sm:flex-1">Разные записи</Button>
            <Button small variant="outline" busy={busy} onClick={() => onDecide('accept')} className="whitespace-nowrap max-sm:flex-1">Объединить дубли</Button>
          </div>
        </>
      )}
    </article>
  );
}
