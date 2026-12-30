import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';

type TopPull = {
  ready: (target: EventTarget | null) => boolean;
  move: (distance: number) => void;
  end: (distance: number, velocity: number) => void;
};

/** Let the browser handle ordinary scrolling. Take over a downward gesture that starts at the top. */
export function listenTopPull(element: HTMLElement, { ready, move, end }: TopPull) {
  let touch: {
    x: number;
    y: number;
    target: EventTarget | null;
    distance: number;
    pulling: boolean;
    lastY: number;
    lastTime: number;
    velocity: number;
  } | null = null;
  const release = (cancelled: boolean) => {
    const drag = touch;
    touch = null;
    if (drag?.pulling) {
      const recent = performance.now() - drag.lastTime <= 100 ? drag.velocity : 0;
      end(cancelled ? 0 : drag.distance, cancelled ? 0 : Math.max(0, recent));
    }
  };
  const start = (e: TouchEvent) => {
    if (e.touches.length !== 1) {
      release(true);
      return;
    }
    if (!ready(e.target)) return;
    const ownGesture = e.target instanceof Element
      ? e.target.closest('input, textarea, select, [contenteditable="true"], [data-pull-ignore], [role="dialog"]')
      : null;
    if (ownGesture && element.contains(ownGesture)) return;
    const { clientX: x, clientY: y } = e.touches[0];
    touch = { x, y, target: e.target, distance: 0, pulling: false, lastY: y, lastTime: performance.now(), velocity: 0 };
  };
  const drag = (e: TouchEvent) => {
    if (!touch) return;
    if (e.touches.length !== 1) {
      release(true);
      return;
    }
    const clientY = e.touches[0].clientY;
    const dx = Math.abs(e.touches[0].clientX - touch.x);
    const dy = clientY - touch.y;
    if (!touch.pulling) {
      if (dx < 5 && Math.abs(dy) < 5) return;
      if (dy <= dx || !ready(touch.target)) {
        touch = null;
        return;
      }
    }
    if (!e.cancelable) {
      release(true);
      return;
    }
    const now = performance.now();
    const dt = now - touch.lastTime;
    if (dt > 0) {
      const instant = (clientY - touch.lastY) / dt;
      touch.velocity = touch.pulling ? touch.velocity * 0.4 + instant * 0.6 : instant;
      touch.lastY = clientY;
      touch.lastTime = now;
    }
    e.preventDefault();
    touch.pulling = true;
    touch.distance = Math.max(0, dy);
    move(touch.distance);
  };
  const finish = (e: TouchEvent) => {
    if (touch?.pulling && e.cancelable) e.preventDefault();
    release(false);
  };
  const cancel = () => release(true);

  element.addEventListener('touchstart', start, { passive: true });
  element.addEventListener('touchmove', drag, { passive: false });
  element.addEventListener('touchend', finish);
  element.addEventListener('touchcancel', cancel);
  return () => {
    element.removeEventListener('touchstart', start);
    element.removeEventListener('touchmove', drag);
    element.removeEventListener('touchend', finish);
    element.removeEventListener('touchcancel', cancel);
  };
}

/** Swipe down on a mobile bottom sheet to dismiss it: grabbing the handle/header always drags,
 *  and pulling down while the scrollable body is at the top drags instead of scrolling behind. */
export function useSheetSwipeDismiss({
  enabled,
  sheetRef,
  scrollRef,
  backdropRef,
  onClose,
}: {
  enabled: boolean;
  sheetRef: RefObject<HTMLElement | null>;
  scrollRef: RefObject<HTMLElement | null>;
  backdropRef?: RefObject<HTMLElement | null>;
  onClose: () => void;
}) {
  const closeRef = useRef(onClose);
  useEffect(() => {
    closeRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    const sheet = sheetRef.current;
    if (!enabled || !sheet) return;
    let animation: Animation | null = null;
    let backdropAnim: Animation | null = null;
    let closing = false;
    const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const backdrop = backdropRef?.current ?? null;

    const setBackdropOpacity = (distance: number) => {
      if (!backdrop) return;
      const height = Math.max(240, sheet.offsetHeight || 360);
      backdrop.style.opacity = String(Math.max(0, 1 - distance / height));
    };

    const stop = listenTopPull(sheet, {
      ready: (target) => {
        if (closing || animation) return false;
        const scroller = scrollRef.current;
        if (scroller && target instanceof Node && scroller.contains(target)) {
          return scroller.scrollTop <= 1;
        }
        return true;
      },
      move: (distance) => {
        if (reduced()) return;
        sheet.style.animation = 'none';
        sheet.style.transform = `translateY(${distance}px)`;
        setBackdropOpacity(distance);
      },
      end: (distance, velocity) => {
        const threshold = Math.min(100, Math.max(64, (sheet.offsetHeight || 360) * 0.25));
        closing = distance >= threshold || (distance >= 28 && velocity >= 0.45);
        const finish = () => {
          animation = null;
          backdropAnim = null;
          if (closing) {
            closeRef.current();
          } else {
            sheet.style.transform = '';
            if (backdrop) backdrop.style.opacity = '';
          }
        };
        const from = sheet.style.transform;
        if (!from || reduced()) {
          finish();
          return;
        }
        const to = closing ? 'translateY(100%)' : 'translateY(0px)';
        sheet.style.transform = to;
        if (backdrop) {
          const fromOpacity = backdrop.style.opacity || '1';
          const toOpacity = closing ? '0' : '1';
          backdrop.style.opacity = toOpacity;
          backdropAnim = backdrop.animate([{ opacity: fromOpacity }, { opacity: toOpacity }], {
            duration: 180,
            easing: 'cubic-bezier(0.32, 0.72, 0, 1)',
          });
        }
        animation = sheet.animate([{ transform: from }, { transform: to }], {
          duration: 180,
          easing: 'cubic-bezier(0.32, 0.72, 0, 1)',
        });
        void animation.finished.then(finish, () => {});
      },
    });
    return () => {
      stop();
      animation?.cancel();
      backdropAnim?.cancel();
    };
  }, [enabled, sheetRef, scrollRef, backdropRef]);
}

