// «Назад» closes what is open over the page — a track's ⋯ menu, a window, a question — before it goes back a page.
//
// What opens puts an entry of its own into the history (the same address, marked with it): the phone's back button,
// the browser's, a swipe take that entry away, and the one on top is closed instead of a page left. What is closed
// otherwise (tapped outside, a line of the menu chosen) takes its entry away itself — unless a line of the menu went
// to another page: `navigate` then puts the page in place of the entry (`router.tsx`), so no step back is left over.
import { useEffect, useRef } from 'react';

type Open = { token: number; close: () => void; stepBack: () => boolean };
type Marked = { idx?: number; dismiss?: number };

const open: Open[] = []; // what is open, the latest last
const queued = new Map<number, () => void>(); // opened while a step back is still on its way: put in after it
let ignore = 0; // steps back taken here, not by the listener: not a close
let next = 1;

/** The history entry is one of something open over the page, not a page. */
export const isDismissEntry = () => typeof (window.history.state as Marked | null)?.dismiss === 'number';

function mark(token: number) {
  const state = (window.history.state as Marked | null) ?? {};
  window.history.pushState({ ...state, dismiss: token, idx: (state.idx ?? 0) + 1 }, '', window.location.href);
}

if (typeof window !== 'undefined') {
  window.addEventListener('popstate', () => {
    if (ignore > 0) {
      ignore -= 1;
      if (ignore === 0) {
        const later = [...queued.values()];
        queued.clear();
        later.forEach((put) => put());
      }
      return;
    }
    const current = open.at(-1);
    // A mobile menu uses one history entry, regardless of which group is visible.
    if (current?.stepBack()) mark(current.token);
    else open.pop()?.close();
  });
}

/** While `on`, «назад» calls `onClose` instead of going back a page. */
export function useBackDismiss(on: boolean, onClose: () => void, onStepBack?: () => void) {
  const step = useRef(onStepBack);
  useEffect(() => { step.current = onStepBack; }, [onStepBack]);
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  }, [onClose]);
  useEffect(() => {
    if (!on) return;
    const entry: Open = {
      token: next++, close: () => close.current(),
      stepBack: () => {
        if (!step.current) return false;
        step.current();
        step.current = undefined;
        return true;
      },
    };
    open.push(entry);
    if (ignore > 0) queued.set(entry.token, () => mark(entry.token));
    else mark(entry.token);
    return () => {
      const at = open.indexOf(entry);
      if (at < 0) return; // closed by «назад»: its entry is gone already
      open.splice(at, 1);
      if (queued.delete(entry.token)) return; // never put in
      if ((window.history.state as Marked | null)?.dismiss === entry.token) {
        ignore += 1;
        window.history.back();
      }
    };
  }, [on]);
}
