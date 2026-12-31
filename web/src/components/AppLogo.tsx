import { useContext, useEffect, useId, useRef, useState, type ChangeEvent, type DragEvent } from 'react';
import {
  APP_ICONS,
  resolveIconSelection,
  type AppIconId,
} from '../lib/appIcon';
import {
  putAppearance,
  removeCustomIcon,
  uploadCustomIconFile,
  useAppearance,
  type CustomAppIcon,
} from '../lib/appearance';
import { SessionContext } from '../lib/session';
import { toastError } from '../lib/ui';
import { Icon } from './Icon';

const cx = (...xs: Array<string | false | null | undefined>) => xs.filter(Boolean).join(' ');

const MAX_ICON_FILE_BYTES = 5 * 1024 * 1024;
const ALLOWED_MIME_TYPES = new Set(['image/png', 'image/svg+xml', 'image/webp', 'image/jpeg']);
const ALLOWED_EXT_RE = /\.(png|svg|webp|jpe?g)$/i;

interface NormalizedIconUpload {
  blob: Blob;
  previewUrl: string;
  suggestedLabel: string;
}

function stripFileExtension(name: string): string {
  return name.replace(/\.[^.]+$/, '').trim().slice(0, 24);
}

async function normalizeIconUploadFile(file: File): Promise<NormalizedIconUpload> {
  if (!ALLOWED_MIME_TYPES.has(file.type) && !ALLOWED_EXT_RE.test(file.name)) {
    throw new Error('Поддерживаются только файлы PNG, SVG, WebP или JPG.');
  }
  if (file.size > MAX_ICON_FILE_BYTES) {
    throw new Error('Файл больше 5 МБ. Выберите картинку поменьше.');
  }

  const objectUrl = URL.createObjectURL(file);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error('Не удалось прочитать изображение.'));
      el.src = objectUrl;
    });

    const sw = img.naturalWidth || img.width || 512;
    const sh = img.naturalHeight || img.height || 512;
    if (sw <= 0 || sh <= 0) {
      throw new Error('Изображение пустое или повреждено.');
    }

    const canvas = document.createElement('canvas');
    canvas.width = 512;
    canvas.height = 512;
    const ctx = canvas.getContext('2d');
    if (!ctx) throw new Error('Браузер не смог подготовить изображение.');

    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    const side = Math.min(sw, sh);
    const sx = (sw - side) / 2;
    const sy = (sh - side) / 2;
    ctx.clearRect(0, 0, 512, 512);
    ctx.drawImage(img, sx, sy, side, side, 0, 0, 512, 512);

    const blob = await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob((out) => {
        if (out) resolve(out);
        else reject(new Error('Не удалось сохранить PNG.'));
      }, 'image/png');
    });

    return {
      blob,
      previewUrl: canvas.toDataURL('image/png'),
      suggestedLabel: stripFileExtension(file.name) || 'Своя иконка',
    };
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

function detectOpaqueCorners(img: HTMLImageElement): boolean {
  try {
    const canvas = document.createElement('canvas');
    canvas.width = 32;
    canvas.height = 32;
    const ctx = canvas.getContext('2d');
    if (!ctx) return false;
    ctx.drawImage(img, 0, 0, 32, 32);
    const corners: ReadonlyArray<[number, number]> = [
      [0, 0],
      [31, 0],
      [0, 31],
      [31, 31],
    ];
    return corners.every(([x, y]) => (ctx.getImageData(x, y, 1, 1).data[3] ?? 0) > 240);
  } catch (err) {
    console.debug('tile corner check skipped', err);
    return false;
  }
}

function TintedCustomMask({ dataUrl, size, className }: { dataUrl: string; size: number | string; className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cx('inline-block shrink-0 text-accent', className)}
      style={{
        width: size,
        height: size,
        backgroundColor: 'currentColor',
        maskImage: `url("${dataUrl}")`,
        WebkitMaskImage: `url("${dataUrl}")`,
        maskSize: 'contain',
        WebkitMaskSize: 'contain',
        maskRepeat: 'no-repeat',
        WebkitMaskRepeat: 'no-repeat',
        maskPosition: 'center',
        WebkitMaskPosition: 'center',
      }}
    />
  );
}

function useResolvedAppIcon(iconId?: string, customIcon?: CustomAppIcon | null): {
  builtin: AppIconId;
  custom: CustomAppIcon | null;
} {
  const session = useContext(SessionContext);
  const appearance = useAppearance(session?.me.id);
  if (customIcon) return { builtin: 'plectrum', custom: customIcon };
  return resolveIconSelection(iconId ?? appearance.icon, appearance.custom_icons);
}

