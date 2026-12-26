import { useEffect, useRef, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { cx } from './ui';

export interface FloatingPos {
  left: number;
  top: number;
}

export function placeFloatingPanel(
  anchorRect: DOMRect,
  panelWidth: number,
  estHeight: number,
  align: 'left' | 'right' = 'left',
): FloatingPos {
  const vw = typeof window !== 'undefined' ? window.innerWidth : 375;
  const vh = typeof window !== 'undefined' ? window.innerHeight : 667;
  const width = Math.min(panelWidth, vw - 16);
  const rawLeft = align === 'right' ? anchorRect.right - width : anchorRect.left;
  const left = Math.max(8, Math.min(rawLeft, vw - width - 8));
  const top = anchorRect.bottom + 6 + estHeight <= vh - 8
    ? anchorRect.bottom + 6
    : Math.max(8, anchorRect.top - estHeight - 6);
  return { left, top };
}

/** Light-dismiss floating overlay mounted in `document.body` only while `open` is true (safe on iOS 15–18, Android, and desktop). */
export function FloatingPanel({
  open,
  at,
  onClose,
  anchorRef,
  label,
  role,
  dataSourceDetails,
  className,
  children,
}: {
  open: boolean;
  at: FloatingPos | null;
  onClose: () => void;
  anchorRef?: RefObject<HTMLElement | null>;
  label?: string;
  role?: 'list' | 'region';
  dataSourceDetails?: boolean;
  className?: string;
  children: ReactNode;
}) {
  const panelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (panelRef.current?.contains(target)) return;
      if (anchorRef?.current?.contains(target)) return;
      onClose();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('pointerdown', onPointerDown, true);
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('scroll', onClose, { passive: true, capture: true });
    window.addEventListener('resize', onClose);
    return () => {
      window.removeEventListener('pointerdown', onPointerDown, true);
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('scroll', onClose, true);
      window.removeEventListener('resize', onClose);
    };
  }, [open, onClose, anchorRef]);

  if (!open || !at || typeof document === 'undefined') return null;

  return createPortal(
    <div
      ref={panelRef}
      role={role}
      aria-label={label}
      data-source-details={dataSourceDetails ? '' : undefined}
      style={{ left: at.left, top: at.top }}
      onClick={(event) => event.stopPropagation()}
      onPointerDown={(event) => event.stopPropagation()}
      className={cx(
        'anim-up fixed z-50 m-0 max-w-[calc(100vw-16px)] rounded-xl border border-line bg-raised text-left text-sm font-normal text-fg shadow-xl',
        className,
      )}
    >
      {children}
    </div>,
    document.body,
  );
}
