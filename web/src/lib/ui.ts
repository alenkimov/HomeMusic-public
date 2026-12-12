// Global toasts and confirm dialogs (module-level stores, rendered by <Overlays/>).
import { useSyncExternalStore } from 'react';
import { errorMessage, isAbort } from '../api/client';
import { hubFetch } from './reach';

type Listener = () => void;

function createStore<T>(initial: T) {
  let state = initial;
  const listeners = new Set<Listener>();
  return {
    get: () => state,
    set(next: T) {
      state = next;
      listeners.forEach((l) => l());
    },
    subscribe(l: Listener) {
      listeners.add(l);
      return () => listeners.delete(l);
    },
  };
}

// --- toasts ---------------------------------------------------------------------------------

export interface Toast {
  id: number;
  text: string;
  kind: 'info' | 'success' | 'error';
  /** a button: goes to `to`, or runs `run` (an undo) */
  link?: { label: string; to?: string; run?: () => void };
  /** the text names services («в Telegram»): shown by their marks (an error's always is) */
  services?: boolean;
}

const toastStore = createStore<Toast[]>([]);
let toastSeq = 0;

/** An error shown to a listener is told to the Hub too (its log): what was said and on which page — so that «у меня
 * не работает» can be looked up, not guessed at. Nothing waits for it, and nothing comes of its failing. */
export function report(text: string) {
  try {
    void hubFetch('/api/system/client-error', {
      method: 'POST',
      credentials: 'include',
      keepalive: true,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: text.slice(0, 500), page: window.location.hash.slice(0, 200) }),
    }).catch((e) => console.debug('client error report failed', e));
  } catch {
    /* no network, no matter */
  }
}

const toastTimers = new Map<number, number>();

/** Said again while it is still shown (a button tapped twice), a toast is not shown twice: the one on the screen
 * stays where it is, for its whole time anew — with the new button, whose undo is of the last action. */
export function toast(text: string, kind: Toast['kind'] = 'info', link?: Toast['link'], services = false): number {
  if (kind === 'error') report(text);
  const shown = toastStore.get().find((x) => x.text === text && x.kind === kind);
  const t: Toast = { id: shown?.id ?? ++toastSeq, text, kind, link, services };
  const current = toastStore.get()[0];
  if (current && !shown && kind !== 'error' && !link && (current.link || current.kind === 'error')) return t.id;
  if (current) {
    window.clearTimeout(toastTimers.get(current.id));
    toastTimers.delete(current.id);
  }
  toastStore.set([t]);
  window.clearTimeout(toastTimers.get(t.id));
  toastTimers.set(t.id, window.setTimeout(() => dismissToast(t.id), kind === 'error' || link ? 6000 : kind === 'success' ? 2000 : 3500));
  return t.id;
}

export function dismissToast(id: number) {
  window.clearTimeout(toastTimers.get(id));
  toastTimers.delete(id);
  toastStore.set(toastStore.get().filter((t) => t.id !== id));
}

export const toastError = (e: unknown) => { if (!isAbort(e)) toast(errorMessage(e), 'error'); };

export function inlineNotice(t?: Toast) {
  return t && !t.link && !t.services && t.kind === 'success' && t.text.length <= 56 ? t.text : undefined;
}

export function useInlineNotice() {
  return useSyncExternalStore((cb) => toastStore.subscribe(cb), () => inlineNotice(toastStore.get()[0]));
}

export function useToasts() {
  return useSyncExternalStore((cb) => toastStore.subscribe(cb), () => toastStore.get(), () => toastStore.get());
}

// --- confirm dialog ---------------------------------------------------------------------------

interface DialogState {
  title: string;
  body?: string;
  okLabel: string;
  cancelLabel: string;
  danger: boolean | 'solid';
  /** the text names services: shown by their marks */
  services?: boolean;
  resolve: (ok: boolean) => void;
}

const dialogStore = createStore<DialogState | null>(null);

export function clearAccountMessages() {
  toastTimers.forEach((timer) => window.clearTimeout(timer));
  toastTimers.clear();
  toastStore.set([]);
  dialogStore.get()?.resolve(false);
}

export function confirmDialog(opts: {
  title: string;
  body?: string;
  okLabel?: string;
  cancelLabel?: string;
  danger?: DialogState['danger'];
  services?: boolean;
}): Promise<boolean> {
  return new Promise((resolve) => {
    dialogStore.get()?.resolve(false);
    dialogStore.set({
      title: opts.title,
      body: opts.body,
      okLabel: opts.okLabel ?? 'Да',
      cancelLabel: opts.cancelLabel ?? 'Отмена',
      danger: opts.danger ?? false,
      services: opts.services ?? false,
      resolve: (ok) => {
        dialogStore.set(null);
        resolve(ok);
      },
    });
  });
}

export function useDialog() {
  return useSyncExternalStore((cb) => dialogStore.subscribe(cb), () => dialogStore.get(), () => dialogStore.get());
}

/** Run an action, toast its error, return undefined on failure. */
export async function attempt<R>(fn: () => Promise<R>, success?: string): Promise<R | undefined> {
  try {
    const r = await fn();
    if (success) toast(success, 'success');
    return r;
  } catch (e) {
    toastError(e);
    return undefined;
  }
}