export function AppLogoMark({
  size = 26,
  iconId,
  customIcon,
  customPath,
  className,
}: {
  size?: number;
  iconId?: string;
  customIcon?: CustomAppIcon | null;
  customPath?: string;
  className?: string;
}) {
  const { builtin, custom } = useResolvedAppIcon(iconId, customIcon);
  if (custom) {
    if (custom.tint) {
      return <TintedCustomMask dataUrl={custom.data_url} size={size} className={className} />;
    }
    return (
      <img
        src={custom.data_url}
        alt=""
        width={size}
        height={size}
        aria-hidden="true"
        className={cx('shrink-0 rounded-md object-contain', className)}
        style={{ width: size, height: size }}
      />
    );
  }

  const spec = APP_ICONS.find((item) => item.id === builtin) ?? APP_ICONS[0];
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 256 256"
      aria-hidden="true"
      className={cx('shrink-0 text-accent', className)}
    >
      <path
        fill="currentColor"
        fillRule={spec.evenOdd ? 'evenodd' : undefined}
        d={customPath ?? spec.path}
      />
    </svg>
  );
}

export function AppLogoTile({
  size = 56,
  iconId,
  customIcon,
  className,
}: {
  size?: number;
  iconId?: string;
  customIcon?: CustomAppIcon | null;
  className?: string;
}) {
  const { builtin, custom } = useResolvedAppIcon(iconId, customIcon);
  const [opaqueInfo, setOpaqueInfo] = useState<{ url: string; opaque: boolean } | null>(null);
  const opaqueSquare = Boolean(custom && opaqueInfo?.url === custom.data_url && opaqueInfo.opaque);

  if (custom) {
    return (
      <span
        aria-hidden="true"
        className={cx(
          'relative inline-grid shrink-0 place-items-center overflow-hidden rounded-[22%] border border-accent/25 bg-[#131316]',
          className,
        )}
        style={{ width: size, height: size }}
      >
        {custom.tint ? (
          <TintedCustomMask dataUrl={custom.data_url} size="68%" />
        ) : (
          <img
            src={custom.data_url}
            alt=""
            onLoad={(e) => setOpaqueInfo({ url: custom.data_url, opaque: detectOpaqueCorners(e.currentTarget) })}
            className={cx(
              'h-full w-full',
              opaqueSquare ? 'object-cover' : 'object-contain p-[14%]',
            )}
          />
        )}
      </span>
    );
  }

  const spec = APP_ICONS.find((item) => item.id === builtin) ?? APP_ICONS[0];
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 256 256"
      aria-hidden="true"
      className={cx('shrink-0 text-accent', className)}
    >
      <rect
        x="2"
        y="2"
        width="252"
        height="252"
        rx="56"
        fill="#131316"
        stroke="currentColor"
        strokeOpacity="0.24"
        strokeWidth="4"
      />
      <g transform="translate(40.96 40.96) scale(0.68)">
        <path
          fill="currentColor"
          fillRule={spec.evenOdd ? 'evenodd' : undefined}
          d={spec.path}
        />
      </g>
    </svg>
  );
}

