import { useEffect, useState, type CSSProperties } from 'react';
import { resolveIconSelection } from '../lib/appIcon';
import { useAppearance } from '../lib/appearance';
import { buildAnimatedBuiltinPath, setBeatIconEnabled, useBeatIconEnabled, useBeatLevels } from '../lib/beatIcon';
import { setPillWaveEnabled, usePillWaveEnabled } from '../lib/pillWave';
import { AccentPicker } from './Accent';
import { AppIconPicker, AppLogoMark } from './AppLogo';
import { FilterBarStyleSection } from './AppearanceFilterBarCard';
import { ListRailStyleSection } from './AppearanceListRailCard';
import { QueueSwipeStyleSection } from './AppearanceQueueSwipeCard';
import { SeekPreviewStyleSection } from './DockSeekPreview';
import { setForYouStyle, useForYouStyle, type ForYouStyle } from './ForYouTiles';
import { Icon, type IconName } from './Icon';
import {
  setPlayerCardStyle,
  setPlayerCardUnified,
  usePlayerCardStyle,
  usePlayerCardUnified,
  type PlayerCardStyle,
} from './PlayerDetails';
import { setDockLyricEnabled, useDockLyricEnabled } from './SeekLine';
import { cx } from './ui';

const DEMO_BPM_HZ = 118 / 60;
const PLAYER_CARD_OPTIONS: ReadonlyArray<{ value: PlayerCardStyle; label: string; subtitle: string }> = [
  { value: 'solid', label: 'Глухой', subtitle: 'Плотная матовая карточка без просвечивания' },
  { value: 'liquid', label: 'iOS Liquid Glass', subtitle: 'Светлое преломляющее стекло поверх свечения обложки' },
  { value: 'smoked', label: 'Тёмное стекло', subtitle: 'Глубокое дымчатое стекло с мягким размытием' },
];
const MINI_CARD_SURFACE: Record<PlayerCardStyle, string> = {
  solid: 'bg-[#242427]',
  liquid: 'hm-player-card-liquid',
  smoked: 'hm-player-card-smoked',
};
const FOR_YOU_OPTIONS: ReadonlyArray<{ value: ForYouStyle; label: string }> = [
  { value: 'cards', label: 'Плитки со значками' },
  { value: 'sleeves', label: 'Графические обложки' },
];
const PILL_WAVE_KEYFRAMES = `@keyframes hm-showcase-pill-wave{0%,100%{transform:translate3d(0,0,0) rotate(0deg)}25%{transform:translate3d(0,-3px,0) rotate(-1.6deg)}75%{transform:translate3d(0,3px,0) rotate(1.6deg)}}`;
const STAGE_BACKDROP: CSSProperties = {
  backgroundImage: [
    'radial-gradient(circle at 20% 22%, color-mix(in oklab, var(--color-accent) 78%, transparent) 0%, transparent 56%)',
    'radial-gradient(circle at 84% 24%, rgb(236 72 153 / 0.62) 0%, transparent 52%)',
    'radial-gradient(circle at 68% 86%, rgb(245 158 11 / 0.56) 0%, transparent 55%)',
    'radial-gradient(circle at 18% 84%, rgb(99 102 241 / 0.62) 0%, transparent 56%)',
  ].join(', '),
};

function useShowcaseBeat(enabled: boolean): { bass: number; mid: number; live: boolean } {
  const real = useBeatLevels(enabled);
  const [sim, setSim] = useState({ bass: 0, mid: 0 });
  const simulate = enabled && !real.active;

  useEffect(() => {
    if (!simulate || typeof requestAnimationFrame !== 'function') return;
    let rafId = 0;
    const tick = (nowMs: number) => {
      const beats = (nowMs / 1000) * DEMO_BPM_HZ;
      const kickPhase = beats % 1;
      const snarePhase = (beats + 0.5) % 1;
      const bass = Math.exp(-kickPhase * 6.5);
      const mid = Math.min(1, 0.72 * Math.exp(-snarePhase * 7.0) + 0.25 * Math.exp(-kickPhase * 9.0));
      setSim({ bass, mid });
      rafId = requestAnimationFrame(tick);
    };
    rafId = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(rafId);
  }, [simulate]);

  if (!enabled) return { bass: 0, mid: 0, live: false };
  if (real.active) return { bass: real.bass, mid: real.mid, live: true };
  return { bass: sim.bass, mid: sim.mid, live: false };
}

