import { useId, useState } from 'react';
import { api } from '../api/client';
import { useDesktop } from '../lib/desktop';
import {
  setLyricsLook,
  setTranslatePrefs,
  useLyricsLook,
  useTranslatePrefs,
  type LyricsTranslators,
} from '../lib/lyrics';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { PreviewDisclosureRow } from './AppearanceShowcase';
import { SEEK_PREVIEW_OPTIONS, SeekPreviewStyleSection, useSeekPreviewStyle } from './DockSeekPreview';
import { Icon } from './Icon';
import { setDockLyricEnabled, useDockLyricEnabled } from './SeekLine';
import {
  SettingsControlItem,
  SettingsGroup,
  SettingsIconTile,
  SettingsSwitchItem,
} from './SettingsSections';
import { ChoicePills, cx } from './ui';

const LANG_FALLBACK = [
  { code: 'ru', title: 'Русский' },
  { code: 'en', title: 'English' },
];

function DockLyricPreview({ enabled }: { enabled: boolean }) {
  return (
    <div className="group rounded-xl bg-[#0e0e11] px-3.5 py-2.5">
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
  );
}

function DesktopDockCard({
  openKey,
  onToggleKey,
  onOpenKey,
}: {
  openKey: string | null;
  onToggleKey: (key: string) => void;
  onOpenKey: (key: string) => void;
}) {
  const dockLyric = useDockLyricEnabled();
  const seekStyle = useSeekPreviewStyle();
  const seekLabel = SEEK_PREVIEW_OPTIONS.find((opt) => opt.value === seekStyle)?.label ?? 'Длинная лента';

  return (
    <SettingsGroup title="Панель плеера на компьютере">
      <PreviewDisclosureRow
        icon="lyrics"
        title="Караоке вместо кнопок плеера"
        subtitle="Строка песни на месте кнопок управления, когда текст закрыт"
        open={openKey === 'dock-lyric'}
        onToggleOpen={() => onToggleKey('dock-lyric')}
        switchControl={{
          checked: dockLyric,
          onChange: (next) => {
            setDockLyricEnabled(next);
            if (next) onOpenKey('dock-lyric');
          },
        }}
      >
        <DockLyricPreview enabled={dockLyric} />
      </PreviewDisclosureRow>
      <PreviewDisclosureRow
        icon="wave"
        title="Подсказка текста при перемотке"
        value={seekLabel}
        open={openKey === 'seek-preview'}
        onToggleOpen={() => onToggleKey('seek-preview')}
      >
        <SeekPreviewStyleSection bare />
      </PreviewDisclosureRow>
    </SettingsGroup>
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
    <SettingsGroup title="Перевод песен">
      <SettingsSwitchItem
        icon="lyrics"
        title="Переводить иностранные тексты"
        subtitle="Живой и построчный перевод песен в плеере"
        checked={prefs.on}
        onToggle={() => setTranslatePrefs({ on: !prefs.on })}
      />

      {prefs.on && (
        <>
          <SettingsControlItem
            icon="globe"
            title="Язык перевода"
            control={
              <select
                id={langSelectId}
                aria-label="Язык перевода"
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
            }
          />

          <SettingsControlItem
            icon="lyrics"
            title="Подача в плеере"
            stack
            control={
              <ChoicePills
                wrap
                role="group"
                label="Подача в плеере"
                value={prefs.mode}
                onChange={(mode) => setTranslatePrefs({ mode })}
                options={[
                  { value: 'below', label: 'Под строкой' },
                  { value: 'replace', label: 'Вместо оригинала' },
                ]}
              />
            }
          />

          <li>
            <button
              type="button"
              aria-expanded={skipOpen}
              onClick={() => setSkipOpen((v) => !v)}
              className="flex min-h-13.5 w-full items-center gap-3 px-4 py-2.5 text-left text-sm transition-colors duration-150 hover:bg-fg/[0.04]"
            >
              <SettingsIconTile icon="ban" />
              <span className="min-w-0 flex-1 font-semibold text-fg">Не переводить знакомые языки</span>
              <span className="inline-flex shrink-0 items-center gap-1.5 text-xs font-medium text-muted">
                <span>{skipSummary}</span>
                <Icon name="chevron" size={14} className={cx('text-dim transition-transform', skipOpen && 'rotate-90')} />
              </span>
            </button>
            {skipOpen && (
              <div className="space-y-2 px-4 pb-3.5 pt-1">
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
                            'min-h-8.5 rounded-lg px-3 py-1 text-[13px] transition-colors pointer-coarse:min-h-10',
                            on
                              ? 'bg-accent/16 font-semibold text-accent ring-1 ring-inset ring-accent/45'
                              : 'bg-raised/90 text-muted ring-1 ring-inset ring-line/60 hover:bg-hover hover:text-fg',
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
          </li>
        </>
      )}
    </SettingsGroup>
  );
}

function LyricsDisplayCard({ open, onToggleOpen }: { open: boolean; onToggleOpen: () => void }) {
  const look = useLyricsLook();
  const scriptSummary = look.furigana && look.reading
    ? 'Фуригана и латиница'
    : look.furigana
      ? 'Фуригана'
      : look.reading
        ? 'Латиница'
        : 'Выкл';

  return (
    <SettingsGroup title="Отображение текста">
      <SettingsSwitchItem
        icon="eye"
        title="Размытие соседних строк"
        subtitle="Фокус на текущей поющейся строке, при прокрутке — резко"
        checked={look.blur}
        onToggle={() => setLyricsLook({ blur: !look.blur })}
      />
      <PreviewDisclosureRow
        icon="globe"
        title="Транскрипция азиатских песен"
        value={scriptSummary}
        open={open}
        onToggleOpen={onToggleOpen}
        bodyClassName="p-0"
      >
        <ul className="divide-y divide-line/50">
          <SettingsSwitchItem
            icon="lyrics"
            title="Фуригана над иероглифами"
            subtitle="Чтение каной над кандзи в японских песнях"
            checked={look.furigana}
            onToggle={() => setLyricsLook({ furigana: !look.furigana })}
          />
          <SettingsSwitchItem
            icon="globe"
            title="Произношение латиницей"
            subtitle="Транскрипция под строками для японских, корейских и китайских песен"
            checked={look.reading}
            onToggle={() => setLyricsLook({ reading: !look.reading })}
          />
        </ul>
      </PreviewDisclosureRow>
    </SettingsGroup>
  );
}

/** Personal listener preferences for lyrics translation, reading guides, and desktop karaoke preview. */
export function LyricsPrefsCard() {
  const desktop = useDesktop();
  const [openKey, setOpenKey] = useState<string | null>(null);
  const toggleKey = (key: string) => setOpenKey((prev) => (prev === key ? null : key));

  return (
    <div className="space-y-6">
      <LyricsTranslateCard />
      <LyricsDisplayCard open={openKey === 'script'} onToggleOpen={() => toggleKey('script')} />
      {desktop && (
        <DesktopDockCard
          openKey={openKey}
          onToggleKey={toggleKey}
          onOpenKey={setOpenKey}
        />
      )}
    </div>
  );
}
