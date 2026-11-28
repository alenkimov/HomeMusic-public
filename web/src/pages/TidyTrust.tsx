import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { TidyLevel, TidyTrustOut } from '../api/types';
import { ErrorState, PageHeader, Segmented, SkeletonRows } from '../components/ui';
import { useAsync } from '../lib/hooks';
import { attempt } from '../lib/ui';

const LEVELS: { value: TidyLevel; label: string }[] = [
  { value: 'auto', label: 'Сам' },
  { value: 'ask', label: 'Спросить' },
  { value: 'off', label: 'Не трогать' },
];

/** What each area does, in a line under its name. */
const ABOUT: Record<string, string> = {
  titles: '«(Official Video)», «[Lyrics]», номер трека в названии',
  cyrillic: '«Mikhail Krug» → «Михаил Круг»',
  artists: 'одно имя по-разному, один человек под двумя именами',
  doubles: 'одна запись в двух треках: играет лучший файл, без цензуры',
  versions: 'Sped Up, Live, Remix — к оригиналу',
  lyrics: 'ссылки и «подписывайтесь» в тексте, слова под цензурой',
};

/** «Доверие» of «Наведение порядка»: by area, whether what the Hub is sure of is done by itself («Сам»: a rule, or
 * the AI sure of it; the rest is asked), everything is asked («Спросить»), or the area is not looked for («Не
 * трогать»); and the fuse — how much of a kind one look-through may do by itself. An admin changes it; the others see
 * it. */
export function TidyTrustPage() {
  const res = useAsync((s) => api.tidyTrust(s), []);
  const [trust, setTrust] = useState<TidyTrustOut | null>(null);
  const [fuse, setFuse] = useState('');
  useEffect(() => {
    if (res.data) {
      setTrust(res.data);
      setFuse(String(res.data.fuse));
    }
  }, [res.data]);

  const save = async (levels: Record<string, TidyLevel>, nextFuse: number) => {
    const next = await attempt(() => api.tidySetTrust({ levels, fuse: nextFuse }));
    if (next) {
      setTrust(next);
      setFuse(String(next.fuse));
    }
  };
  const levelsOf = (t: TidyTrustOut) => Object.fromEntries(t.areas.map((a) => [a.id, a.level]));

  return (
    <div className="pb-10">
      <PageHeader title="Доверие" back="/tidy" sub="Наведение порядка" />
      {!trust ? (
        res.error ? <ErrorState text={res.error} onRetry={() => res.reload()} /> : <SkeletonRows n={6} />
      ) : (
        <div className="max-w-3xl">
          <p className="px-4 text-[14px] leading-relaxed text-muted lg:px-6">
            «Сам» — правило делает то, в чём уверено, ИИ решает спорное, а вас спрашивают, только если сомневается и ИИ.
            Всё сделанное — в журнале и откатывается.{!trust.can_edit && ' Менять доверие может администратор.'}
          </p>
          <ul className="mx-4 mt-4 overflow-hidden rounded-2xl bg-raised/60 lg:mx-6">
            {trust.areas.map((a) => (
              <li key={a.id} className="flex flex-wrap items-center gap-3 border-line px-4 py-3 [&+&]:border-t">
                <span className="min-w-0 flex-1 basis-56">
                  <span className="block text-[15px] font-semibold">{a.title}</span>
                  {ABOUT[a.id] && <span className="block text-[13px] text-dim">{ABOUT[a.id]}</span>}
                </span>
                <Segmented<TidyLevel> label={a.title} value={a.level} options={LEVELS}
                  onChange={(level) => { if (trust.can_edit && level !== a.level) void save({ ...levelsOf(trust), [a.id]: level }, trust.fuse); }} />
              </li>
            ))}
          </ul>
          <section aria-label="Предохранитель" className="mx-4 mt-4 rounded-2xl bg-raised/60 px-4 py-4 lg:mx-6">
            <h2 className="text-[15px] font-semibold">Предохранитель</h2>
            <label className="mt-2 flex flex-wrap items-center gap-2 text-[14px] text-muted">
              Остановиться и спросить, если за одну проверку больше
              <input type="number" min={1} inputMode="numeric" value={fuse} disabled={!trust.can_edit}
                onChange={(e) => setFuse(e.target.value)}
                onBlur={() => {
                  const n = Number(fuse);
                  if (Number.isInteger(n) && n >= 1 && n !== trust.fuse) void save(levelsOf(trust), n);
                  else setFuse(String(trust.fuse));
                }}
                className="h-10 w-20 rounded-lg border border-line bg-raised px-2 text-fg disabled:opacity-60" />
              изменений одного вида
            </label>
            <p className="mt-2 text-[13px] text-dim">Столько за раз — уже похоже на ошибку правила, а не на беспорядок в библиотеке: остальное подождёт вас. Откаченное само больше не делается.</p>
          </section>
        </div>
      )}
    </div>
  );
}
