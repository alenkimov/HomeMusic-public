import { useId, useState } from 'react';
import { api } from '../api/client';
import {
  setLyricsLook,
  setTranslatePrefs,
  useLyricsLook,
  useTranslatePrefs,
  type LyricsTranslators,
} from '../lib/lyrics';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { SeekPreviewStyleSection } from './DockSeekPreview';
import { Icon } from './Icon';
import { setDockLyricEnabled, useDockLyricEnabled } from './SeekLine';
import { cx } from './ui';

const LANG_FALLBACK = [
  { code: 'ru', title: 'Русский' },
  { code: 'en', title: 'English' },
];

function PrefSwitch({
  checked,
  label,
  onChange,
}: {
  checked: boolean;
  label: string;
  onChange: (next: boolean) => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      onClick={() => onChange(!checked)}
      className={cx(
        'relative h-6 w-11 shrink-0 rounded-full transition-colors',
        checked ? 'bg-accent' : 'bg-fg/20',
      )}
    >
      <span
        className={cx(
          'absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]',
          checked ? 'left-[22px]' : 'left-0.5',
        )}
      />
    </button>
  );
}

function DockLyricCard() {
  const enabled = useDockLyricEnabled();
  return (
    <div className="space-y-3 rounded-2xl border border-line/70 bg-surface p-3.5">
      <button
        type="button"
        role="switch"
        aria-checked={enabled}
        onClick={() => setDockLyricEnabled(!enabled)}
        className="flex min-h-11 w-full items-center gap-3 rounded-xl text-left transition-opacity hover:opacity-95"
      >
        <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-fg/[0.06] text-muted">
          <Icon name="lyrics" size={17} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-[15px] font-semibold leading-snug text-fg">Караоке вместо кнопок плеера</span>
          <span className="block text-xs text-muted">
            Полная строка караоке на месте кнопок управления на ПК (когда текст не открыт на экране)
          </span>
        </span>
        <span className={cx('relative h-6 w-10 shrink-0 rounded-full transition-colors', enabled ? 'bg-accent' : 'bg-fg/20')}>
          <span className={cx('absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]', enabled ? 'left-[18px]' : 'left-0.5')} />
        </span>
      </button>
      <div className="group rounded-xl border border-line/50 bg-[#0e0e11] px-3.5 py-2.5">
        <div className="relative flex h-8 items-center justify-center">
          <div
            aria-hidden={enabled}
            className={cx(
              'flex items-center gap-3 transition-opacity duration-150',
              enabled ? 'opacity-0 group-hover:opacity-100 group-focus-within:opacity-100' : 'opacity-100',
            )}
          >
            <Icon name="shuffle" size={13} className="text-muted" />
            <Icon name="prev" size={13} className="text-fg" />
            <span className="grid size-6 place-items-center rounded-full bg-fg text-bg">
              <Icon name="pause" size={11} stroke={2.8} />
            </span>
            <Icon name="next" size={13} className="text-fg" />
            <Icon name="repeat" size={13} className="text-muted" />
          </div>
          <span
            aria-hidden={!enabled}
            className={cx(
              'pointer-events-none absolute inset-0 flex items-center justify-center px-2 text-[13.5px] font-bold tracking-tight transition-opacity duration-150',
              enabled ? 'opacity-100 group-hover:opacity-0 group-focus-within:opacity-0' : 'opacity-0',
            )}
          >
            <span className="truncate">
              <span className="text-fg">Только я гулял в ней, </span>
              <span className="text-fg/35">будто бы в Нью-Йорке</span>
            </span>
          </span>
        </div>
        <div className="mt-1 flex items-center gap-2.5">
          <span className="text-[11px] tabular-nums text-muted">1:24</span>
          <div className="relative h-1.5 flex-1 rounded-full bg-fg/15">
            <div className="h-full w-[42%] rounded-full bg-accent" />
            <span className="absolute left-[42%] top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full bg-fg shadow" />
          </div>
          <span className="text-[11px] tabular-nums text-muted">3:18</span>
        </div>
      </div>
    </div>
  );
}

