import { useEffect, useRef, useState, type HTMLAttributes } from 'react';
import { scrollContainer } from '../components/VirtualRows';
import { edgeSpeed } from './playlistOrder';

type Drag = { path: string; to: number; dy: number };
type Gesture = {
  pointer: number; from: number; start: number; y: number; frame: number;
  threshold: number; touch: boolean; lastTo: number; update: () => number;
};

function hapticTap(ms: number): void {
  try {
    navigator.vibrate?.(ms);
  } catch {
    /* Vibration API blocked or unsupported. */
  }
}

// Keep the click target intact until the pointer has actually moved. On touch,
// only artwork opts out of vertical scrolling. Holding still opens the usual menu.
export function usePinDrag(pins: string[], height: number, move: (from: number, to: number) => void) {
  const [drag, setDrag] = useState<Drag>();
  const [dragSig, setDragSig] = useState(() => JSON.stringify(pins));
  const gesture = useRef<Gesture | null>(null);
  const dragged = useRef(false);
  const end = () => {
    if (gesture.current) cancelAnimationFrame(gesture.current.frame);
    gesture.current = null;
    setDrag(undefined);
  };
  const signature = JSON.stringify(pins);
  if (signature !== dragSig) {
    setDragSig(signature);
    if (drag !== undefined) setDrag(undefined);
  }
  useEffect(() => {
    const escape = (e: KeyboardEvent) => { if (e.key === 'Escape' && gesture.current) end(); };
    window.addEventListener('keydown', escape);
    window.addEventListener('blur', end);
    return () => {
      if (gesture.current) cancelAnimationFrame(gesture.current.frame);
      gesture.current = null;
      window.removeEventListener('keydown', escape);
      window.removeEventListener('blur', end);
    };
  }, [signature]);

  const handlers: HTMLAttributes<HTMLDivElement> = {
    onPointerDownCapture(e) {
      if (!e.isPrimary || e.button !== 0 || gesture.current) return;
      dragged.current = false;
      const target = e.target as Element;
      const row = target.closest<HTMLElement>('[data-pin-index]');
      const control = target.closest('a,button');
      if (!row || !control || control.matches('button:not([data-menu-cover])')) return;
      const touch = e.pointerType !== 'mouse';
      if (touch && !target.closest('[data-menu-cover]')) return;
      const list = e.currentTarget;
      const from = Number(row.dataset.pinIndex);
      const offset = e.clientY - row.getBoundingClientRect().top;
      control.setPointerCapture(e.pointerId);
      const active: Gesture = {
        pointer: e.pointerId, from, y: e.clientY, start: e.clientY, frame: 0, threshold: touch ? 11 : 5, touch, lastTo: from,
        update() {
          const y = Math.max(0, Math.min((pins.length - 1) * height, active.y - list.getBoundingClientRect().top - offset));
          const to = Math.round(y / height);
          const dy = Math.round(y - from * height);
          if (active.touch && dragged.current && to !== active.lastTo) {
            active.lastTo = to;
            hapticTap(6);
          }
          setDrag((prev) => prev?.dy === dy && prev.to === to ? prev : { path: pins[from], to, dy });
          return to;
        },
      };
      gesture.current = active;
    },
    onPointerMoveCapture(e) {
      const active = gesture.current;
      if (active?.pointer !== e.pointerId) return;
      active.y = e.clientY;
      if (dragged.current) { active.update(); return; }
      if (Math.abs(active.y - active.start) < active.threshold) return;
      if (document.querySelector('[role=menu]')) return end();
      dragged.current = true;
      if (active.touch) hapticTap(10);
      active.update();
      const pane = scrollContainer(e.currentTarget);
      const style = getComputedStyle(document.documentElement);
      const chrome = (parseFloat(style.getPropertyValue('--tabbar-h')) || 0) + (parseFloat(style.getPropertyValue('--player-h')) || 0);
      let last = performance.now();
      const tick = (now: number) => {
        if (gesture.current !== active) return;
        const rect = pane?.getBoundingClientRect();
        const speed = edgeSpeed(active.y, rect?.top ?? 0, rect?.bottom ?? innerHeight - chrome);
        if (speed) {
          (pane ?? window).scrollBy(0, speed * Math.min(now - last, 32));
          active.update();
        }
        last = now;
        active.frame = requestAnimationFrame(tick);
      };
      active.frame = requestAnimationFrame(tick);
    },
    onPointerUpCapture(e) {
      const active = gesture.current;
      if (active?.pointer !== e.pointerId) return;
      if (dragged.current) {
        active.y = e.clientY;
        move(active.from, active.update());
      }
      end();
    },
    onPointerCancelCapture: end,
    onLostPointerCapture: end,
    onDragStartCapture(e) {
      if ((e.target as Element).closest('[data-pin-index]')) e.preventDefault();
    },
    onClickCapture(e) {
      if (!dragged.current || !e.detail) return;
      dragged.current = false;
      e.preventDefault();
      e.stopPropagation();
    },
  };
  return { drag, handlers };
}
