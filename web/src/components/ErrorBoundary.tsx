import { Component, type ErrorInfo, type ReactNode } from 'react';
import { report } from '../lib/ui';

const CHUNK_ERR = /Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module|ChunkLoadError/i;
const RELOAD_KEY = 'hm:chunk-reload';

/** Update the controlling service worker first (otherwise `sw.js` serves the old hardcoded SHELL_HTML with the same
 * stale chunk hashes again), then reload the page. */
async function reloadWithFreshWorker(): Promise<void> {
  const sw = 'serviceWorker' in navigator ? navigator.serviceWorker : null;
  if (sw) {
    try {
      const reg = await sw.getRegistration();
      if (reg) {
        let changed = false;
        const taken = new Promise<void>((resolve) =>
          sw.addEventListener('controllerchange', () => {
            changed = true;
            resolve();
          }, { once: true }),
        );
        await Promise.race([
          reg.update().then(() => (!changed && (reg.installing || reg.waiting) ? taken : undefined)),
          new Promise<void>((r) => setTimeout(r, 6000)),
        ]);
      }
    } catch {
      /* offline or SW blocked — still reload below */
    }
  }
  window.location.reload();
}

/** Reload once on a stale lazy-loaded chunk after a server deploy; returns true if a reload was triggered. */
export function reloadOnStaleChunk(err: unknown): boolean {
  const msg = err instanceof Error ? err.message : typeof err === 'string' ? err : '';
  if (!CHUNK_ERR.test(msg)) return false;
  try {
    const prev = Number(sessionStorage.getItem(RELOAD_KEY) || '0');
    if (Date.now() - prev < 15_000) return false;
    sessionStorage.setItem(RELOAD_KEY, String(Date.now()));
  } catch {
    // private mode or disabled storage — still reload once
  }
  void reloadWithFreshWorker();
  return true;
}

/** The last word of the page: an error thrown while drawing unmounts the whole React tree, and what is left is the
 * manifest's background — a black screen with nothing to tap. Here the error is said, with a way back. Kept plain
 * (no shared components): whatever threw may be among them. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null; reloading: boolean }> {
  state: { error: Error | null; reloading: boolean } = { error: null, reloading: false };

  static getDerivedStateFromError(error: Error) {
    return { error, reloading: CHUNK_ERR.test(error.message || '') };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    if (reloadOnStaleChunk(error)) return;
    if (this.state.reloading) this.setState({ reloading: false });
    console.error('render failed', error, info.componentStack);
    // the Hub's log is told where it broke too — the bundle's place of the throw and the components around it — so
    // that «что-то сломалось» is looked up there, not asked of the listener's console
    const at = (error.stack ?? '').split('\n').slice(1, 3).map((l) => l.trim()).join(' ');
    const within = (info.componentStack ?? '').split('\n').map((l) => l.trim()).filter(Boolean).slice(0, 3).join(' ');
    report(`render failed: ${error.message || String(error)} | ${at} | ${within}`);
  }

  render() {
    const { error, reloading } = this.state;
    if (!error) return this.props.children;
    if (reloading) {
      return (
        <div className="flex min-h-dvh flex-col items-center justify-center gap-3 p-6 text-center">
          <img src="/icons/icon.svg" alt="" width={56} height={56} className="rounded-2xl opacity-60" />
          <div className="text-sm text-muted">Обновляем приложение…</div>
        </div>
      );
    }
    return (
      <div className="flex min-h-dvh flex-col items-center justify-center gap-4 p-6 text-center">
        <img src="/icons/icon.svg" alt="" width={56} height={56} className="rounded-2xl opacity-60" />
        <div className="text-base font-semibold">Что-то сломалось</div>
        <pre className="max-w-full overflow-auto whitespace-pre-wrap break-words text-xs opacity-60">{error.message || String(error)}</pre>
        <div className="flex gap-3">
          <button
            type="button"
            className="cursor-pointer rounded-full bg-white/10 px-4 py-2 text-sm transition hover:bg-white/15 active:scale-95 active:bg-white/25"
            onClick={() => this.setState({ error: null })}
          >
            Попробовать снова
          </button>
          <button
            type="button"
            className="cursor-pointer rounded-full bg-white/10 px-4 py-2 text-sm transition hover:bg-white/15 active:scale-95 active:bg-white/25"
            onClick={() => {
              this.setState({ reloading: true });
              void reloadWithFreshWorker();
            }}
          >
            Перезагрузить
          </button>
        </div>
      </div>
    );
  }
}