export const PULL_SEARCH_THRESHOLD = 58;

export type PullSearchState = {
  pullSearchVisible: boolean;
  pullSearchArmed: boolean;
};

const pullSearchStack: Array<{ current: (() => void) | null }> = [];

function getPullSearchHandler(): (() => void) | null {
  for (let i = pullSearchStack.length - 1; i >= 0; i -= 1) {
    const fn = pullSearchStack[i].current;
    if (fn) return fn;
  }
  return null;
}

/** Register a pull-to-search callback invoked synchronously inside `touchend` when pulled past `PULL_SEARCH_THRESHOLD`. */
export function useRegisterPullSearch(onTrigger: (() => void) | null): void {
  const cbRef = useRef(onTrigger);
  useLayoutEffect(() => {
    cbRef.current = onTrigger;
  }, [onTrigger]);

  const active = onTrigger !== null;
  useEffect(() => {
    if (!active) return;
    const entry = cbRef;
    pullSearchStack.push(entry);
    return () => {
      const idx = pullSearchStack.indexOf(entry);
      if (idx !== -1) pullSearchStack.splice(idx, 1);
    };
  }, [active]);
}

export function attachPagePull(
  page: HTMLElement,
  onPullSearchState?: (state: PullSearchState) => void,
): () => void {
  let offset = 0;
  let frame = 0;
  let visible = false;
  let armed = false;

  const updateSearchState = (nextVisible: boolean, nextArmed: boolean) => {
    if (nextVisible === visible && nextArmed === armed) return;
    if (!armed && nextArmed && typeof navigator !== 'undefined') {
      navigator.vibrate?.(10);
    }
    visible = nextVisible;
    armed = nextArmed;
    onPullSearchState?.({ pullSearchVisible: visible, pullSearchArmed: armed });
  };

  const place = (distance: number) => {
    offset = distance;
    page.style.setProperty('--hm-page-pull', `${distance.toFixed(2)}px`);
    page.style.setProperty('--hm-page-pull-scale', `${(1 + distance / 220).toFixed(4)}`);
  };

  const reset = () => {
    page.removeAttribute('data-page-pulling');
    page.style.removeProperty('--hm-page-pull');
    page.style.removeProperty('--hm-page-pull-scale');
    offset = 0;
    updateSearchState(false, false);
  };

  const stop = listenTopPull(page, {
    ready: () => window.scrollY <= 1 && !frame,
    move: (distance) => {
      if (offset === 0) page.setAttribute('data-page-pulling', '');
      const limit = Math.min(window.innerHeight * 0.38, 240);
      const next = (limit * distance) / (limit + distance);
      place(next);
      const canSearch = getPullSearchHandler() !== null;
      updateSearchState(canSearch && next >= 14, canSearch && next >= PULL_SEARCH_THRESHOLD);
    },
    end: (distance) => {
      const from = offset;
      const trigger = distance > 0 && from >= PULL_SEARCH_THRESHOLD ? getPullSearchHandler() : null;
      if (trigger) {
        // Reset synchronously inside touchend so focus priming opens the iOS/Android keyboard on the first gesture.
        reset();
        trigger();
        return;
      }
      updateSearchState(false, false);
      if (from <= 0) {
        reset();
        return;
      }
      const started = performance.now();
      const bounce = (time: number) => {
        const progress = Math.min(1, (time - started) / 190);
        if (progress === 1) {
          frame = 0;
          reset();
          return;
        }
        place(from * (1 - progress) ** 3);
        frame = requestAnimationFrame(bounce);
      };
      frame = requestAnimationFrame(bounce);
    },
  });

  return () => {
    stop();
    cancelAnimationFrame(frame);
    reset();
  };
}

/** Stretch the space below the page bar so the controls and any artwork behind them stay in place. */
export function usePagePull(ref: RefObject<HTMLElement | null>, enabled: boolean, route: string): PullSearchState {
  const [pullSearch, setPullSearch] = useState<PullSearchState>({
    pullSearchVisible: false,
    pullSearchArmed: false,
  });

  useEffect(() => {
    const page = ref.current;
    if (!page || !enabled || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    return attachPagePull(page, setPullSearch);
  }, [ref, enabled, route]);

  return enabled ? pullSearch : { pullSearchVisible: false, pullSearchArmed: false };
}
