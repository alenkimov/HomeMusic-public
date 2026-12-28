import { useEffect, useSyncExternalStore } from 'react';
import {
  contrastOnAccent,
  getAppearanceSnapshot,
  hasLastCachedAppearance,
  normalizeHex,
  relativeLuminance,
  subscribeLastAppearance,
  type CustomAppIcon,
} from './appearance';
import { isNativeIos, postIosCommand } from './nativeIos';
import { isNativeWindows, postWindowsCommand } from './nativeWindows';
import { queryClient } from './queryClient';

export type AppIconId = 'plectrum' | 'resonance' | 'crystal' | 'overlap' | 'spirit';

export interface AppIconSpec {
  id: AppIconId;
  label: string;
  subtitle: string;
  evenOdd: boolean;
  path: string;
}

export const DEFAULT_APP_ICON: AppIconId = 'plectrum';

const APP_ICON_STORAGE_KEY = 'hm-app-icon';
const BEAT_ICON_STORAGE_KEY = 'hm-beat-icon';
const IOS_ALT_ICON_STORAGE_KEY = 'hm-ios-alt-icon';
const iconEvents = new EventTarget();
const beatIconEvents = new EventTarget();

export const PLECTRUM_OUTER =
  'M 240 128 C 240 154, 168 224, 98 224 C 50 224, 28 186, 28 128 C 28 70, 50 32, 98 32 C 168 32, 240 102, 240 128 Z';
const PLECTRUM_CUTOUT =
  'M 74 94 A 14 14 0 0 1 102 94 L 102 162 A 14 14 0 0 1 74 162 Z M 126 115 A 14 14 0 0 1 154 115 L 154 141 A 14 14 0 0 1 126 141 Z';
export const SPIRIT_OUTER =
  'M 26 138 V 58 A 20 20 0 0 1 60 44 L 92 76 Q 128 86, 164 76 L 196 44 A 20 20 0 0 1 230 58 V 138 C 230 198, 188 228, 128 228 C 68 228, 26 198, 26 138 Z';
const SPIRIT_CUTOUT =
  'M 61 144 A 25 25 0 1 1 111 144 A 25 25 0 1 1 61 144 Z M 145 144 A 25 25 0 1 1 195 144 A 25 25 0 1 1 145 144 Z';

export const APP_ICONS: readonly AppIconSpec[] = [
  {
    id: 'plectrum',
    label: 'Медиатор',
    subtitle: 'Основной',
    evenOdd: true,
    path: `${PLECTRUM_OUTER} ${PLECTRUM_CUTOUT}`,
  },
  {
    id: 'resonance',
    label: 'Резонанс',
    subtitle: 'Стереоволна',
    evenOdd: false,
    path: 'M 25.28 111.73 A 104 104 0 0 1 230.72 111.73 C 188 148, 158 150, 128 114 C 98 78, 68 80, 25.28 111.73 Z M 230.72 144.27 A 104 104 0 0 1 25.28 144.27 C 68 108, 98 106, 128 142 C 158 178, 188 176, 230.72 144.27 Z',
  },
  {
    id: 'crystal',
    label: 'Кристалл',
    subtitle: 'Hi-Fi ромб',
    evenOdd: false,
    path: 'M 100.42 38.2 A 21 21 0 0 1 130.12 67.9 L 67.9 130.12 A 21 21 0 0 1 38.2 100.42 Z M 175.38 50.93 A 21 21 0 0 1 205.07 80.62 L 80.62 205.07 A 21 21 0 0 1 50.93 175.38 Z M 188.1 125.88 A 21 21 0 0 1 217.8 155.58 L 155.58 217.8 A 21 21 0 0 1 125.88 188.1 Z',
  },
  {
    id: 'overlap',
    label: 'Созвучие',
    subtitle: 'Два мира',
    evenOdd: true,
    path: 'M 20 150 A 78 78 0 1 1 176 150 A 78 78 0 1 1 20 150 Z M 80 106 A 78 78 0 1 1 236 106 A 78 78 0 1 1 80 106 Z',
  },
  {
    id: 'spirit',
    label: 'Аудио-кот',
    subtitle: 'Ночной дух',
    evenOdd: true,
    path: `${SPIRIT_OUTER} ${SPIRIT_CUTOUT}`,
  },
];

export function isBuiltinAppIcon(id?: string): id is AppIconId {
  return APP_ICONS.some((item) => item.id === id);
}

export function getAppIconSpec(id?: string): AppIconSpec {
  return APP_ICONS.find((item) => item.id === id) ?? APP_ICONS[0];
}