function SwitchHeader({ icon, title, subtitle, checked, onToggle }: {
  icon: IconName;
  title: string;
  subtitle: string;
  checked: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      onClick={onToggle}
      className="flex min-h-11 w-full items-center gap-3 rounded-xl text-left transition-opacity hover:opacity-95"
    >
      <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-fg/[0.06] text-muted">
        <Icon name={icon} size={17} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block text-[15px] font-semibold leading-snug text-fg">{title}</span>
        <span className="block text-xs text-muted">{subtitle}</span>
      </span>
      <span className={cx('relative h-6 w-10 shrink-0 rounded-full transition-colors', checked ? 'bg-accent' : 'bg-fg/20')}>
        <span className={cx('absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]', checked ? 'left-[18px]' : 'left-0.5')} />
      </span>
    </button>
  );
}

function CheckBadge({ active }: { active: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={cx(
        'grid size-5 shrink-0 place-items-center rounded-full border transition-colors',
        active ? 'border-accent bg-accent text-on-accent' : 'border-fg/25 bg-transparent text-transparent',
      )}
    >
      <Icon name="check" size={12} stroke={3} />
    </span>
  );
}

function BeatIconCard({ meId }: { meId: number }) {
  const appearance = useAppearance(meId);
  const resolved = resolveIconSelection(appearance.icon, appearance.custom_icons);
  const beatIcon = useBeatIconEnabled();
  const beat = useShowcaseBeat(beatIcon);
  const animatedPath =
    beatIcon && !resolved.custom ? buildAnimatedBuiltinPath(resolved.builtin, beat.bass, beat.mid) : undefined;
  const customPulse: CSSProperties | undefined =
    beatIcon && resolved.custom ? { transform: `scale(${(1 + beat.bass * 0.14).toFixed(3)})` } : undefined;

  return (
    <div className="space-y-3 rounded-2xl border border-line/70 bg-surface p-3.5">
      <SwitchHeader
        icon="wave"
        title="Живая иконка под бит"
        subtitle="Движение иконки в шапке и трее Windows в такт музыке"
        checked={beatIcon}
        onToggle={() => setBeatIconEnabled(!beatIcon)}
      />
      <div className="grid grid-cols-2 gap-2.5">
        <div className="flex items-center gap-3 rounded-xl border border-line/60 bg-[#101013] px-3 py-2.5">
          <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-white/[0.04]">
            <AppLogoMark size={26} />
          </span>
          <span className="min-w-0">
            <span className="block truncate text-xs font-semibold text-fg">В покое</span>
            <span className="block truncate text-[11px] text-muted">Статично</span>
          </span>
        </div>
        <div
          className={cx(
            'flex items-center gap-3 rounded-xl border bg-[#101013] px-3 py-2.5 transition-colors',
            beatIcon ? 'border-accent/40' : 'border-line/60 opacity-75',
          )}
        >
          <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-white/[0.04]">
            <span style={customPulse} className="inline-flex">
              <AppLogoMark size={26} customPath={animatedPath} />
            </span>
          </span>
          <span className="min-w-0">
            <span className="block truncate text-xs font-semibold text-fg">В такт музыке</span>
            <span className="block truncate text-[11px] text-muted">
              {beatIcon ? (beat.live ? 'играет сейчас' : '118 BPM') : 'выключено'}
            </span>
          </span>
        </div>
      </div>
    </div>
  );
}

