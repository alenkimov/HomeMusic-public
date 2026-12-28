import { useCallback, useEffect, useRef, useState, type MouseEvent as ReactMouseEvent } from 'react';
import { APP_ICONS, resolveIconSelection } from '../lib/appIcon';
import { PRESET_ACCENTS, normalizeHex, putAppearance, type PresetAccent } from '../lib/appearance';
import { buildAnimatedBuiltinPath, useBeatLevels } from '../lib/beatIcon';
import { Link } from '../lib/router';
import { useSession } from '../lib/session';
import { toastError } from '../lib/ui';
import { accentHex, CustomAccentDialog, useAccentActions } from './Accent';
import { AppLogoMark, CustomIconDialog } from './AppLogo';
import { FloatingPanel, placeFloatingPanel, type FloatingPos } from './FloatingPanel';
import { Icon } from './Icon';
import { cx } from './ui';

export function LogoAppearanceMenu({ nativeWin }: { nativeWin: boolean }) {
  const { me } = useSession();
  const { appearance, busy: accentBusy, saveCustomAccent, removeCustomAccent } = useAccentActions(me.id);
  const resolvedIcon = resolveIconSelection(appearance.icon, appearance.custom_icons);
  const beat = useBeatLevels(!resolvedIcon.custom);
  const animatedPath =
    !resolvedIcon.custom && (beat.bass > 0.005 || beat.mid > 0.005)
      ? buildAnimatedBuiltinPath(resolvedIcon.builtin, beat.bass, beat.mid)
      : undefined;
  const anchorRef = useRef<HTMLSpanElement>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [menuPos, setMenuPos] = useState<FloatingPos | null>(null);
  const [iconDialogOpen, setIconDialogOpen] = useState(false);
  const [iconSession, setIconSession] = useState(0);
  const [colorDialogOpen, setColorDialogOpen] = useState(false);
  const [colorSession, setColorSession] = useState(0);

  const closeMenu = useCallback(() => setMenuOpen(false), []);

  useEffect(() => {
    const openIcon = (e: Event) => {
      e.preventDefault();
      setMenuOpen(false);
      setColorDialogOpen(false);
      setIconSession((n) => n + 1);
      setIconDialogOpen(true);
    };
    const openAccent = (e: Event) => {
      e.preventDefault();
      setMenuOpen(false);
      setIconDialogOpen(false);
      setColorSession((n) => n + 1);
      setColorDialogOpen(true);
    };
    window.addEventListener('hm:open-custom-icon', openIcon);
    window.addEventListener('hm:open-custom-accent', openAccent);
    return () => {
      window.removeEventListener('hm:open-custom-icon', openIcon);
      window.removeEventListener('hm:open-custom-accent', openAccent);
    };
  }, []);

  const openContextMenu = (e: ReactMouseEvent<HTMLAnchorElement>) => {
    e.preventDefault();
    e.stopPropagation();
    const rect = anchorRef.current?.getBoundingClientRect() ?? e.currentTarget.getBoundingClientRect();
    setMenuPos(placeFloatingPanel(rect, 292, 320, 'left'));
    setMenuOpen(true);
  };

  return (
    <>
      <span ref={anchorRef} className="inline-flex">
        <Link
          to="/more?section=appearance"
          aria-label="Оформление HomeMusic"
          title="Оформление · ПКМ — быстрое меню"
          onClick={closeMenu}
          onContextMenu={openContextMenu}
          className="flex h-9 items-center gap-2 rounded-full px-1.5 text-fg transition-opacity hover:opacity-90"
        >
          <AppLogoMark size={26} customPath={animatedPath} />
          {!nativeWin && <span className="hidden text-[15px] font-bold tracking-tight xl:inline">HomeMusic</span>}
        </Link>
      </span>

      <FloatingPanel
        open={menuOpen}
        at={menuPos}
        onClose={closeMenu}
        anchorRef={anchorRef}
        label="Оформление приложения"
        className="w-[292px]"
      >
        <div role="dialog" aria-label="Иконка и цвет оформления" data-no-media-menu className="p-3">
          <div className="mb-2 text-xs font-semibold text-muted">Иконка приложения</div>
          <div className="grid grid-cols-5 gap-1.5">
            {APP_ICONS.map((item) => {
              const active = appearance.icon === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  title={item.label}
                  aria-label={item.label}
                  aria-pressed={active}
                  onClick={() => void putAppearance({ icon: item.id }, me.id).catch(toastError)}
                  className={cx(
                    'flex h-11 items-center justify-center rounded-xl border transition-colors',
                    active ? 'border-accent bg-accent/12' : 'border-line/70 bg-surface hover:bg-fg/[0.06]',
                  )}
                >
                  <AppLogoMark iconId={item.id} size={22} />
                </button>
              );
            })}

            {appearance.custom_icons.map((custom) => {
              const value = `custom:${custom.id}`;
              const active = appearance.icon === value;
              return (
                <button
                  key={custom.id}
                  type="button"
                  title={custom.label}
                  aria-label={custom.label}
                  aria-pressed={active}
                  onClick={() => void putAppearance({ icon: value }, me.id).catch(toastError)}
                  className={cx(
                    'flex h-11 items-center justify-center rounded-xl border transition-colors',
                    active ? 'border-accent bg-accent/12' : 'border-line/70 bg-surface hover:bg-fg/[0.06]',
                  )}
                >
                  <AppLogoMark customIcon={custom} size={22} />
                </button>
              );
            })}

            <button
              type="button"
              title="Загрузить свою иконку…"
              aria-label="Своя иконка"
              onClick={() => {
                setMenuOpen(false);
                setIconSession((n) => n + 1);
                setIconDialogOpen(true);
              }}
              className="flex h-11 items-center justify-center rounded-xl border border-dashed border-fg/25 text-muted transition-colors hover:border-fg/60 hover:bg-fg/[0.06] hover:text-fg"
            >
              <Icon name="plus" size={16} />
            </button>
          </div>

          <hr aria-hidden="true" className="my-2.5 border-line/70" />

          <div className="mb-1.5 text-xs font-semibold text-muted">Цвет оформления</div>
          <div className="flex flex-wrap items-center gap-1">
            {(Object.keys(PRESET_ACCENTS) as PresetAccent[]).map((name) => {
              const [label, hex] = PRESET_ACCENTS[name];
              const active = appearance.accent === name;
              return (
                <button
                  key={name}
                  type="button"
                  title={label}
                  aria-label={label}
                  aria-pressed={active}
                  onClick={() => void putAppearance({ accent: name }, me.id).catch(toastError)}
                  className="grid size-9 place-items-center rounded-full"
                >
                  <span
                    className="size-5 rounded-full"
                    style={{
                      backgroundColor: hex,
                      outline: active ? '2px solid currentColor' : '',
                      outlineOffset: 3,
                    }}
                  />
                </button>
              );
            })}

            {appearance.custom_accents.map((hex) => {
              const active = normalizeHex(appearance.accent) === hex;
              return (
                <button
                  key={hex}
                  type="button"
                  title={hex.toUpperCase()}
                  aria-label={`Свой цвет ${hex}`}
                  aria-pressed={active}
                  onClick={() => void putAppearance({ accent: hex }, me.id).catch(toastError)}
                  className="grid size-9 place-items-center rounded-full"
                >
                  <span
                    className="size-5 rounded-full"
                    style={{
                      backgroundColor: hex,
                      outline: active ? '2px solid currentColor' : '',
                      outlineOffset: 3,
                    }}
                  />
                </button>
              );
            })}

            <button
              type="button"
              title="Добавить свой цвет…"
              aria-label="Добавить свой цвет"
              onClick={() => {
                setMenuOpen(false);
                setColorSession((n) => n + 1);
                setColorDialogOpen(true);
              }}
              className="grid size-9 place-items-center rounded-full"
            >
              <span className="grid size-5 place-items-center rounded-full border border-dashed border-fg/35 text-muted transition-colors hover:border-fg hover:text-fg">
                <Icon name="plus" size={12} />
              </span>
            </button>
          </div>

          <hr aria-hidden="true" className="my-2.5 border-line/70" />

          <Link
            to="/more?section=appearance"
            onClick={closeMenu}
            className="flex min-h-11 items-center gap-2 rounded-lg px-2 py-1.5 text-xs font-medium text-muted transition-colors hover:bg-fg/[0.08] hover:text-fg"
          >
            <Icon name="sparkle" size={15} className="shrink-0" />
            <span>Все настройки оформления →</span>
          </Link>
        </div>
      </FloatingPanel>

      <CustomIconDialog
        open={iconDialogOpen}
        sessionKey={iconSession}
        onClose={() => setIconDialogOpen(false)}
        onUploaded={() => setIconDialogOpen(false)}
        uid={me.id}
      />

      <CustomAccentDialog
        open={colorDialogOpen}
        sessionKey={colorSession}
        onClose={() => setColorDialogOpen(false)}
        initialHex={accentHex(appearance.accent)}
        customAccents={appearance.custom_accents}
        busy={accentBusy}
        onSave={async (hex) => {
          if (await saveCustomAccent(hex)) setColorDialogOpen(false);
        }}
        onRemove={async (hex) => {
          if (await removeCustomAccent(hex)) setColorDialogOpen(false);
        }}
      />
    </>
  );
}