export function getAppIcon(): AppIconId {
  try {
    const raw = localStorage.getItem(APP_ICON_STORAGE_KEY);
    return APP_ICONS.find((item) => item.id === raw)?.id ?? DEFAULT_APP_ICON;
  } catch (err) {
    console.debug('appIcon storage skipped', err);
    return DEFAULT_APP_ICON;
  }
}

export function setAppIcon(next: AppIconId): void {
  const valid = APP_ICONS.find((item) => item.id === next)?.id ?? DEFAULT_APP_ICON;
  try {
    localStorage.setItem(APP_ICON_STORAGE_KEY, valid);
  } catch (err) {
    console.debug('appIcon storage skipped', err);
  }
  iconEvents.dispatchEvent(new Event('change'));
}

export function useAppIcon(): AppIconId {
  return useSyncExternalStore(
    (cb) => {
      iconEvents.addEventListener('change', cb);
      return () => iconEvents.removeEventListener('change', cb);
    },
    getAppIcon,
    () => DEFAULT_APP_ICON,
  );
}

export function getBeatIconEnabled(): boolean {
  try {
    if (typeof localStorage === 'undefined') return true;
    const raw = localStorage.getItem(BEAT_ICON_STORAGE_KEY);
    return raw !== '0' && raw !== 'false';
  } catch (err) {
    console.debug('beatIcon storage skipped', err);
    return true;
  }
}

export function setBeatIconEnabled(enabled: boolean): void {
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(BEAT_ICON_STORAGE_KEY, enabled ? '1' : '0');
    }
  } catch (err) {
    console.debug('beatIcon storage skipped', err);
  }
  beatIconEvents.dispatchEvent(new Event('change'));
}

export function useBeatIconEnabled(): boolean {
  return useSyncExternalStore(
    (cb) => {
      beatIconEvents.addEventListener('change', cb);
      return () => beatIconEvents.removeEventListener('change', cb);
    },
    getBeatIconEnabled,
    () => true,
  );
}

export const IOS_ICON_SWATCHES = [
  ['green', '#42d675'],
  ['blue', '#65aeff'],
  ['orange', '#ff914d'],
  ['lavender', '#af91f5'],
  ['pink', '#f782ab'],
  ['mono', '#f2f2f2'],
  ['red', '#ff5252'],
  ['gold', '#ffd166'],
  ['cyan', '#2ec4b6'],
  ['indigo', '#6c63ff'],
] as const;

function hexToRgb(hex: string): [number, number, number] {
  const norm = normalizeHex(hex) ?? '#42d675';
  return [
    Number.parseInt(norm.slice(1, 3), 16),
    Number.parseInt(norm.slice(3, 5), 16),
    Number.parseInt(norm.slice(5, 7), 16),
  ];
}

function nearestIosSwatch(accentHex: string): (typeof IOS_ICON_SWATCHES)[number][0] {
  const [r, g, b] = hexToRgb(accentHex);
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  if (max === 0 || (max - min) / max < 0.16) return 'mono';

  let best: (typeof IOS_ICON_SWATCHES)[number][0] = 'green';
  let bestDist = Number.POSITIVE_INFINITY;
  for (const [name, swatchHex] of IOS_ICON_SWATCHES) {
    const [sr, sg, sb] = hexToRgb(swatchHex);
    const dr = r - sr;
    const dg = g - sg;
    const db = b - sb;
    const dist = 2 * dr * dr + 4 * dg * dg + 3 * db * db;
    if (dist < bestDist) {
      bestDist = dist;
      best = name;
    }
  }
  return best;
}

export function resolveIosAlternateIconName(
  builtin: AppIconId,
  custom: CustomAppIcon | null,
  accentHex: string,
): string | null {
  const icon = custom ? 'plectrum' : builtin;
  const swatch = nearestIosSwatch(accentHex);
  if (icon === 'plectrum' && swatch === 'green') return null;
  return `Alt-${icon}-${swatch}`;
}

