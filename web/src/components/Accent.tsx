import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { HexColorInput, HexColorPicker } from 'react-colorful';
import {
  MAX_CUSTOM_ACCENTS,
  PRESET_ACCENTS,
  contrastOnAccent,
  dedupeCustomAccents,
  normalizeHex,
  putAppearance,
  resolveAccentHex,
  useAppearance,
  type PresetAccent,
} from '../lib/appearance';
import { toastError } from '../lib/ui';
import { Icon } from './Icon';
import { Button, IconButton, SectionCard, cx } from './ui';

export type Accent = PresetAccent | (string & {});

export function accentHex(accent: string): string {
  return resolveAccentHex(accent);
}

export function useAccent(id?: number): string {
  const appearance = useAppearance(id);
  const accent = appearance.accent;
  useLayoutEffect(() => {
    const root = document.documentElement;
    const hex = accentHex(accent);
    root.style.setProperty('--color-accent', hex);
    root.style.setProperty('--color-accent-strong', hex);
    root.style.setProperty('--color-on-accent', contrastOnAccent(hex));
  }, [accent]);
  return accent;
}

function CustomAccentBody({
  initialHex,
  customAccents,
  busy,
  onCancel,
  onSave,
  onRemove,
}: {
  initialHex: string;
  customAccents: readonly string[];
  busy: boolean;
  onCancel: () => void;
  onSave: (hex: string) => Promise<void>;
  onRemove: (hex: string) => Promise<void>;
}) {
  const [draft, setDraft] = useState(initialHex);
  const validHex = normalizeHex(draft);
  const previewHex = validHex ?? initialHex;
  const previewOnAccent = contrastOnAccent(previewHex);
  const isSavedCustom = validHex !== null && customAccents.includes(validHex);

  return (
    <div className="space-y-4">
      <div className="w-full [&_.react-colorful]:!h-48 [&_.react-colorful]:!w-full [&_.react-colorful__hue]:!h-5 [&_.react-colorful__hue]:!rounded-b-xl [&_.react-colorful__pointer]:!size-5 [&_.react-colorful__saturation]:!rounded-t-xl">
        <HexColorPicker color={previewHex} onChange={setDraft} />
      </div>

      <div className="flex items-center gap-3">
        <span
          aria-hidden="true"
          className="size-10 shrink-0 rounded-xl border border-white/15"
          style={{ backgroundColor: previewHex }}
        />
        <label className="min-w-0 flex-1">
          <span className="sr-only">HEX-код цвета</span>
          <HexColorInput
            color={draft}
            onChange={setDraft}
            prefixed
            aria-label="HEX-код цвета"
            className="input font-mono text-sm uppercase"
          />
        </label>
      </div>

      <div className="flex items-center justify-between gap-3 rounded-xl border border-line/70 bg-bg/60 px-3 py-2.5">
        <span className="text-xs text-muted">Предпросмотр кнопки</span>
        <span
          className="inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-sm font-semibold"
          style={{ backgroundColor: previewHex, color: previewOnAccent }}
        >
          <Icon name="play" size={14} filled />
          Слушать
        </span>
      </div>

      {customAccents.length > 0 && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-1.5">
            {customAccents.map((hex) => {
              const selected = validHex === hex;
              return (
                <button
                  key={hex}
                  type="button"
                  aria-label={`Выбрать цвет ${hex}`}
                  title={hex.toUpperCase()}
                  onClick={() => setDraft(hex)}
                  className="grid size-8 place-items-center rounded-full"
                >
                  <span
                    className="size-5 rounded-full"
                    style={{
                      backgroundColor: hex,
                      outline: selected ? '2px solid currentColor' : '',
                      outlineOffset: 3,
                    }}
                  />
                </button>
              );
            })}
          </div>
          {isSavedCustom && (
            <Button
              small
              variant="danger"
              icon="trash"
              disabled={busy}
              onClick={() => void onRemove(validHex)}
              className="w-full"
            >
              Удалить выбранный свой цвет
            </Button>
          )}
        </div>
      )}

      <div className="flex items-center justify-end gap-2 pt-1">
        <Button small variant="ghost" onClick={onCancel}>
          Отмена
        </Button>
        <Button
          small
          variant="primary"
          busy={busy}
          disabled={!validHex}
          onClick={() => {
            if (validHex) void onSave(validHex);
          }}
        >
          Сохранить и применить
        </Button>
      </div>
    </div>
  );
}

export function useAccentActions(uid?: number) {
  const appearance = useAppearance(uid);
  const [busy, setBusy] = useState(false);

  const run = async (fn: () => Promise<unknown>): Promise<boolean> => {
    setBusy(true);
    try {
      await fn();
      return true;
    } catch (err) {
      toastError(err);
      return false;
    } finally {
      setBusy(false);
    }
  };

  return {
    appearance,
    busy,
    applyAccent: (accent: string) => run(() => putAppearance({ accent }, uid)),
    saveCustomAccent: (hex: string) =>
      run(() =>
        putAppearance(
          {
            accent: hex,
            custom_accents: dedupeCustomAccents([hex, ...appearance.custom_accents]).slice(0, MAX_CUSTOM_ACCENTS),
          },
          uid,
        ),
      ),
    removeCustomAccent: (hex: string) => {
      const nextCustom = appearance.custom_accents.filter((c) => c !== hex);
      const nextAccent = normalizeHex(appearance.accent) === hex ? 'green' : appearance.accent;
      return run(() => putAppearance({ accent: nextAccent, custom_accents: nextCustom }, uid));
    },
  };
}

