// Global toasts and confirm dialogs (module-level stores, rendered by <Overlays/>).
import { useSyncExternalStore } from 'react';
import { errorMessage, isAbort } from '../api/client';
import type { IconName } from '../components/Icon';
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

export type ToastBrand = 'telegram' | 'spotify' | 'googledrive';

export interface ToastOptions {
  sub?: string;
  icon?: IconName;
  brand?: ToastBrand;
  durationMs?: number;
}

export interface Toast {
  id: number;
  text: string;
  sub?: string;
  kind: 'info' | 'success' | 'error';
  icon?: IconName;
  brand?: ToastBrand;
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

// Only one message can be visible. Repeating it must not restart a paused timer.
let expiry: number | undefined;
let heldId: number | undefined;

function expire(id: number, ms: number) {
  window.clearTimeout(expiry);
  expiry = heldId === id ? undefined : window.setTimeout(() => dismissToast(id), ms);
}

/** Said again while it is still shown (a button tapped twice), a toast is not shown twice: the one on the screen
 * stays where it is, for its whole time anew — with the new button, whose undo is of the last action. */
export function toast(
  text: string,
  kind: Toast['kind'] = 'info',
  link?: Toast['link'],
  services = false,
  opts?: ToastOptions,
): number {
  if (kind === 'error') report(opts?.sub ? `${text} (${opts.sub})` : text);
  const shown = toastStore.get().find((x) => x.text === text && x.sub === opts?.sub && x.kind === kind);
  const t: Toast = {
    id: shown?.id ?? ++toastSeq,
    text,
    sub: opts?.sub,
    kind,
    icon: opts?.icon,
    brand: opts?.brand,
    link,
    services,
  };
  const current = toastStore.get()[0];
  if (current && !shown && kind !== 'error' && !link && (current.link || current.kind === 'error')) return t.id;
  if (!shown) heldId = undefined;
  const duration = opts?.durationMs
    ?? (kind === 'error'
      ? 5500
      : link || text.length > 140
        ? 4200
        : /скопирован/i.test(text)
          ? 1700
          : kind === 'success'
            ? 2400
            : 3200);
  expire(t.id, duration);
  toastStore.set([t]);
  return t.id;
}

export function dismissToast(id: number) {
  if (toastStore.get()[0]?.id !== id) return;
  window.clearTimeout(expiry);
  heldId = undefined;
  toastStore.set([]);
}

export const toastError = (e: unknown) => { if (!isAbort(e)) toast(errorMessage(e), 'error'); };

// Do not take away an action while the listener is reading or using it.
export function holdToast(id: number, held: boolean) {
  const toast = toastStore.get()[0];
  if (toast?.id !== id) return;
  heldId = held ? id : undefined;
  expire(id, 4000);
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
  window.clearTimeout(expiry);
  heldId = undefined;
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
