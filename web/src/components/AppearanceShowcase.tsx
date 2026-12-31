import { useEffect, useState, type CSSProperties, type ReactNode } from 'react';
import { APP_ICONS, resolveIconSelection } from '../lib/appIcon';
import {
  useAppearance,
  useFilterBarStyle,
  useListRailStyle,
  useQueueSwipeStyle,
} from '../lib/appearance';
import { buildAnimatedBuiltinPath, setBeatIconEnabled, useBeatIconEnabled, useBeatLevels } from '../lib/beatIcon';
import { useDesktop } from '../lib/desktop';
import { isNativeWindows } from '../lib/nativeWindows';
import { setPillWaveEnabled, usePillWaveEnabled } from '../lib/pillWave';
import { Link } from '../lib/router';
import { AccentPicker } from './Accent';
import { AppIconPicker, AppLogoMark } from './AppLogo';
import { FILTER_BAR_OPTIONS, FilterBarStyleSection } from './AppearanceFilterBarCard';
import { LIST_RAIL_OPTIONS, ListRailStyleSection } from './AppearanceListRailCard';
import { QueueSwipeStyleSection, SWIPE_STYLE_OPTIONS } from './AppearanceQueueSwipeCard';
import { setForYouStyle, useForYouStyle, type ForYouStyle } from './ForYouTiles';
import { Icon, type IconName } from './Icon';
import {
  setPlayerCardStyle,
  setPlayerCardUnified,
  usePlayerCardStyle,
  usePlayerCardUnified,
  type PlayerCardStyle,
} from './PlayerDetails';
import { SettingsGroup, SettingsIconTile } from './SettingsSections';
import { SectionCard, Switch, SwitchVisual, cx } from './ui';