function PlayerCardMini({ styleId, unified }: { styleId: PlayerCardStyle; unified: boolean }) {
  const artistRow = (
    <div className="flex items-center gap-1.5">
      <span className="size-3.5 shrink-0 rounded-full bg-accent/80" />
      <span className="truncate text-[11px] font-semibold text-fg">Исполнитель</span>
    </div>
  );
  const tagsRow = (
    <div className="flex items-center gap-1">
      <span className="rounded-full bg-accent/20 px-1.5 py-0.5 text-[9px] font-medium text-accent">Хип-хоп</span>
      <span className="rounded-full bg-white/12 px-1.5 py-0.5 text-[9px] text-fg/85">Соул</span>
    </div>
  );
  const surfaceCls = MINI_CARD_SURFACE[styleId];

  return (
    <div className="relative h-28 w-full overflow-hidden rounded-xl bg-[#101014] p-2">
      <div aria-hidden="true" className="pointer-events-none absolute inset-0" style={STAGE_BACKDROP} />
      <div className="relative z-10 flex h-full flex-col justify-center">
        {unified ? (
          <div className={cx('overflow-hidden rounded-xl [&>*+*]:border-t [&>*+*]:border-white/[0.08]', surfaceCls)}>
            <div className="px-2.5 py-2">{artistRow}</div>
            <div className="px-2.5 py-2">{tagsRow}</div>
          </div>
        ) : (
          <div className="space-y-1.5">
            <div className={cx('rounded-lg px-2.5 py-1.5', surfaceCls)}>{artistRow}</div>
            <div className={cx('rounded-lg px-2.5 py-1.5', surfaceCls)}>{tagsRow}</div>
          </div>
        )}
      </div>
    </div>
  );
}

function PlayerCardStyleSection() {
  const value = usePlayerCardStyle();
  const unified = usePlayerCardUnified();
  return (
    <section className="space-y-2.5">
      <div>
        <h2 className="font-semibold">Фон карточек в плеере</h2>
        <p className="text-xs text-muted">Блоки исполнителей, альбома, файла и тегов под обложкой</p>
      </div>
      <div role="radiogroup" aria-label="Фон карточек в плеере" className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
        {PLAYER_CARD_OPTIONS.map((opt) => {
          const active = value === opt.value;
          return (
            <button
              key={opt.value}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => setPlayerCardStyle(opt.value)}
              className={cx(
                'flex min-h-11 flex-col gap-2 rounded-2xl border bg-surface p-2 text-left transition-colors',
                active ? 'border-accent ring-1 ring-accent/40' : 'border-line/70 hover:border-fg/30',
              )}
            >
              <PlayerCardMini styleId={opt.value} unified={unified} />
              <span className="flex w-full items-start justify-between gap-2 px-1 pb-0.5">
                <span className="min-w-0">
                  <span className="block truncate text-xs font-semibold text-fg">{opt.label}</span>
                  <span className="mt-0.5 block text-[11px] leading-snug text-muted">{opt.subtitle}</span>
                </span>
                <CheckBadge active={active} />
              </span>
            </button>
          );
        })}
      </div>
      <div className="rounded-2xl border border-line/70 bg-surface px-3.5 py-2.5">
        <SwitchHeader
          icon="panelLeft"
          title="Единая панель"
          subtitle="Объединить сведения о файле, теги и прослушивания в один общий блок"
          checked={unified}
          onToggle={() => setPlayerCardUnified(!unified)}
        />
      </div>
    </section>
  );
}

