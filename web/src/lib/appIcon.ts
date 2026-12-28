import { useEffect, useSyncExternalStore } from 'react';
import { isNativeWindows, postWindowsCommand } from './nativeWindows';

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
const iconEvents = new EventTarget();

export const APP_ICONS: readonly AppIconSpec[] = [
  {
    id: 'plectrum',
    label: 'Медиатор',
    subtitle: 'Основной',
    evenOdd: true,
    path: 'M 240 128 C 240 154, 168 224, 98 224 C 50 224, 28 186, 28 128 C 28 70, 50 32, 98 32 C 168 32, 240 102, 240 128 Z M 74 94 A 14 14 0 0 1 102 94 L 102 162 A 14 14 0 0 1 74 162 Z M 126 115 A 14 14 0 0 1 154 115 L 154 141 A 14 14 0 0 1 126 141 Z',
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
    path: 'M 26 138 V 58 A 20 20 0 0 1 60 44 L 92 76 Q 128 86, 164 76 L 196 44 A 20 20 0 0 1 230 58 V 138 C 230 198, 188 228, 128 228 C 68 228, 26 198, 26 138 Z M 61 144 A 25 25 0 1 1 111 144 A 25 25 0 1 1 61 144 Z M 145 144 A 25 25 0 1 1 195 144 A 25 25 0 1 1 145 144 Z',
  },
];

export function getAppIconSpec(id?: AppIconId): AppIconSpec {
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

export function buildFaviconSvgDataUri(id: AppIconId, accentHex: string): string {
  const spec = getAppIconSpec(id);
  const fillRule = spec.evenOdd ? ' fill-rule="evenodd"' : '';
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">` +
    `<rect x="2" y="2" width="252" height="252" rx="56" fill="#131316" stroke="${accentHex}" stroke-opacity="0.24" stroke-width="6"/>` +
    `<g transform="translate(38.4,38.4) scale(0.70)">` +
    `<path fill="${accentHex}"${fillRule} d="${spec.path}"/>` +
    `</g></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

let lastSyncedWindowsKey = '';
let syncSeq = 0;

export function resetWindowsIconSyncForTests(): void {
  lastSyncedWindowsKey = '';
  syncSeq += 1;
}

function renderPngBase64(
  canvas: HTMLCanvasElement,
  ctx: CanvasRenderingContext2D,
  img: HTMLImageElement,
  size: number,
): string {
  canvas.width = size;
  canvas.height = size;
  ctx.clearRect(0, 0, size, size);
  ctx.drawImage(img, 0, 0, size, size);
  return canvas.toDataURL('image/png').replace(/^data:image\/png;base64,/, '');
}

export async function syncNativeWindowsIcon(id: AppIconId, accentHex: string): Promise<void> {
  if (
    !isNativeWindows() ||
    typeof document === 'undefined' ||
    typeof document.createElement !== 'function' ||
    typeof Image === 'undefined'
  ) {
    return;
  }

  const key = `${id}-${accentHex.replace('#', '').toLowerCase()}`;
  const mySeq = ++syncSeq;
  if (key === lastSyncedWindowsKey) return;

  const img = await new Promise<HTMLImageElement | null>((resolve) => {
    const el = new Image();
    el.onload = () => resolve(el);
    el.onerror = (err) => {
      console.debug('appIcon svg rasterization failed', err);
      resolve(null);
    };
    el.src = buildFaviconSvgDataUri(id, accentHex);
  });

  if (!img || mySeq !== syncSeq) return;

  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  if (!ctx) return;

  const png32 = renderPngBase64(canvas, ctx, img, 32);
  const png64 = renderPngBase64(canvas, ctx, img, 64);
  const png256 = renderPngBase64(canvas, ctx, img, 256);

  lastSyncedWindowsKey = key;
  postWindowsCommand('setAppIcon', { key, png32, png64, png256 });
}

export function useFaviconSync(accentHex: string): void {
  const iconId = useAppIcon();
  useEffect(() => {
    if (typeof document === 'undefined') return;
    const link = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
    if (!link) return;
    link.href = buildFaviconSvgDataUri(iconId, accentHex);
    void syncNativeWindowsIcon(iconId, accentHex);
  }, [iconId, accentHex]);
}
