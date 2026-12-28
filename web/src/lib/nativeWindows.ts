/** Typed bridge to the native Rust + Tauri v2 Windows desktop player (`windows/`, `ru.homemusic.desktop`).
 *
 * Inside the native Windows app, WebView2 runs on an isolated persistent NTFS profile with `--unlimited-storage`
 * and background-timer throttling disabled. This unlocks full offline playlists, 100 GB heard cache, «Офлайн-волна»,
 * 10-band WebAudio Equalizer, Crossfade / Playlist «Микс», Windows 11 SMTC media keys, Windows Hello Passkeys,
 * System Tray playback controls, and zero-dependency Discord Rich Presence.
 */

export type WindowsInstallMode = 'setup' | 'portable';

export interface WindowsDownloadStatus {
  state: 'idle' | 'downloading' | 'ready' | 'error';
  version: string;
  downloaded_bytes: number;
  total_bytes: number;
  error?: string | null;
}

export interface WindowsRpcReply {
  ok?: boolean;
  error?: string;
  server_url?: string;
  maximized?: boolean;
  status?: WindowsDownloadStatus;
}

export interface HomeMusicWindowsBridge {
  readonly versionName: string;
  readonly versionCode: number;
  readonly installMode?: WindowsInstallMode;
  readonly frameless?: boolean;
  readonly serverUrl: string;
  readonly bakedServerUrl?: string;
  readonly customServerUrl?: string;
  getVersionName?: () => string;
  getVersionCode?: () => number;
  getInstallMode?: () => WindowsInstallMode;
  send: (cmd: string, payload?: Record<string, unknown>) => Promise<WindowsRpcReply>;
}

interface WindowsHostWindow extends Window {
  HomeMusicWindows?: HomeMusicWindowsBridge;
}

export function getNativeWindows(): HomeMusicWindowsBridge | null {
  if (typeof window === 'undefined') return null;
  const bridge = (window as WindowsHostWindow).HomeMusicWindows;
  return bridge && typeof bridge.send === 'function' ? bridge : null;
}

export function isNativeWindows(): boolean {
  return getNativeWindows() !== null;
}

export function isFramelessWindows(): boolean {
  return Boolean(getNativeWindows()?.frameless);
}

export function windowsNativeVersionCode(): number {
  const bridge = getNativeWindows();
  if (!bridge) return 0;
  const code = bridge.getVersionCode?.() ?? bridge.versionCode;
  return typeof code === 'number' && Number.isFinite(code) ? code : 0;
}

export function windowsNativeVersionName(): string {
  const bridge = getNativeWindows();
  if (!bridge) return '';
  const name = bridge.getVersionName?.() ?? bridge.versionName;
  return typeof name === 'string' ? name : '';
}

export function windowsInstallMode(): WindowsInstallMode {
  const bridge = getNativeWindows();
  const mode = bridge?.getInstallMode?.() ?? bridge?.installMode;
  return mode === 'portable' ? 'portable' : 'setup';
}

export function isWindowsBrowser(): boolean {
  if (typeof navigator === 'undefined' || isNativeWindows()) return false;
  return /\bWin(?:dows|32|64)\b/i.test(navigator.userAgent);
}

export function postWindowsCommand(cmd: string, payload?: Record<string, unknown>): void {
  const bridge = getNativeWindows();
  if (!bridge) return;
  void bridge.send(cmd, payload).catch((err: unknown) => {
    console.debug('windows bridge command failed', cmd, err);
  });
}

export function openWindowsServerPrompt(): void {
  postWindowsCommand('openServerSetup');
}
