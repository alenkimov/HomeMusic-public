import { useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import {
  finishQueueSwipeFlight,
  useQueueSwipeFeedback,
  type QueueSwipeFlight,
} from '../lib/queueSwipeFeedback';
import { Cover } from './ui';

function FlightItem({ flight }: { flight: QueueSwipeFlight }) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = ref.current;
    let done = false;
    const complete = () => {
      if (done) return;
      done = true;
      finishQueueSwipeFlight(flight.id);
    };

    const midX = (flight.sx + flight.tx) / 2 + (flight.arcRight ? 26 : -26);
    const midY = Math.min(flight.sy, flight.ty) - 26;

    const anim =
      el && typeof el.animate === 'function'
        ? el.animate(
            [
              {
                transform: `translate3d(${flight.sx}px, ${flight.sy}px, 0) scale(1) rotate(0deg)`,
                opacity: 1,
              },
              {
                transform: `translate3d(${midX}px, ${midY}px, 0) scale(0.92) rotate(${flight.arcRight ? 6 : -6}deg)`,
                opacity: 0.96,
                offset: 0.45,
              },
              {
                transform: `translate3d(${flight.tx}px, ${flight.ty}px, 0) scale(0.42) rotate(${flight.arcRight ? 12 : -12}deg)`,
                opacity: 0.18,
              },
            ],
            { duration: 420, easing: 'cubic-bezier(0.22, 1, 0.36, 1)', fill: 'forwards' },
          )
        : null;

    if (anim) anim.onfinish = complete;
    const timer = window.setTimeout(complete, 450);
    return () => {
      done = true;
      window.clearTimeout(timer);
      anim?.cancel();
    };
  }, [flight]);

  return (
    <div
      ref={ref}
      className="fixed left-0 top-0 will-change-transform"
      style={{ transform: `translate3d(${flight.sx}px, ${flight.sy}px, 0)` }}
    >
      <Cover src={flight.coverSrc} size={44} className="rounded-lg shadow-2xl ring-2 ring-accent" />
    </div>
  );
}

/** Compositor-only portal overlay animating swiped track covers along an arc into the MiniPlayer. */
export function QueueSwipeOverlay() {
  const { flights } = useQueueSwipeFeedback();
  if (!flights.length || typeof document === 'undefined' || !document.body) return null;
  return createPortal(
    <div aria-hidden="true" className="pointer-events-none fixed inset-0 z-50 overflow-hidden">
      {flights.map((flight) => (
        <FlightItem key={flight.id} flight={flight} />
      ))}
    </div>,
    document.body,
  );
}
