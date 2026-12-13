import { useLayoutEffect, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { navigate } from '../lib/router';
import { dismissToast, holdToast, useToasts, type Toast } from '../lib/ui';
import { Icon } from './Icon';
import { ServiceText } from './ServiceBadge';
import { cx } from './ui';

type Place = 'idle' | 'dock' | 'mini' | 'full';
const slots = new Set<HTMLSpanElement>();
const listeners = new Set<() => void>();
const notify = () => listeners.forEach((f) => f());
function subscribe(f: () => void) {
  listeners.add(f);
  return () => { listeners.delete(f); };
}
function activeSlot() {
  for (const el of slots) if (el.isConnected && !el.closest('[inert]')) return el;
  return null;
}
function register(el: HTMLSpanElement | null) {
  if (!el) return;
  slots.add(el);
  notify();
  return () => { slots.delete(el); notify(); };
}

// The normal line keeps its dimensions even while a confirmation is shown.
export function NoticeLine({ place, className, children }: { place: Place; className: string; children: ReactNode }) {
  const Box = place === 'mini' || place === 'full' ? 'div' : 'span';
  return <Box className={cx('hm-notice-line relative block', className)}>
    <Box className="block">{children}</Box>
    <span ref={register} data-place={place} className="absolute inset-0 flex items-center pointer-events-none" />
  </Box>;
}

export function Notices() {
  const toast = useToasts()[0];
  return toast ? <Notice key={toast.id} toast={toast} /> : null;
}

function Notice({ toast }: { toast: Toast }) {
  const el = useSyncExternalStore(subscribe, activeSlot, () => null);
  const probe = useRef<HTMLSpanElement>(null);
  const [fits, setFits] = useState(false);
  const interactive = !!toast.link || toast.kind === 'error' || toast.text.length > 150;
  const inline = el && !interactive && !toast.services && !toast.text.includes('\n');
  useLayoutEffect(() => {
    const text = probe.current;
    if (!el || !text || !inline) return;
    const measure = () => {
      const rect = el.getBoundingClientRect();
      const covered = Array.from(document.querySelectorAll('[aria-modal=true]')).some((panel) => !panel.contains(el));
      setFits(!covered && rect.top >= 0 && rect.bottom <= innerHeight && el.clientWidth > 0 && text.scrollWidth <= el.clientWidth);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    const scroller = el.dataset.place === 'full' ? el.closest('[role=dialog]')?.firstElementChild : null;
    scroller?.addEventListener('scroll', measure);
    return () => {
      observer.disconnect();
      scroller?.removeEventListener('scroll', measure);
    };
  }, [el, inline, toast.text]);

  const message = inline && createPortal(
    <span ref={probe} data-show={fits || undefined} aria-hidden={!fits} role={fits ? 'status' : undefined}
      className={cx('block w-full truncate text-accent', !fits && 'invisible')}>{toast.text}</span>, el);
  if (inline && fits) return message;
  return <>
    {message}
    <div className="hm-notice fixed z-[60] pointer-events-none flex justify-center px-3">
      <div role={toast.kind === 'error' ? 'alert' : 'status'}
        className={cx('flex min-w-0 max-w-sm items-center gap-2 rounded-xl bg-raised pl-3 text-sm text-fg',
          interactive ? 'pointer-events-auto' : 'pr-3 py-2')}
        onPointerEnter={(e) => { if (e.pointerType === 'mouse') holdToast(toast.id, true); }}
        onPointerLeave={(e) => { if (e.pointerType === 'mouse' && !e.currentTarget.contains(document.activeElement)) holdToast(toast.id, false); }}
        onFocus={() => holdToast(toast.id, true)}
        onBlur={(e) => { if (!e.currentTarget.matches(':hover')) holdToast(toast.id, false); }}>
        {interactive && <Icon name={toast.kind === 'error' ? 'alert' : toast.kind === 'success' ? 'check' : 'bell'} size={16}
          className={cx('shrink-0', toast.kind === 'error' ? 'text-danger' : 'text-accent')} />}
        <span className="min-w-0 max-h-[20dvh] overflow-y-auto py-1 wrap-anywhere">
          {toast.kind === 'error' || toast.services ? <ServiceText text={toast.text} /> : toast.text}
        </span>
        {toast.link && <button type="button" className="min-h-11 shrink-0 font-semibold text-accent" onClick={() => {
          dismissToast(toast.id);
          if (toast.link?.run) toast.link.run();
          else if (toast.link?.to) navigate(toast.link.to);
        }}>{toast.link.label}</button>}
        {interactive && <button type="button" aria-label="Скрыть" className="grid size-11 shrink-0 place-items-center text-muted hover:text-fg"
          onClick={() => dismissToast(toast.id)}><Icon name="x" size={16} /></button>}
      </div>
    </div>
  </>;
}
