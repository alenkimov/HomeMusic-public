import { useEffect, useId, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import type { HubReleaseOut } from '../api/types';
import { useBackDismiss } from '../lib/backDismiss';
import { useSheetSwipeDismiss } from '../lib/topPull';
import { Icon } from './Icon';
import { ReleaseNotesList } from './ReleaseNotesList';
import { cx } from './ui';

export interface NativeUpdateModalProps {
  open: boolean;
  title: string;
  currentLabel: string;
  latestLabel: string;
  sizeLabel: string | null;
  releases: HubReleaseOut[];
  fallback: string;
  dismissible?: boolean;
  iconClassName?: string;
  onClose: () => void;
  children?: ReactNode;
}

/** Shared portal bottom-sheet/modal shell for native Android, iOS, and Windows update prompts. */
export function NativeUpdateModal({
  open,
  title,
  currentLabel,
  latestLabel,
  sizeLabel,
  releases,
  fallback,
  dismissible = true,
  iconClassName = 'text-fg/80',
  onClose,
  children,
}: NativeUpdateModalProps) {
  const headingId = useId();
  const sheetRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const backdropRef = useRef<HTMLButtonElement>(null);
  const canDismiss = open && dismissible;

  useBackDismiss(canDismiss, onClose);
  useSheetSwipeDismiss({ enabled: canDismiss, sheetRef, scrollRef, backdropRef, onClose });

  useEffect(() => {
    if (!canDismiss) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
    };
  }, [canDismiss, onClose]);

  if (!open) return null;

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-end justify-center overflow-hidden overscroll-contain sm:items-center sm:p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby={headingId}
    >
      <button
        ref={backdropRef}
        type="button"
        aria-label="Закрыть"
        className="absolute inset-0 touch-none overflow-hidden overscroll-contain bg-black/70"
        onClick={dismissible ? onClose : undefined}
      />
      <div
        ref={sheetRef}
        className="anim-up pb-safe relative flex max-h-[86dvh] w-full max-w-md flex-col overflow-hidden overscroll-contain rounded-t-3xl bg-surface shadow-2xl sm:rounded-3xl"
      >
        <div className="shrink-0 touch-none select-none">
          <div aria-hidden="true" className="mx-auto mt-3 h-1 w-10 shrink-0 rounded-full bg-fg/25" />
          <h2 id={headingId} className="px-5 pb-4 pt-3.5 text-center text-[22px] font-bold tracking-tight">
            {title}
          </h2>
        </div>

        <div className="mx-4 flex min-h-0 flex-1 flex-col overflow-hidden rounded-2xl border border-line/60 bg-bg/55">
          <div className="flex items-center gap-2.5 border-b border-line/60 px-4 py-3">
            <Icon name="changelog" size={18} className={cx('shrink-0', iconClassName)} />
            <span className="min-w-0 flex-1 truncate font-mono text-[13px] font-medium text-fg">
              {currentLabel} → {latestLabel}
            </span>
            {sizeLabel && <span className="shrink-0 text-xs text-dim tabular-nums">{sizeLabel}</span>}
          </div>

          <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-3.5">
            <ReleaseNotesList releases={releases} fallback={fallback} />
          </div>
        </div>

        {children}
      </div>
    </div>,
    document.body,
  );
}