function LyricsTranslateCard() {
  const prefs = useTranslatePrefs();
  const [skipOpen, setSkipOpen] = useState(false);
  const langSelectId = useId();
  const { data: translators } = useHubQuery<LyricsTranslators>({
    queryKey: qk.system.lyricsTranslators(),
    queryFn: (s) => api.lyricsTranslators(s),
    staleTime: 60_000,
  });

  const langs = translators?.langs ?? LANG_FALLBACK;
  const langName = (code: string) => langs.find((l) => l.code === code)?.title ?? code;
  const skipNames = prefs.skip.filter((c) => c !== prefs.lang).map(langName);
  const skipSummary = skipNames.length
    ? `${skipNames.slice(0, 2).join(', ')}${skipNames.length > 2 ? ` +${skipNames.length - 2}` : ''}`
    : 'Не выбраны';

  return (
    <section className="space-y-2">
      <h2 className="px-1 text-[17px] font-semibold tracking-tight">Перевод песен</h2>
      <div className="divide-y divide-line/60 overflow-hidden rounded-2xl border border-line/70 bg-surface">
        <div className="flex items-center justify-between gap-3 px-4 py-3">
          <div className="min-w-0">
            <div className="text-sm font-semibold text-fg">Переводить иностранные тексты</div>
            <div className="text-xs text-muted">Живой и построчный перевод песен в плеере</div>
          </div>
          <PrefSwitch
            checked={prefs.on}
            label="Переводить иностранные тексты"
            onChange={(on) => setTranslatePrefs({ on })}
          />
        </div>

        {prefs.on && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-sm">
              <label htmlFor={langSelectId} className="text-muted">Язык перевода</label>
              <select
                id={langSelectId}
                className="input !h-9 !w-40 !py-1 text-sm"
                value={prefs.lang}
                onChange={(e) =>
                  setTranslatePrefs({
                    lang: e.target.value,
                    skip: prefs.skip.filter((x) => x !== e.target.value),
                  })
                }
              >
                {langs.map((l) => (
                  <option key={l.code} value={l.code}>{l.title}</option>
                ))}
              </select>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-sm">
              <span className="text-muted">Подача в плеере</span>
              <div className="inline-flex rounded-full bg-fg/10 p-0.5 text-xs">
                {(['below', 'replace'] as const).map((m) => (
                  <button
                    key={m}
                    type="button"
                    aria-pressed={prefs.mode === m}
                    onClick={() => setTranslatePrefs({ mode: m })}
                    className={cx(
                      'min-h-8 rounded-full px-3 py-1 transition-colors',
                      prefs.mode === m ? 'bg-fg font-semibold text-bg' : 'text-muted hover:text-fg',
                    )}
                  >
                    {m === 'below' ? 'Под строкой' : 'Вместо оригинала'}
                  </button>
                ))}
              </div>
            </div>

            <div>
              <button
                type="button"
                aria-expanded={skipOpen}
                onClick={() => setSkipOpen((v) => !v)}
                className="flex min-h-11 w-full items-center justify-between gap-3 px-4 py-2.5 text-left text-sm transition-colors hover:bg-fg/5"
              >
                <span className="text-muted">Не переводить знакомые языки</span>
                <span className="inline-flex shrink-0 items-center gap-1.5 text-xs font-semibold text-fg">
                  <span>{skipSummary}</span>
                  <Icon name="chevron" size={14} className={cx('text-muted transition-transform', skipOpen && 'rotate-90')} />
                </span>
              </button>
              {skipOpen && (
                <div className="space-y-2 px-4 pb-3 pt-1">
                  <div className="flex flex-wrap gap-1.5">
                    {langs
                      .filter((l) => l.code !== prefs.lang)
                      .map((l) => {
                        const on = prefs.skip.includes(l.code);
                        return (
                          <button
                            key={l.code}
                            type="button"
                            aria-pressed={on}
                            onClick={() =>
                              setTranslatePrefs({
                                skip: on ? prefs.skip.filter((x) => x !== l.code) : [...prefs.skip, l.code],
                              })
                            }
                            className={cx(
                              'min-h-8 rounded-full px-3 py-1 text-xs transition-colors',
                              on ? 'bg-accent font-semibold text-on-accent' : 'bg-fg/10 text-muted hover:text-fg',
                            )}
                          >
                            {l.title}
                          </button>
                        );
                      })}
                  </div>
                  <p className="text-[11px] text-dim">Песни на отмеченных языках остаются без автоперевода.</p>
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </section>
  );
}

function LyricsDisplayCard() {
  const look = useLyricsLook();
  return (
    <section className="space-y-2">
      <h2 className="px-1 text-[17px] font-semibold tracking-tight">Отображение текста</h2>
      <div className="divide-y divide-line/60 overflow-hidden rounded-2xl border border-line/70 bg-surface">
        <div className="flex items-center justify-between gap-3 px-4 py-3">
          <div className="min-w-0">
            <div className="text-sm font-semibold text-fg">Размытие соседних строк</div>
            <div className="text-xs text-muted">Фокус на текущей поющейся строке, при прокрутке — резко</div>
          </div>
          <PrefSwitch checked={look.blur} label="Размытие соседних строк" onChange={(blur) => setLyricsLook({ blur })} />
        </div>
        <div className="flex items-center justify-between gap-3 px-4 py-3">
          <div className="min-w-0">
            <div className="text-sm font-semibold text-fg">Фуригана над иероглифами</div>
            <div className="text-xs text-muted">Чтение каной над кандзи в японских песнях</div>
          </div>
          <PrefSwitch checked={look.furigana} label="Фуригана над иероглифами" onChange={(furigana) => setLyricsLook({ furigana })} />
        </div>
        <div className="flex items-center justify-between gap-3 px-4 py-3">
          <div className="min-w-0">
            <div className="text-sm font-semibold text-fg">Произношение латиницей</div>
            <div className="text-xs text-muted">Транскрипция под строками для японских, корейских и китайских песен</div>
          </div>
          <PrefSwitch checked={look.reading} label="Произношение латиницей" onChange={(reading) => setLyricsLook({ reading })} />
        </div>
      </div>
    </section>
  );
}

/** Personal listener preferences for lyrics translation, reading guides, and desktop karaoke preview. */
export function LyricsPrefsCard() {
  return (
    <div className="space-y-6">
      <LyricsTranslateCard />
      <LyricsDisplayCard />
      <section className="space-y-3">
        <h2 className="px-1 text-[17px] font-semibold tracking-tight">Караоке на компьютере</h2>
        <DockLyricCard />
        <SeekPreviewStyleSection />
      </section>
    </div>
  );
}
