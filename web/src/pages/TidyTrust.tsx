import { useState } from 'react';
import { api } from '../api/client';
import type { TidyLevel, TidyTrustOut } from '../api/types';
import { Button, ChoicePills, ErrorState, PageHeader, SectionCard } from '../components/ui';
import { SettingsCardsSkeleton, cascadeProps, useCascadeOnce } from '../components/Skeletons';
import { useHubQuery } from '../lib/query';
import { queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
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
  album_attachments: 'Deluxe, синглы и EP присоединяются к основному альбому, а ремиксы и Sped Up — к своей песне',
};

const RECOMMENDED_LEVELS: Record<string, TidyLevel> = {
  titles: 'auto',
  cyrillic: 'auto',
  lyrics: 'auto',
  versions: 'auto',
  doubles: 'ask',
  artists: 'ask',
  censored_audio: 'ask',
  broken_files: 'ask',
  album_attachments: 'ask',
};

/** «Доверие» of «Наведение порядка»: by area, whether what the Hub is sure of is done by itself («Сам»: a rule, or
 * the AI sure of it; the rest is asked), everything is asked («Спросить»), or the area is not looked for («Не
 * трогать»). An admin changes it; the others see it. */
export function TidyTrustPage() {
  const res = useHubQuery({ queryKey: qk.tidy.trust(), queryFn: (s) => api.tidyTrust(s) });
  const [saved, setSaved] = useState<TidyTrustOut | null>(null);
  const [saving, setSaving] = useState(false);
  const trust = saved ?? res.data ?? null;
  const cascade = useCascadeOnce(Boolean(trust?.areas.length));

  const save = async (levels: Record<string, TidyLevel>) => {
    setSaving(true);
    const next = await attempt(() => api.tidySetTrust({ levels }));
    setSaving(false);
    if (next) {
      setSaved(next);
      queryClient.setQueryData(qk.tidy.trust(), next);
    }
  };
  const levelsOf = (t: TidyTrustOut) => Object.fromEntries(t.areas.map((a) => [a.id, a.level]));
  const currentLevels = trust ? levelsOf(trust) : {};
  const isRecommended = Boolean(
    trust?.areas.length &&
      trust.areas.every((a) => RECOMMENDED_LEVELS[a.id] == null || a.level === RECOMMENDED_LEVELS[a.id]),
  );

  return (
    <div className="pb-10">
      <PageHeader title="Доверие" back="/tidy" sub="Наведение порядка" />
      {!trust ? (
        res.error ? <ErrorState text={res.error} onRetry={() => res.reload()} /> : <SettingsCardsSkeleton cards={4} className="px-4 pt-3 lg:px-6" />
      ) : (
        <div className="space-y-4 px-4 pt-2 lg:px-6">
          <p className="text-[14px] leading-relaxed text-muted">
            «Сам» — правило делает то, в чём уверено, ИИ решает спорное, а вас спрашивают, только если сомневается и ИИ.
            Всё сделанное — в журнале и откатывается.{!trust.can_edit && ' Менять доверие может администратор.'}
          </p>
          {trust.can_edit && (
            <div className="flex flex-wrap items-center gap-2">
              {isRecommended ? (
                <span className="inline-flex items-center gap-1.5 rounded-xl bg-raised/70 px-3 py-1.5 text-xs font-medium text-muted ring-1 ring-inset ring-line/50">
                  <span className="text-accent">✓</span>
                  Выбран рекомендуемый баланс
                </span>
              ) : (
                <Button
                  variant="secondary"
                  small
                  busy={saving}
                  onClick={() => void save({ ...currentLevels, ...RECOMMENDED_LEVELS })}
                >
                  Рекомендуемый баланс
                </Button>
              )}
            </div>
          )}
          <SectionCard flush>
            <ul className="divide-y divide-line/50">
              {trust.areas.map((a, i) => {
                const cp = cascadeProps(i, cascade);
                return (
                  <li key={a.id} style={cp.style} className={`flex flex-wrap items-center gap-3 px-4 py-3 ${cp.className}`}>
                    <span className="min-w-0 flex-1 basis-56">
                      <span className="block text-[15px] font-semibold">{a.title}</span>
                      {ABOUT[a.id] && <span className="block text-[13px] text-dim">{ABOUT[a.id]}</span>}
                    </span>
                    <ChoicePills<TidyLevel>
                      label={a.title}
                      value={a.level}
                      options={LEVELS.map((l) => ({ ...l, disabled: saving || !trust.can_edit }))}
                      onChange={(level) => { if (trust.can_edit && !saving && level !== a.level) void save({ ...currentLevels, [a.id]: level }); }}
                    />
                  </li>
                );
              })}
            </ul>
          </SectionCard>
        </div>
      )}
    </div>
  );
}