export function syncNativeIosAppIcon(iconName: string | null): boolean {
  if (!isNativeIos()) return false;
  const encoded = iconName ?? '';
  let stored: string | null = null;
  try {
    if (typeof localStorage !== 'undefined') {
      stored = localStorage.getItem(IOS_ALT_ICON_STORAGE_KEY);
    }
  } catch (err) {
    console.debug('ios alt icon storage read skipped', err);
  }
  if (stored === encoded) return false;
  if (stored === null && iconName === null) {
    try {
      if (typeof localStorage !== 'undefined') {
        localStorage.setItem(IOS_ALT_ICON_STORAGE_KEY, '');
      }
    } catch (err) {
      console.debug('ios alt icon storage write skipped', err);
    }
    return false;
  }
  const sent = postIosCommand('setAlternateIcon', { iconName });
  if (sent) {
    try {
      if (typeof localStorage !== 'undefined') {
        localStorage.setItem(IOS_ALT_ICON_STORAGE_KEY, encoded);
      }
    } catch (err) {
      console.debug('ios alt icon storage write skipped', err);
    }
  }
  return sent;
}

export function resolveIconSelection(
  iconValue: string,
  customIcons: readonly CustomAppIcon[],
): { builtin: AppIconId; custom: CustomAppIcon | null } {
  if (iconValue.startsWith('custom:')) {
    const id = iconValue.slice('custom:'.length);
    const custom = customIcons.find((item) => item.id === id) ?? null;
    if (custom) return { builtin: DEFAULT_APP_ICON, custom };
  }
  return { builtin: getAppIconSpec(iconValue).id, custom: null };
}