export function CustomAccentDialog({
  open,
  sessionKey,
  onClose,
  initialHex,
  customAccents,
  busy,
  onSave,
  onRemove,
}: {
  open: boolean;
  sessionKey: number;
  onClose: () => void;
  initialHex: string;
  customAccents: readonly string[];
  busy: boolean;
  onSave: (hex: string) => Promise<void>;
  onRemove: (hex: string) => Promise<void>;
}) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open) {
      if (!dialog.open) dialog.showModal();
    } else if (dialog.open) {
      dialog.close();
    }
  }, [open]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog || 'closedBy' in HTMLDialogElement.prototype) return;
    const onClick = (event: MouseEvent) => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      const inside =
        rect.top <= event.clientY &&
        event.clientY <= rect.top + rect.height &&
        rect.left <= event.clientX &&
        event.clientX <= rect.left + rect.width;
      if (!inside) dialog.close();
    };
    dialog.addEventListener('click', onClick);
    return () => dialog.removeEventListener('click', onClick);
  }, []);

  const closedByProps = { closedby: 'any' } as Record<string, string>;

  return (
    <dialog
      ref={dialogRef}
      {...closedByProps}
      aria-labelledby={titleId}
      onClose={onClose}
      className="m-auto w-[min(92vw,24rem)] overflow-visible overscroll-contain rounded-2xl border border-line bg-surface p-4 text-fg shadow-2xl backdrop:overflow-hidden backdrop:overscroll-contain backdrop:bg-black/75 backdrop:backdrop-blur-[2px]"
    >
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 id={titleId} className="text-base font-bold">
          Свой цвет оформления
        </h2>
        <IconButton icon="x" label="Закрыть" onClick={() => dialogRef.current?.close()} />
      </div>

      {open && (
        <CustomAccentBody
          key={sessionKey}
          initialHex={initialHex}
          customAccents={customAccents}
          busy={busy}
          onCancel={() => dialogRef.current?.close()}
          onSave={onSave}
          onRemove={onRemove}
        />
      )}
    </dialog>
  );
}

export function AccentPicker({ id }: { id: number }) {
  const { appearance, busy, applyAccent, saveCustomAccent, removeCustomAccent } = useAccentActions(id);
  const current = appearance.accent;
  const currentHex = accentHex(current);
  const customAccents = appearance.custom_accents;
  const [dialogOpen, setDialogOpen] = useState(false);
  const [dialogSession, setDialogSession] = useState(0);

  const handleSaveCustom = async (hex: string) => {
    if (await saveCustomAccent(hex)) setDialogOpen(false);
  };

  return (
    <SectionCard title="Цвет оформления">
      <fieldset disabled={busy}>
        <legend className="sr-only">Цвет оформления</legend>
        <div className="flex flex-wrap items-center">
        {(Object.keys(PRESET_ACCENTS) as PresetAccent[]).map((name) => {
          const [label, hex] = PRESET_ACCENTS[name];
          const active = name === current;
          return (
            <button
              key={name}
              type="button"
              aria-label={label}
              title={label}
              aria-pressed={active}
              className="grid size-11 place-items-center"
              onClick={() => void applyAccent(name)}
            >
              <span
                className="size-6 rounded-full"
                style={{
                  backgroundColor: hex,
                  outline: active ? '2px solid currentColor' : '',
                  outlineOffset: 4,
                }}
              />
            </button>
          );
        })}

        {customAccents.map((hex) => {
          const active = normalizeHex(current) === hex;
          return (
            <div key={hex} className="group relative grid size-11 place-items-center">
              <button
                type="button"
                aria-label={`Свой цвет ${hex}`}
                title={hex.toUpperCase()}
                aria-pressed={active}
                className="grid size-11 place-items-center"
                onClick={() => void applyAccent(hex)}
              >
                <span
                  className="size-6 rounded-full"
                  style={{
                    backgroundColor: hex,
                    outline: active ? '2px solid currentColor' : '',
                    outlineOffset: 4,
                  }}
                />
              </button>
              <button
                type="button"
                aria-label={`Удалить цвет ${hex}`}
                title="Удалить свой цвет"
                onClick={() => void removeCustomAccent(hex)}
                className={cx(
                  'absolute right-0.5 top-0.5 grid size-4 place-items-center rounded-full bg-raised text-fg ring-1 ring-line transition-opacity',
                  active ? 'opacity-90 hover:opacity-100' : 'opacity-0 group-hover:opacity-100 focus-visible:opacity-100',
                )}
              >
                <Icon name="x" size={10} />
              </button>
            </div>
          );
        })}

        <button
          type="button"
          aria-label="Добавить свой цвет"
          title="Добавить свой цвет"
          onClick={() => {
            setDialogSession((n) => n + 1);
            setDialogOpen(true);
          }}
          className="grid size-11 place-items-center"
        >
          <span className="grid size-6 place-items-center rounded-full border border-dashed border-fg/35 text-muted transition-colors hover:border-fg hover:text-fg">
            <Icon name="plus" size={14} />
          </span>
        </button>
      </div>

      <CustomAccentDialog
        open={dialogOpen}
        sessionKey={dialogSession}
        onClose={() => setDialogOpen(false)}
        initialHex={currentHex}
        customAccents={customAccents}
        busy={busy}
        onSave={handleSaveCustom}
        onRemove={async (hex) => {
          if (await removeCustomAccent(hex)) setDialogOpen(false);
        }}
      />
      </fieldset>
    </SectionCard>
  );
}
