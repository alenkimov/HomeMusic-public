import { useEffect, useSyncExternalStore, type RefObject } from 'react';

const STORAGE_KEY = 'hm-pill-wave';
const pillWaveEvents = new EventTarget();

const OFFSCREEN_MARGIN = 60;
const VELOCITY_IMPULSE = 0.65;
const VELOCITY_MAX = 40;
const VELOCITY_DAMPING = 0.86;
const VELOCITY_STOP = 0.08;
const MAX_AMP_PX = 3.5;

export function getPillWaveEnabled(): boolean {
  try {
    if (typeof localStorage === 'undefined') return false;
    const raw = localStorage.getItem(STORAGE_KEY);
    return raw === '1' || raw === 'true';
  } catch (err) {
    console.debug('pillWave storage skipped', err);
    return false;
  }
}

export function setPillWaveEnabled(on: boolean): void {
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(STORAGE_KEY, on ? '1' : '0');
    }
  } catch (err) {
    console.debug('pillWave storage skipped', err);
  }
  pillWaveEvents.dispatchEvent(new Event('change'));
}

export function usePillWaveEnabled(): boolean {
  return useSyncExternalStore(
    (cb) => {
      pillWaveEvents.addEventListener('change', cb);
      return () => pillWaveEvents.removeEventListener('change', cb);
    },
    getPillWaveEnabled,
    () => false,
  );
}

function clearScrollerTransforms(scroller: HTMLElement): void {
  const children = scroller.children;
  for (let i = 0; i < children.length; i += 1) {
    const child = children[i];
    if (child instanceof HTMLElement && child.style.transform) {
      child.style.transform = '';
    }
  }
}

/** Pure-DOM coupled rope/train wave on horizontal pill scrollers (compositor-only, 0 idle rAF). */
export function usePillWaveScroll(scrollerRef: RefObject<HTMLElement | null>, enabled: boolean): void {
  useEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller) return;

    const reducedMotion =
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    if (!enabled || reducedMotion || typeof requestAnimationFrame !== 'function') {
      clearScrollerTransforms(scroller);
      return;
    }

    let lastScrollLeft = scroller.scrollLeft;
    let vel = 0;
    let rafId: number | null = null;
    const transformed = new Set<HTMLElement>();

    const resetTransformed = () => {
      for (const el of transformed) {
        if (el.isConnected) el.style.transform = '';
      }
      transformed.clear();
    };

    const tick = () => {
      rafId = null;
      vel *= VELOCITY_DAMPING;

      if (Math.abs(vel) <= VELOCITY_STOP) {
        vel = 0;
        resetTransformed();
        return;
      }

      const scrollLeft = scroller.scrollLeft;
      const minX = scrollLeft - OFFSCREEN_MARGIN;
      const maxX = scrollLeft + scroller.clientWidth + OFFSCREEN_MARGIN;
      const children = scroller.children;
      const visible: Array<{ el: HTMLElement; idx: number }> = [];
      const toClear: HTMLElement[] = [];

      // Batch all geometry reads before mutating child transforms.
      for (let i = 0; i < children.length; i += 1) {
        const child = children[i];
        if (!(child instanceof HTMLElement)) continue;
        const left = child.offsetLeft;
        const right = left + child.offsetWidth;
        if (right >= minX && left <= maxX) {
          visible.push({ el: child, idx: i });
        } else if (transformed.has(child)) {
          toClear.push(child);
        }
      }

      for (let i = 0; i < toClear.length; i += 1) {
        const el = toClear[i];
        el.style.transform = '';
        transformed.delete(el);
      }

      const amp = Math.min(MAX_AMP_PX, Math.abs(vel) * 0.22);
      for (let i = 0; i < visible.length; i += 1) {
        const { el, idx } = visible[i];
        const theta = idx * 0.85 - scrollLeft * 0.045;
        const dy = Math.sin(theta) * amp;
        const deg = Math.cos(theta) * amp * 0.55;
        el.style.transform = `translate3d(0, ${dy.toFixed(2)}px, 0) rotate(${deg.toFixed(2)}deg)`;
        transformed.add(el);
      }

      rafId = requestAnimationFrame(tick);
    };

    const onScroll = () => {
      const cur = scroller.scrollLeft;
      const dx = cur - lastScrollLeft;
      lastScrollLeft = cur;
      if (dx === 0) return;

      vel = Math.max(-VELOCITY_MAX, Math.min(VELOCITY_MAX, vel + dx * VELOCITY_IMPULSE));
      if (rafId === null && Math.abs(vel) > VELOCITY_STOP) {
        rafId = requestAnimationFrame(tick);
      }
    };

    scroller.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      scroller.removeEventListener('scroll', onScroll);
      if (rafId !== null && typeof cancelAnimationFrame === 'function') {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      resetTransformed();
    };
  }, [scrollerRef, enabled]);
}