function ForYouStyleSection() {
  const value = useForYouStyle();
  const cardRows = [
    { title: 'Моя волна', count: '24 трека', icon: 'wave' as const, badge: 'bg-accent/18 text-accent' },
    { title: 'Новинки', count: '12 треков', icon: 'sparkle' as const, badge: 'bg-[#4da3ff]/18 text-[#7dbbff]' },
  ];
  return (
    <section className="space-y-2.5">
      <div>
        <h2 className="font-semibold">Раздел «Для вас»</h2>
        <p className="text-xs text-muted">Плитки со значками или графические обложки на главной</p>
      </div>
      <div role="radiogroup" aria-label="Оформление раздела «Для вас»" className="grid grid-cols-2 gap-2.5">
        {FOR_YOU_OPTIONS.map((opt) => {
          const active = value === opt.value;
          return (
            <button
              key={opt.value}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => setForYouStyle(opt.value)}
              className={cx(
                'flex min-h-11 flex-col gap-2 rounded-2xl border bg-surface p-2 text-left transition-colors',
                active ? 'border-accent ring-1 ring-accent/40' : 'border-line/70 hover:border-fg/30',
              )}
            >
              {opt.value === 'cards' ? (
                <div className="flex h-28 w-full flex-col justify-center gap-1.5 rounded-xl bg-[#0e0e11] p-2">
                  {cardRows.map((row) => (
                    <div key={row.title} className="flex items-center gap-2 rounded-lg bg-raised px-2.5 py-2">
                      <span className={cx('grid size-6 shrink-0 place-items-center rounded-full', row.badge)}>
                        <Icon name={row.icon} size={13} />
                      </span>
                      <span className="min-w-0">
                        <span className="block truncate text-[11px] font-semibold text-fg">{row.title}</span>
                        <span className="block truncate text-[9px] text-muted">{row.count}</span>
                      </span>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="grid h-28 w-full grid-cols-2 gap-1.5 rounded-xl bg-[#0e0e11] p-2">
                  <div
                    className="flex flex-col justify-between rounded-lg p-2"
                    style={{ background: 'linear-gradient(135deg, var(--color-accent), color-mix(in oklab, var(--color-accent) 45%, #18181b))' }}
                  >
                    <span className="ml-auto grid size-5 place-items-center rounded-full bg-black/70 text-white">
                      <Icon name="play" size={10} filled />
                    </span>
                    <span className="text-[11px] font-extrabold leading-tight text-[#121214]">Моя волна</span>
                  </div>
                  <div className="flex flex-col justify-between rounded-lg bg-gradient-to-br from-[#98b7cf] to-[#5a7e9e] p-2">
                    <span className="ml-auto grid size-5 place-items-center rounded-full bg-black/70 text-white">
                      <Icon name="play" size={10} filled />
                    </span>
                    <span className="text-[11px] font-extrabold leading-tight text-[#121214]">Новинки</span>
                  </div>
                </div>
              )}
              <span className="flex w-full items-center justify-between gap-2 px-1 pb-0.5">
                <span className="truncate text-xs font-semibold text-fg">{opt.label}</span>
                <CheckBadge active={active} />
              </span>
            </button>
          );
        })}
      </div>
    </section>
  );
}

function DockLyricCard() {
  const enabled = useDockLyricEnabled();
  return (
    <div className="space-y-3 rounded-2xl border border-line/70 bg-surface p-3.5">
      <SwitchHeader
        icon="lyrics"
        title="Караоке вместо кнопок плеера"
        subtitle="Полная строка караоке на месте кнопок управления на ПК (когда текст не открыт на экране)"
        checked={enabled}
        onToggle={() => setDockLyricEnabled(!enabled)}
      />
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

function PillWaveCard() {
  const enabled = usePillWaveEnabled();
  const pills = ['Поиск', 'Теги', 'Рок', 'Инди'];
  return (
    <div className="space-y-3 rounded-2xl border border-line/70 bg-surface p-3.5">
      <style>{PILL_WAVE_KEYFRAMES}</style>
      <SwitchHeader
        icon="sparkle"
        title="Живая лента фильтров"
        subtitle="Лёгкая волна и инерция пилюль тегов при прокрутке на телефоне"
        checked={enabled}
        onToggle={() => setPillWaveEnabled(!enabled)}
      />
      <div className="flex items-center justify-center gap-2 overflow-hidden rounded-xl border border-line/50 bg-[#0e0e11] px-3 py-3.5">
        {pills.map((label, idx) => (
          <span
            key={label}
            style={
              enabled
                ? { animation: 'hm-showcase-pill-wave 1.8s ease-in-out infinite', animationDelay: `${idx * -260}ms` }
                : undefined
            }
            className={cx(
              'rounded-full px-3 py-1 text-xs font-medium transition-transform',
              idx === 0 ? 'bg-accent font-semibold text-on-accent' : 'bg-raised text-fg',
            )}
          >
            {label}
          </span>
        ))}
      </div>
    </div>
  );
}

export function AppearanceShowcase({ meId }: { meId: number }) {
  return (
    <div className="space-y-7">
      <AccentPicker id={meId} />
      <section className="space-y-3">
        <AppIconPicker id={meId} />
        <BeatIconCard meId={meId} />
      </section>
      <PlayerCardStyleSection />
      <ForYouStyleSection />
      <SeekPreviewStyleSection />
      <section className="space-y-3">
        <h2 className="font-semibold">Детали интерфейса</h2>
        <DockLyricCard />
        <FilterBarStyleSection />
        <ListRailStyleSection />
        <QueueSwipeStyleSection />
        <PillWaveCard />
      </section>
    </div>
  );
}