export function buildDesktopIconSvgDataUri(id: AppIconId, accentHex: string): string {
  const spec = getAppIconSpec(id);
  const cutoutHex =
    contrastOnAccent(accentHex) === '#ffffff' && relativeLuminance(accentHex) < 0.04 ? '#f2f2f2' : '#121214';

  let inner: string;
  if (spec.id === 'plectrum') {
    inner =
      `<g transform="translate(128,128) scale(1.09) translate(-134,-128)">` +
      `<path fill="${accentHex}" d="${PLECTRUM_OUTER}"/>` +
      `<path fill="${cutoutHex}" d="${PLECTRUM_CUTOUT}"/>` +
      `</g>`;
  } else if (spec.id === 'spirit') {
    inner =
      `<g transform="translate(128,128) scale(1.12) translate(-128,-134)">` +
      `<path fill="${accentHex}" d="${SPIRIT_OUTER}"/>` +
      `<path fill="${cutoutHex}" d="${SPIRIT_CUTOUT}"/>` +
      `</g>`;
  } else {
    const fillRule = spec.evenOdd ? ' fill-rule="evenodd"' : '';
    inner =
      `<g transform="translate(128,128) scale(1.08) translate(-128,-128)">` +
      `<path fill="${accentHex}"${fillRule} d="${spec.path}"/>` +
      `</g>`;
  }

  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 256 256">` +
    inner +
    `</svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

export const buildFaviconSvgDataUri = buildDesktopIconSvgDataUri;

let lastSyncedWindowsKey = '';
let syncSeq = 0;
let faviconSeq = 0;

export function resetWindowsIconSyncForTests(): void {
  lastSyncedWindowsKey = '';
  syncSeq += 1;
  faviconSeq += 1;
}

function shortHash(input: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < input.length; i++) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0).toString(36);
}

function loadImage(src: string): Promise<HTMLImageElement | null> {
  if (typeof Image === 'undefined') return Promise.resolve(null);
  return new Promise<HTMLImageElement | null>((resolve) => {
    const el = new Image();
    el.onload = () => resolve(el);
    el.onerror = (err) => {
      console.debug('appIcon image rasterization failed', err);
      resolve(null);
    };
    el.src = src;
  });
}

function createCanvas(size: number): { canvas: HTMLCanvasElement; ctx: CanvasRenderingContext2D } | null {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return null;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = 'high';
  return { canvas, ctx };
}

function hasOpaqueCorners(ctx: CanvasRenderingContext2D, size: number): boolean {
  if (typeof ctx.getImageData !== 'function') return false;
  try {
    const last = size - 1;
    const coords: ReadonlyArray<[number, number]> = [
      [0, 0],
      [last, 0],
      [0, last],
      [last, last],
    ];
    return coords.every(([x, y]) => (ctx.getImageData(x, y, 1, 1).data[3] ?? 0) > 240);
  } catch (err) {
    console.debug('appIcon corner check skipped', err);
    return false;
  }
}

function traceRoundedRect(ctx: CanvasRenderingContext2D, size: number, radius: number): void {
  ctx.beginPath();
  ctx.moveTo(radius, 0);
  ctx.lineTo(size - radius, 0);
  ctx.quadraticCurveTo(size, 0, size, radius);
  ctx.lineTo(size, size - radius);
  ctx.quadraticCurveTo(size, size, size - radius, size);
  ctx.lineTo(radius, size);
  ctx.quadraticCurveTo(0, size, 0, size - radius);
  ctx.lineTo(0, radius);
  ctx.quadraticCurveTo(0, 0, radius, 0);
  ctx.closePath();
}

function renderCustomToCanvas(
  img: HTMLImageElement,
  size: number,
  tint: boolean,
  accentHex: string,
): HTMLCanvasElement | null {
  const out = createCanvas(size);
  if (!out) return null;
  const { canvas, ctx } = out;
  ctx.clearRect(0, 0, size, size);
  ctx.drawImage(img, 0, 0, size, size);

  if (tint) {
    ctx.globalCompositeOperation = 'source-in';
    ctx.fillStyle = accentHex;
    ctx.fillRect(0, 0, size, size);
    ctx.globalCompositeOperation = 'source-over';
    return canvas;
  }

  if (hasOpaqueCorners(ctx, size)) {
    const radius = Math.round((52 / 256) * size);
    ctx.clearRect(0, 0, size, size);
    ctx.save();
    traceRoundedRect(ctx, size, radius);
    ctx.clip();
    ctx.drawImage(img, 0, 0, size, size);
    ctx.restore();
  }
  return canvas;
}

function downsampleCanvas(source: HTMLCanvasElement, size: number): HTMLCanvasElement | null {
  const out = createCanvas(size);
  if (!out) return null;
  out.ctx.clearRect(0, 0, size, size);
  out.ctx.drawImage(source, 0, 0, size, size);
  return out.canvas;
}

function canvasToBase64Png(canvas: HTMLCanvasElement): string {
  return canvas.toDataURL('image/png').replace(/^data:image\/png;base64,/, '');
}

export async function renderCustomIconPngDataUri(
  customIcon: CustomAppIcon,
  accentHex: string,
  size = 256,
): Promise<string | null> {
  const img = await loadImage(customIcon.data_url);
  if (!img) return null;
  const canvas = renderCustomToCanvas(img, size, customIcon.tint, accentHex);
  return canvas ? canvas.toDataURL('image/png') : null;
}

export async function syncNativeWindowsIcon(
  idOrIcon: string,
  accentHex: string,
  customIcon?: CustomAppIcon | null,
): Promise<void> {
  if (
    !isNativeWindows() ||
    typeof document === 'undefined' ||
    typeof document.createElement !== 'function' ||
    typeof Image === 'undefined'
  ) {
    return;
  }

  const normalizedHex = accentHex.replace('#', '').toLowerCase();
  const key = customIcon
    ? `custom-${customIcon.id}-${customIcon.tint ? `t-${normalizedHex}` : 'c'}-${shortHash(customIcon.data_url)}`
    : `${getAppIconSpec(idOrIcon).id}-${normalizedHex}`;
  const mySeq = ++syncSeq;
  if (key === lastSyncedWindowsKey) return;

  const src = customIcon
    ? customIcon.data_url
    : buildDesktopIconSvgDataUri(getAppIconSpec(idOrIcon).id, accentHex);
  const img = await loadImage(src);
  if (!img || mySeq !== syncSeq) return;

  let c512: HTMLCanvasElement | null = null;
  if (customIcon) {
    c512 = renderCustomToCanvas(img, 512, customIcon.tint, accentHex);
  } else {
    const master = createCanvas(512);
    if (master) {
      master.ctx.clearRect(0, 0, 512, 512);
      master.ctx.drawImage(img, 0, 0, 512, 512);
      c512 = master.canvas;
    }
  }
  if (!c512) return;

  const c256 = downsampleCanvas(c512, 256);
  const c128 = c256 ? downsampleCanvas(c256, 128) : null;
  const c64 = c128 ? downsampleCanvas(c128, 64) : null;
  const c32 = c64 ? downsampleCanvas(c64, 32) : null;
  const c16 = c32 ? downsampleCanvas(c32, 16) : null;
  const c48 = c128 ? downsampleCanvas(c128, 48) : null;
  const c24 = c48 ? downsampleCanvas(c48, 24) : null;
  if (!c256 || !c64 || !c32 || !c16 || !c48 || !c24) return;

  const payload = {
    key,
    png16: canvasToBase64Png(c16),
    png24: canvasToBase64Png(c24),
    png32: canvasToBase64Png(c32),
    png48: canvasToBase64Png(c48),
    png64: canvasToBase64Png(c64),
    png256: canvasToBase64Png(c256),
  };

  lastSyncedWindowsKey = key;
  postWindowsCommand('setAppIcon', payload);
}

export function getEffectiveIconState(uid: number | undefined, localIconId: AppIconId): {
  builtin: AppIconId;
  custom: CustomAppIcon | null;
} {
  if (uid != null) {
    const appearance = getAppearanceSnapshot(uid);
    return resolveIconSelection(appearance.icon, appearance.custom_icons);
  }
  if (hasLastCachedAppearance()) {
    const last = getAppearanceSnapshot(undefined);
    return resolveIconSelection(last.icon, last.custom_icons);
  }
  return { builtin: localIconId, custom: null };
}

function getFaviconSourceKey(uid: number | undefined, localIconId: AppIconId): string {
  const { builtin, custom } = getEffectiveIconState(uid, localIconId);
  if (custom) {
    return `custom:${uid ?? 'last'}:${custom.id}:${custom.tint ? '1' : '0'}:${shortHash(custom.data_url)}`;
  }
  return `builtin:${uid ?? 'last'}:${builtin}`;
}

export function subscribeFaviconSource(cb: () => void): () => void {
  const unsubCache = queryClient.getQueryCache().subscribe((event) => {
    if (event.query.queryKey[0] === 'appearance') cb();
  });
  const unsubLast = subscribeLastAppearance(cb);
  iconEvents.addEventListener('change', cb);
  return () => {
    unsubCache();
    unsubLast();
    iconEvents.removeEventListener('change', cb);
  };
}

function useIosAlternateIconSync(
  builtin: AppIconId,
  custom: CustomAppIcon | null,
  accentHex: string,
): void {
  useEffect(() => {
    if (!isNativeIos() || typeof window === 'undefined' || typeof document === 'undefined') return;
    const iconName = resolveIosAlternateIconName(builtin, custom, accentHex);
    const encoded = iconName ?? '';
    let stored: string | null = null;
    try {
      if (typeof localStorage !== 'undefined') {
        stored = localStorage.getItem(IOS_ALT_ICON_STORAGE_KEY);
      }
    } catch (err) {
      console.debug('ios alt icon storage read skipped', err);
    }
    if (stored === encoded) return;
    if (stored === null && iconName === null) {
      try {
        if (typeof localStorage !== 'undefined') {
          localStorage.setItem(IOS_ALT_ICON_STORAGE_KEY, '');
        }
      } catch (err) {
        console.debug('ios alt icon storage write skipped', err);
      }
      return;
    }

    let timer: ReturnType<typeof globalThis.setTimeout> | undefined;
    const schedule = () => {
      if (timer !== undefined) {
        globalThis.clearTimeout(timer);
        timer = undefined;
      }
      if (document.visibilityState !== 'visible') return;
      timer = globalThis.setTimeout(() => {
        timer = undefined;
        if (document.visibilityState === 'visible') {
          syncNativeIosAppIcon(iconName);
        }
      }, 1500);
    };

    schedule();
    document.addEventListener('visibilitychange', schedule);
    return () => {
      if (timer !== undefined) globalThis.clearTimeout(timer);
      document.removeEventListener('visibilitychange', schedule);
    };
  }, [accentHex, builtin, custom]);
}

export function useFaviconSync(accentHex: string, uid?: number): void {
  const localIconId = useAppIcon();
  const sourceKey = useSyncExternalStore(
    subscribeFaviconSource,
    () => getFaviconSourceKey(uid, localIconId),
    () => DEFAULT_APP_ICON,
  );
  const { builtin, custom } = getEffectiveIconState(uid, localIconId);

  useEffect(() => {
    if (typeof document === 'undefined') return;
    const link = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
    if (!link) return;

    if (!custom) {
      faviconSeq += 1;
      link.type = 'image/svg+xml';
      link.href = buildDesktopIconSvgDataUri(builtin, accentHex);
      void syncNativeWindowsIcon(builtin, accentHex);
      return;
    }

    const seq = ++faviconSeq;
    void renderCustomIconPngDataUri(custom, accentHex, 256).then((pngDataUri) => {
      if (seq !== faviconSeq) return;
      if (pngDataUri) {
        link.type = 'image/png';
        link.href = pngDataUri;
      } else {
        link.type = 'image/svg+xml';
        link.href = buildDesktopIconSvgDataUri(DEFAULT_APP_ICON, accentHex);
      }
    });
    void syncNativeWindowsIcon(`custom:${custom.id}`, accentHex, custom);
  }, [accentHex, builtin, custom, sourceKey]);

  useIosAlternateIconSync(builtin, custom, accentHex);
}