function CustomIconForm({
  uid,
  onCancel,
  onUploaded,
}: {
  uid: number;
  onCancel: () => void;
  onUploaded: () => void;
}) {
  const fileInputId = useId();
  const labelInputId = useId();
  const [prepared, setPrepared] = useState<NormalizedIconUpload | null>(null);
  const [label, setLabel] = useState('');
  const [tint, setTint] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState<string>();
  const [saving, setSaving] = useState(false);

  const acceptFile = async (file: File | undefined) => {
    if (!file) return;
    setError(undefined);
    try {
      const next = await normalizeIconUploadFile(file);
      setPrepared(next);
      setLabel((prev) => prev.trim() || next.suggestedLabel);
    } catch (err) {
      setPrepared(null);
      setError(err instanceof Error ? err.message : 'Не удалось обработать файл.');
    }
  };

  const onFileChange = (e: ChangeEvent<HTMLInputElement>) => {
    void acceptFile(e.target.files?.[0]);
    e.target.value = '';
  };

  const onDrop = (e: DragEvent<HTMLLabelElement>) => {
    e.preventDefault();
    setDragging(false);
    void acceptFile(e.dataTransfer.files?.[0]);
  };

  const handleSave = async () => {
    if (!prepared) return;
    setSaving(true);
    setError(undefined);
    try {
      await uploadCustomIconFile(prepared.blob, label.trim() || prepared.suggestedLabel, tint, uid);
      onUploaded();
    } catch (err) {
      toastError(err);
    } finally {
      setSaving(false);
    }
  };

  const previewIcon: CustomAppIcon | null = prepared
    ? { id: 'preview', label: label.trim() || prepared.suggestedLabel, tint, data_url: prepared.previewUrl }
    : null;

  return (
    <div className="space-y-4">
      <div className="space-y-1.5 rounded-xl border border-line/70 bg-bg/60 px-3 py-2.5 text-xs text-muted">
        <p className="font-semibold text-fg">Требования к иконке</p>
        <p>
          <span className="font-medium text-fg">Форматы:</span> PNG, SVG, WebP или JPG (лучше PNG или SVG с прозрачным фоном).
        </p>
        <p>
          <span className="font-medium text-fg">Размер:</span> квадрат 512×512 пикс. (подойдёт от 64×64 до 2048×2048, до 5 МБ — неквадратные картинки аккуратно кадрируются по центру).
        </p>
      </div>

      <label
        htmlFor={fileInputId}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={cx(
          'flex cursor-pointer flex-col items-center justify-center gap-2 rounded-xl border border-dashed px-4 py-5 text-center transition-colors',
          dragging ? 'border-accent bg-accent/10' : 'border-fg/25 bg-raised/50 hover:border-fg/50 hover:bg-raised',
        )}
      >
        <input
          id={fileInputId}
          type="file"
          accept="image/png,image/svg+xml,image/webp,image/jpeg"
          onChange={onFileChange}
          className="sr-only"
        />
        <span className="grid size-10 place-items-center rounded-full bg-fg/10 text-fg">
          <Icon name="upload" size={18} />
        </span>
        <span className="text-sm font-semibold text-fg">
          {prepared ? 'Выбрать другой файл' : 'Выберите файл или перетащите сюда'}
        </span>
        <span className="text-xs text-muted">PNG, SVG, WebP или JPG · до 5 МБ</span>
      </label>

      {error && (
        <div className="flex items-start gap-2 rounded-lg bg-danger/10 px-3 py-2 text-sm text-danger">
          <Icon name="alert" size={18} className="mt-0.5 shrink-0" />
          <div className="min-w-0">{error}</div>
        </div>
      )}

      {previewIcon && (
        <>
          <div className="space-y-1">
            <label htmlFor={labelInputId} className="label">
              Название иконки
            </label>
            <input
              id={labelInputId}
              type="text"
              maxLength={24}
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="Например, Винил"
              className="input"
            />
          </div>

          <div className="space-y-1.5">
            <span className="label mb-0">Режим отображения</span>
            <div role="tablist" aria-label="Режим отображения иконки" className="flex flex-wrap gap-2">
              {([
                { value: false, label: 'Оригинальные цвета' },
                { value: true, label: 'Красить в цвет оформления' },
              ] as const).map((opt) => {
                const selected = tint === opt.value;
                return (
                  <button
                    key={String(opt.value)}
                    type="button"
                    role="tab"
                    aria-selected={selected}
                    onClick={() => setTint(opt.value)}
                    className={cx(
                      'min-h-9 rounded-full px-3.5 text-sm transition-[background-color,color,transform,filter] duration-150 active:scale-[0.97]',
                      selected
                        ? 'bg-accent font-semibold text-on-accent hover:brightness-[1.08]'
                        : 'bg-raised text-fg hover:bg-[#2d2d31]',
                    )}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div className="flex flex-col items-center gap-2 rounded-xl border border-line/70 bg-black p-3">
              <span className="text-[11px] text-muted">В шапке и на панели задач</span>
              <AppLogoMark customIcon={previewIcon} size={32} />
            </div>
            <div className="flex flex-col items-center gap-2 rounded-xl border border-line/70 bg-[#0d0d10] p-3">
              <span className="text-[11px] text-muted">Плитка</span>
              <AppLogoTile customIcon={previewIcon} size={48} />
            </div>
          </div>
        </>
      )}

      <div className="flex items-center justify-end gap-2 pt-1">
        <button
          type="button"
          onClick={onCancel}
          className="inline-flex min-h-9 items-center justify-center rounded-full px-3.5 text-sm text-fg transition-colors hover:bg-fg/[0.08]"
        >
          Отмена
        </button>
        <button
          type="button"
          disabled={!prepared || saving}
          aria-busy={saving || undefined}
          onClick={() => void handleSave()}
          className="inline-flex min-h-9 items-center justify-center gap-2 rounded-full bg-accent px-4 text-sm font-semibold text-on-accent transition-[filter,transform] hover:brightness-[1.08] active:scale-[0.975] disabled:pointer-events-none disabled:bg-raised disabled:text-dim"
        >
          {saving ? 'Сохранение…' : 'Сохранить иконку'}
        </button>
      </div>
    </div>
  );
}

export function CustomIconDialog({
  open,
  sessionKey,
  onClose,
  onUploaded,
  uid,
}: {
  open: boolean;
  sessionKey: number;
  onClose: () => void;
  onUploaded: () => void;
  uid: number;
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
      className="m-auto w-[min(94vw,28rem)] overflow-visible overscroll-contain rounded-2xl border border-line bg-surface p-4 text-fg shadow-2xl backdrop:overflow-hidden backdrop:overscroll-contain backdrop:bg-black/75 backdrop:backdrop-blur-[2px]"
    >
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 id={titleId} className="text-base font-bold">
          Своя иконка приложения
        </h2>
        <button
          type="button"
          aria-label="Закрыть"
          title="Закрыть"
          onClick={() => dialogRef.current?.close()}
          className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-fg transition-[color,transform,opacity] duration-150 hover:scale-[1.08] active:scale-[0.92]"
        >
          <Icon name="x" size={20} />
        </button>
      </div>

      {open && (
        <CustomIconForm
          key={sessionKey}
          uid={uid}
          onCancel={() => dialogRef.current?.close()}
          onUploaded={() => {
            onUploaded();
            dialogRef.current?.close();
          }}
        />
      )}
    </dialog>
  );
}

export function AppIconPicker({ id, bare = false }: { id: number; bare?: boolean }) {
  const appearance = useAppearance(id);
  const current = appearance.icon;
  const [busy, setBusy] = useState(false);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [dialogSession, setDialogSession] = useState(0);

  const selectIcon = async (nextIcon: string) => {
    setBusy(true);
    try {
      await putAppearance({ icon: nextIcon }, id);
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(false);
    }
  };

  const handleRemove = async (iconId: string) => {
    setBusy(true);
    try {
      await removeCustomIcon(iconId, id);
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(false);
    }
  };

  const pickerBody = (
    <fieldset disabled={busy}>
      <legend className="sr-only">Иконка приложения</legend>
      <div className="grid grid-cols-2 gap-2.5 @lg:grid-cols-4">
        {APP_ICONS.map((item) => {
          const active = item.id === current;
          return (
            <button
              key={item.id}
              type="button"
              aria-pressed={active}
              title={`${item.label} — ${item.subtitle}`}
              onClick={() => void selectIcon(item.id)}
              className={cx(
                'flex flex-col items-center gap-1.5 rounded-xl border p-2.5 transition-colors',
                active ? 'border-accent bg-accent/10' : 'border-line/70 bg-surface hover:bg-raised',
              )}
            >
              <AppLogoTile iconId={item.id} size={44} />
              <span className="max-w-full truncate text-xs font-semibold text-fg">{item.label}</span>
            </button>
          );
        })}

        {appearance.custom_icons.map((custom) => {
          const value = `custom:${custom.id}`;
          const active = value === current;
          return (
            <div key={custom.id} className="group relative">
              <button
                type="button"
                aria-pressed={active}
                title={custom.label}
                onClick={() => void selectIcon(value)}
                className={cx(
                  'flex w-full flex-col items-center gap-1.5 rounded-xl border p-2.5 transition-colors',
                  active ? 'border-accent bg-accent/10' : 'border-line/70 bg-surface hover:bg-raised',
                )}
              >
                <AppLogoTile customIcon={custom} size={44} />
                <span className="max-w-full truncate text-xs font-semibold text-fg">{custom.label}</span>
              </button>
              <button
                type="button"
                aria-label="Удалить иконку"
                title="Удалить иконку"
                onClick={(e) => {
                  e.stopPropagation();
                  void handleRemove(custom.id);
                }}
                className={cx(
                  'absolute right-1 top-1 grid size-5 place-items-center rounded-full bg-raised text-fg ring-1 ring-line transition-opacity',
                  active ? 'opacity-90 hover:opacity-100' : 'opacity-0 group-hover:opacity-100 focus-visible:opacity-100',
                )}
              >
                <Icon name="x" size={12} />
              </button>
            </div>
          );
        })}

        <button
          type="button"
          aria-label="Своя иконка"
          title="Загрузить свою иконку"
          onClick={() => {
            setDialogSession((n) => n + 1);
            setDialogOpen(true);
          }}
          className="flex flex-col items-center justify-center gap-1.5 rounded-xl border border-dashed border-fg/25 bg-surface/60 p-2.5 text-muted transition-colors hover:border-fg/60 hover:bg-raised hover:text-fg"
        >
          <span className="grid size-11 place-items-center rounded-xl border border-dashed border-fg/30">
            <Icon name="plus" size={20} />
          </span>
          <span className="text-xs font-semibold">Своя иконка</span>
        </button>
      </div>

      <CustomIconDialog
        open={dialogOpen}
        sessionKey={dialogSession}
        onClose={() => setDialogOpen(false)}
        onUploaded={() => setDialogOpen(false)}
        uid={id}
      />
    </fieldset>
  );

  if (bare) return <div className="@container">{pickerBody}</div>;

  return (
    <section className="@container">
      <div className="mb-2 flex items-center justify-between gap-2 px-1">
        <h2 className="text-[13px] font-semibold tracking-tight text-muted">Иконка приложения</h2>
      </div>
      <div className="overflow-hidden rounded-2xl border border-line/70 bg-surface p-4">
        {pickerBody}
      </div>
    </section>
  );
}
