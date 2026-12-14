/** Wheel and touch scroll containment for overlays (modals, popovers, context menus) and independent scroll panes.
 *
 * Complements CSS `overscroll-behavior: contain` (Modern Web Guidance) on browsers — especially Safari / iOS WebKit —
 * where non-scrollable containers (short modals, backdrops, sheet headers) or boundary pulls still chain scroll to
 * the underlying page. Never mutates root `overflow`, preserving sticky positioning, scrollbar geometry, and
 * background scroll position. */

const OVERLAY_SEL = '[aria-modal="true"], [data-scroll-lock]';
const PANE_SEL = '[data-scroll-contain], aside, [role="menu"], [role="dialog"]';

function isScrollable(el: HTMLElement, axis: 'x' | 'y'): boolean {
  const style = getComputedStyle(el);
  const ov = axis === 'y' ? style.overflowY : style.overflowX;
  if (ov !== 'auto' && ov !== 'scroll' && ov !== 'overlay') return false;
  return axis === 'y' ? el.scrollHeight > el.clientHeight + 1 : el.scrollWidth > el.clientWidth + 1;
}

function canScrollFurther(el: HTMLElement, axis: 'x' | 'y', delta: number): boolean {
  if (axis === 'y') {
    return delta > 0 ? el.scrollTop + el.clientHeight < el.scrollHeight - 1 : el.scrollTop > 0.5;
  }
  return delta > 0 ? el.scrollLeft + el.clientWidth < el.scrollWidth - 1 : el.scrollLeft > 0.5;
}

function findBoundary(target: Element): HTMLElement | null {
  const overlays = document.querySelectorAll<HTMLElement>(OVERLAY_SEL);
  if (overlays.length > 0) {
    const top = overlays[overlays.length - 1];
    // If an overlay is open and the gesture is outside it, block background scroll unconditionally.
    return top.contains(target) ? top : null;
  }
  return target.closest<HTMLElement>(PANE_SEL);
}

function onWheel(e: WheelEvent) {
  if (e.ctrlKey || (!e.deltaY && !e.deltaX)) return;
  const target = e.target instanceof Element ? e.target : null;
  if (!target) return;

  const overlays = document.querySelectorAll<HTMLElement>(OVERLAY_SEL);
  const hasOverlay = overlays.length > 0;
  const boundary = findBoundary(target);
  if (!boundary) {
    if (hasOverlay) e.preventDefault();
    return;
  }

  const axis: 'x' | 'y' = Math.abs(e.deltaY) >= Math.abs(e.deltaX) ? 'y' : 'x';
  const delta = axis === 'y' ? e.deltaY : e.deltaX;
  if (!delta) return;

  let cur: HTMLElement | null = target instanceof HTMLElement ? target : target.parentElement;
  while (cur) {
    if (isScrollable(cur, axis) && canScrollFurther(cur, axis, delta)) return;
    if (cur === boundary) break;
    cur = cur.parentElement;
  }
  e.preventDefault();
}

let lastTouch: { x: number; y: number; startX: number; startY: number } | null = null;

function onTouchStart(e: TouchEvent) {
  if (e.touches.length !== 1) {
    lastTouch = null;
    return;
  }
  const t = e.touches[0];
  lastTouch = { x: t.clientX, y: t.clientY, startX: t.clientX, startY: t.clientY };
}

function onTouchEnd() {
  lastTouch = null;
}

function onTouchMove(e: TouchEvent) {
  if (e.defaultPrevented || e.touches.length !== 1 || !lastTouch) return;
  const overlays = document.querySelectorAll<HTMLElement>(OVERLAY_SEL);
  if (!overlays.length) return;

  const target = e.target instanceof Element ? e.target : null;
  if (!target || target.closest('input[type="range"]')) return;

  const t = e.touches[0];
  const dx = lastTouch.x - t.clientX;
  const dy = lastTouch.y - t.clientY;
  lastTouch.x = t.clientX;
  lastTouch.y = t.clientY;
  if (!dx && !dy) return;

  const top = overlays[overlays.length - 1];
  if (!top.contains(target)) {
    if (e.cancelable) e.preventDefault();
    return;
  }

  const totalDx = lastTouch.startX - t.clientX;
  const totalDy = lastTouch.startY - t.clientY;
  const axis: 'x' | 'y' = Math.abs(dy) >= Math.abs(dx) ? 'y' : 'x';
  const delta = axis === 'y' ? dy : dx;
  if (!delta) return;

  let hasScrollable = false;
  let cur: HTMLElement | null = target instanceof HTMLElement ? target : target.parentElement;
  while (cur) {
    if (isScrollable(cur, axis)) {
      hasScrollable = true;
      if (canScrollFurther(cur, axis, delta)) return;
    }
    if (cur === top) break;
    cur = cur.parentElement;
  }
  // Inside a scrollable list, ignore sub-4px landing jitter so a slight downward tremor does not cancel an upward scroll.
  if (hasScrollable && Math.hypot(totalDx, totalDy) < 4) return;
  if (e.cancelable) e.preventDefault();
}

if (typeof document !== 'undefined') {
  document.addEventListener('wheel', onWheel, { passive: false });
  document.addEventListener('touchstart', onTouchStart, { passive: true });
  document.addEventListener('touchmove', onTouchMove, { passive: false });
  document.addEventListener('touchend', onTouchEnd, { passive: true });
  document.addEventListener('touchcancel', onTouchEnd, { passive: true });
}

export {};