const DEMO_BPM_HZ = 118 / 60;
const PLAYER_CARD_OPTIONS: ReadonlyArray<{ value: PlayerCardStyle; label: string; subtitle: string }> = [
  { value: 'solid', label: 'Глухой', subtitle: 'Плотная матовая карточка без просвечивания' },
  { value: 'liquid', label: 'Светлое стекло', subtitle: 'Светлое преломляющее стекло поверх свечения обложки' },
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

/** Compact settings row inside `SettingsGroup` that reveals its live preview or sub-controls on tap without nesting buttons. */
export function PreviewDisclosureRow({
  icon,
  iconNode,
  title,
  subtitle,
  value,
  open,
  onToggleOpen,
  switchControl,
  bodyClassName,
  children,
}: {
  icon?: IconName;
  iconNode?: ReactNode;
  title: string;
  subtitle?: string;
  value?: string;
  open: boolean;
  onToggleOpen: () => void;
  switchControl?: { checked: boolean; label?: string; onChange: (next: boolean) => void };
  bodyClassName?: string;
  children: ReactNode;
}) {
  return (
    <li>
      <div className="flex min-h-13.5 items-center">
        <button
          type="button"
          aria-expanded={open}
          onClick={onToggleOpen}
          className={cx(
            'flex min-h-13.5 min-w-0 flex-1 items-center gap-3 py-2.5 pl-4 text-left text-sm transition-colors duration-150 hover:bg-fg/[0.04] active:bg-fg/[0.08]',
            switchControl ? 'pr-2' : 'pr-4',
          )}
        >
          {iconNode ? (
            <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-fg/[0.05]">{iconNode}</span>
          ) : icon ? (
            <SettingsIconTile icon={icon} />
          ) : null}
          <span className="min-w-0 flex-1">
            <span className="block leading-snug font-semibold text-fg">{title}</span>
            {subtitle && <span className="mt-0.5 block text-xs leading-snug text-muted">{subtitle}</span>}
          </span>
          <span className="inline-flex max-w-[42%] shrink-0 items-center gap-1.5 text-xs font-medium text-muted">
            {value && <span className="truncate text-[13px]">{value}</span>}
            <Icon
              name="chevron"
              size={14}
              className={cx('shrink-0 text-dim transition-transform duration-150', open && 'rotate-90')}
            />
          </span>
        </button>
        {switchControl && (
          <div className="flex shrink-0 items-center pl-1 pr-4">
            <Switch
              checked={switchControl.checked}
              label={switchControl.label ?? title}
              onChange={switchControl.onChange}
            />
          </div>
        )}
      </div>
      {open && (
        <div className={cx('anim-up border-t border-line/40 bg-bg/35', bodyClassName ?? 'p-3.5')}>
          {children}
        </div>
      )}
    </li>
  );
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
      className="flex min-h-13.5 w-full items-center gap-3 px-4 py-2.5 text-left text-sm transition-colors duration-150 hover:bg-fg/[0.04] active:bg-fg/[0.08]"
    >
      <SettingsIconTile icon={icon} />
      <span className="min-w-0 flex-1">
        <span className="block font-semibold text-fg">{title}</span>
        <span className="mt-0.5 block text-xs leading-snug text-muted">{subtitle}</span>
      </span>
      <SwitchVisual checked={checked} />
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

function BeatIconPreview({ meId, enabled }: { meId: number; enabled: boolean }) {
  const appearance = useAppearance(meId);
  const resolved = resolveIconSelection(appearance.icon, appearance.custom_icons);
  const beat = useShowcaseBeat(enabled);
  const animatedPath =
    enabled && !resolved.custom ? buildAnimatedBuiltinPath(resolved.builtin, beat.bass, beat.mid) : undefined;
  const customPulse: CSSProperties | undefined =
    enabled && resolved.custom ? { transform: `scale(${(1 + beat.bass * 0.14).toFixed(3)})` } : undefined;

  return (
    <div className="grid grid-cols-1 gap-2.5 @sm:grid-cols-2">
      <div className="flex items-center gap-3 rounded-xl bg-[#101013] px-3 py-2.5">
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
          'flex items-center gap-3 rounded-xl bg-[#101013] px-3 py-2.5 ring-1 ring-inset transition-colors',
          enabled ? 'ring-accent/40' : 'opacity-75 ring-transparent',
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
            {enabled ? (beat.live ? 'играет сейчас' : '118 BPM') : 'выключено'}
          </span>
        </span>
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

function PlayerCardStyleBody({ value, unified }: { value: PlayerCardStyle; unified: boolean }) {
  return (
    <div className="space-y-3">
      <div role="radiogroup" aria-label="Фон карточек в плеере" className="grid grid-cols-1 gap-2.5 @xl:grid-cols-3">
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
                'flex min-h-11 flex-col gap-2 rounded-xl bg-[#101013] p-2 text-left ring-1 ring-inset transition-colors',
                active ? 'bg-accent/[0.06] ring-accent' : 'ring-line/50 hover:ring-fg/25',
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
      <div className="overflow-hidden rounded-xl border border-line/50 bg-surface">
        <SwitchHeader
          icon="panelLeft"
          title="Единая панель"
          subtitle="Объединить сведения о файле, теги и прослушивания в один общий блок"
          checked={unified}
          onToggle={() => setPlayerCardUnified(!unified)}
        />
      </div>
    </div>
  );
}

function ForYouStyleBody({ value }: { value: ForYouStyle }) {
  const cardRows = [
    { title: 'Моя волна', count: '24 трека', icon: 'wave' as const, badge: 'bg-accent/18 text-accent' },
    { title: 'Новинки', count: '12 треков', icon: 'sparkle' as const, badge: 'bg-[#4da3ff]/18 text-[#7dbbff]' },
  ];
  return (
    <div role="radiogroup" aria-label="Оформление раздела «Для вас»" className="grid grid-cols-1 gap-2.5 @sm:grid-cols-2">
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
              'flex min-h-11 flex-col gap-2 rounded-xl bg-[#101013] p-2 text-left ring-1 ring-inset transition-colors',
              active ? 'bg-accent/[0.06] ring-accent' : 'ring-line/50 hover:ring-fg/25',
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
  );
}

function PillWavePreview({ enabled }: { enabled: boolean }) {
  const pills = ['Поиск', 'Теги', 'Рок', 'Инди'];
  return (
    <>
      <style>{PILL_WAVE_KEYFRAMES}</style>
      <div className="flex flex-wrap items-center justify-center gap-2 overflow-hidden rounded-xl bg-[#0e0e11] px-3 py-3.5">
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
    </>
  );
}

/** Compact appearance settings with tap-to-reveal live previews and platform-aware sections. */
export function AppearanceShowcase({ meId }: { meId: number }) {
  const [openKey, setOpenKey] = useState<string | null>(null);
  const desktop = useDesktop();
  const appearance = useAppearance(meId);
  const beatIcon = useBeatIconEnabled();
  const playerCardStyle = usePlayerCardStyle();
  const playerCardUnified = usePlayerCardUnified();
  const forYouStyle = useForYouStyle();
  const filterBarStyle = useFilterBarStyle();
  const listRailStyle = useListRailStyle();
  const queueSwipeStyle = useQueueSwipeStyle();
  const pillWave = usePillWaveEnabled();

  const toggleKey = (key: string) => setOpenKey((prev) => (prev === key ? null : key));
  const resolvedIcon = resolveIconSelection(appearance.icon, appearance.custom_icons);
  const iconLabel = resolvedIcon.custom
    ? resolvedIcon.custom.label
    : (APP_ICONS.find((item) => item.id === resolvedIcon.builtin)?.label ?? APP_ICONS[0].label);
  const beatSubtitle = isNativeWindows()
    ? 'Движение иконки в шапке и трее в такт музыке'
    : 'Движение иконки приложения в такт музыке';
  const cardLabel = PLAYER_CARD_OPTIONS.find((opt) => opt.value === playerCardStyle)?.label ?? 'Глухой';
  const forYouLabel = FOR_YOU_OPTIONS.find((opt) => opt.value === forYouStyle)?.label ?? 'Плитки со значками';
  const filterBarLabel = FILTER_BAR_OPTIONS.find((opt) => opt.value === filterBarStyle)?.label ?? 'Лента с тегами';
  const listRailLabel = LIST_RAIL_OPTIONS.find((opt) => opt.value === listRailStyle)?.label ?? 'Годы и трек';
  const queueSwipeLabel = SWIPE_STYLE_OPTIONS.find((opt) => opt.value === queueSwipeStyle)?.label ?? 'Полёт в ⏭';

  return (
    <div className="space-y-6">
      <AccentPicker id={meId} />

      <SettingsGroup title="Значок приложения">
        <PreviewDisclosureRow
          iconNode={<AppLogoMark size={20} />}
          title="Иконка приложения"
          value={iconLabel}
          open={openKey === 'icon'}
          onToggleOpen={() => toggleKey('icon')}
        >
          <AppIconPicker id={meId} bare />
        </PreviewDisclosureRow>
        <PreviewDisclosureRow
          icon="wave"
          title="Живая иконка под бит"
          subtitle={beatSubtitle}
          open={openKey === 'beat-icon'}
          onToggleOpen={() => toggleKey('beat-icon')}
          switchControl={{
            checked: beatIcon,
            onChange: (next) => {
              setBeatIconEnabled(next);
              if (next) setOpenKey('beat-icon');
            },
          }}
        >
          <BeatIconPreview meId={meId} enabled={beatIcon} />
        </PreviewDisclosureRow>
      </SettingsGroup>

      <SettingsGroup title="Плеер и главная">
        <PreviewDisclosureRow
          icon="palette"
          title="Фон карточек в плеере"
          value={playerCardUnified ? `${cardLabel} · единая` : cardLabel}
          open={openKey === 'player-card'}
          onToggleOpen={() => toggleKey('player-card')}
        >
          <PlayerCardStyleBody value={playerCardStyle} unified={playerCardUnified} />
        </PreviewDisclosureRow>
        <PreviewDisclosureRow
          icon="sparkle"
          title="Раздел «Для вас»"
          value={forYouLabel}
          open={openKey === 'for-you'}
          onToggleOpen={() => toggleKey('for-you')}
        >
          <ForYouStyleBody value={forYouStyle} />
        </PreviewDisclosureRow>
      </SettingsGroup>

      <SettingsGroup title="Списки треков">
        <PreviewDisclosureRow
          icon="search"
          title="Поиск и теги в списках"
          value={filterBarLabel}
          open={openKey === 'filter-bar'}
          onToggleOpen={() => toggleKey('filter-bar')}
        >
          <FilterBarStyleSection bare />
        </PreviewDisclosureRow>
        <PreviewDisclosureRow
          icon="arrowsUpDown"
          title="Быстрая шкала справа в списках"
          value={listRailLabel}
          open={openKey === 'list-rail'}
          onToggleOpen={() => toggleKey('list-rail')}
        >
          <ListRailStyleSection bare />
        </PreviewDisclosureRow>
      </SettingsGroup>

      {!desktop && (
        <SettingsGroup title="Жесты на телефоне">
          <PreviewDisclosureRow
            icon="queueNext"
            title="Анимация свайпа в очередь"
            value={queueSwipeLabel}
            open={openKey === 'queue-swipe'}
            onToggleOpen={() => toggleKey('queue-swipe')}
          >
            <QueueSwipeStyleSection bare />
          </PreviewDisclosureRow>
          <PreviewDisclosureRow
            icon="sparkle"
            title="Живая лента фильтров"
            subtitle="Волна и инерция тегов при прокрутке"
            open={openKey === 'pill-wave'}
            onToggleOpen={() => toggleKey('pill-wave')}
            switchControl={{
              checked: pillWave,
              onChange: (next) => {
                setPillWaveEnabled(next);
                if (next) setOpenKey('pill-wave');
              },
            }}
          >
            <PillWavePreview enabled={pillWave} />
          </PreviewDisclosureRow>
        </SettingsGroup>
      )}

      {desktop && (
        <SectionCard flush>
          <Link
            to="/settings?tab=lyrics"
            className="flex min-h-12 items-center justify-between gap-3 px-4 py-3 text-sm transition-colors hover:bg-fg/[0.04]"
          >
            <span className="flex min-w-0 items-center gap-2.5">
              <Icon name="lyrics" size={17} className="shrink-0 text-muted" />
              <span className="truncate text-muted">Караоке в панели и лента при перемотке</span>
            </span>
            <span className="shrink-0 text-xs font-semibold text-accent">Тексты и караоке →</span>
          </Link>
        </SectionCard>
      )}
    </div>
  );
}
