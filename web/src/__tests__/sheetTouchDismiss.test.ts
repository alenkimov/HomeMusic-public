import { describe, expect, it, vi } from 'vitest';
import { listenTopPull } from '../lib/topPull';

class FakeEl extends EventTarget {
  parentElement: FakeEl | null = null;
  scrollTop = 0;
  scrollHeight = 0;
  clientHeight = 0;
  scrollLeft = 0;
  scrollWidth = 0;
  clientWidth = 0;
  overflowY = 'visible';
  overflowX = 'visible';
  tag = 'div';
  attrs: Record<string, string> = {};
  children: FakeEl[] = [];

  append(child: FakeEl) {
    child.parentElement = this;
    this.children.push(child);
    return child;
  }

  contains(node: unknown): boolean {
    let cur = node as FakeEl | null;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentElement;
    }
    return false;
  }

  closest(sel: string): FakeEl | null {
    const parts = sel.split(',').map((s) => s.trim());
    const walk = (el: FakeEl | null): FakeEl | null => {
      let cur = el;
      while (cur) {
        for (const p of parts) {
          if (p === 'input[type="range"]' && cur.tag === 'input' && cur.attrs.type === 'range') return cur;
          if (p === '[role="dialog"]' && cur.attrs.role === 'dialog') return cur;
          if (p === '[data-pull-ignore]' && 'data-pull-ignore' in cur.attrs) return cur;
        }
        cur = cur.parentElement;
      }
      return null;
    };
    return walk(this);
  }
}

function touchEvt(type: string, target: EventTarget, clientX: number, clientY: number) {
  const ev = new Event(type, { bubbles: true, cancelable: true }) as Event & {
    touches: { clientX: number; clientY: number }[];
  };
  Object.defineProperty(ev, 'target', { value: target, configurable: true });
  ev.touches = type === 'touchend' || type === 'touchcancel' ? [] : [{ clientX, clientY }];
  return ev;
}

function setGlobal(key: string, value: unknown): void {
  Reflect.set(globalThis, key, value);
}

function asHtmlEl(el: FakeEl): HTMLElement {
  return Object.assign(el) as HTMLElement;
}

describe('listenTopPull for bottom sheets', () => {
  it('drags down from header even when body list is scrolled, and reports distance + velocity', () => {
    const prevElement = globalThis.Element;
    const prevNode = globalThis.Node;
    setGlobal('Element', FakeEl);
    setGlobal('Node', FakeEl);
    try {
      const sheet = new FakeEl();
      const header = sheet.append(new FakeEl());
      const list = sheet.append(new FakeEl());
      list.scrollTop = 120;

      const moves: number[] = [];
      const onEnd = vi.fn();
      const stop = listenTopPull(asHtmlEl(sheet), {
        ready: (target) => !(target instanceof Node && list.contains(target)) || list.scrollTop <= 1,
        move: (d) => moves.push(d),
        end: onEnd,
      });

      // Pulling on scrolled list does not trigger dismiss
      sheet.dispatchEvent(touchEvt('touchstart', list, 100, 300));
      sheet.dispatchEvent(touchEvt('touchmove', list, 100, 380));
      sheet.dispatchEvent(touchEvt('touchend', list, 100, 380));
      expect(moves).toEqual([]);
      expect(onEnd).not.toHaveBeenCalled();

      // Pulling on header DOES trigger dismiss even though list.scrollTop === 120
      sheet.dispatchEvent(touchEvt('touchstart', header, 100, 200));
      const moveEv = touchEvt('touchmove', header, 100, 290);
      sheet.dispatchEvent(moveEv);
      expect(moveEv.defaultPrevented).toBe(true);
      sheet.dispatchEvent(touchEvt('touchend', header, 100, 290));

      expect(moves).toEqual([90]);
      expect(onEnd).toHaveBeenCalledTimes(1);
      expect(onEnd.mock.calls[0][0]).toBe(90);

      stop();
    } finally {
      globalThis.Element = prevElement;
      globalThis.Node = prevNode;
    }
  });
});

describe('scrollTrap touch containment on mobile overlays', () => {
  it('blocks touch scrolling on backdrop, non-scrollable header, and top boundary while allowing inner scroll and range sliders', async () => {
    const prevDoc = globalThis.document;
    const prevEl = globalThis.Element;
    const prevHtmlEl = globalThis.HTMLElement;
    const prevGCS = globalThis.getComputedStyle;

    const fakeDoc = new EventTarget() as EventTarget & {
      querySelectorAll: (sel: string) => FakeEl[];
    };
    const dialog = new FakeEl();
    dialog.attrs.role = 'dialog';
    const backdrop = dialog.append(new FakeEl());
    const header = dialog.append(new FakeEl());
    const list = dialog.append(new FakeEl());
    list.overflowY = 'auto';
    list.clientHeight = 300;
    list.scrollHeight = 700;
    list.scrollTop = 0;
    const slider = dialog.append(new FakeEl());
    slider.tag = 'input';
    slider.attrs.type = 'range';

    fakeDoc.querySelectorAll = () => [dialog];

    setGlobal('document', fakeDoc);
    setGlobal('Element', FakeEl);
    setGlobal('HTMLElement', FakeEl);
    setGlobal('getComputedStyle', (el: FakeEl) => ({
      overflowY: el.overflowY,
      overflowX: el.overflowX,
    }));

    try {
      vi.resetModules();
      await import('../lib/scrollTrap');

      // 1. Touch dragging backdrop is prevented (no background playlist scroll)
      fakeDoc.dispatchEvent(touchEvt('touchstart', backdrop, 100, 100));
      const backdropMove = touchEvt('touchmove', backdrop, 100, 140);
      fakeDoc.dispatchEvent(backdropMove);
      expect(backdropMove.defaultPrevented).toBe(true);
      fakeDoc.dispatchEvent(touchEvt('touchend', backdrop, 100, 140));

      // 2. Touch dragging non-scrollable header is prevented
      fakeDoc.dispatchEvent(touchEvt('touchstart', header, 100, 200));
      const headerMove = touchEvt('touchmove', header, 100, 230);
      fakeDoc.dispatchEvent(headerMove);
      expect(headerMove.defaultPrevented).toBe(true);
      fakeDoc.dispatchEvent(touchEvt('touchend', header, 100, 230));

      // 3. Touch pulling DOWN on list at scrollTop=0 is prevented (no background scroll)
      fakeDoc.dispatchEvent(touchEvt('touchstart', list, 100, 300));
      const pullDown = touchEvt('touchmove', list, 100, 320);
      fakeDoc.dispatchEvent(pullDown);
      expect(pullDown.defaultPrevented).toBe(true);
      fakeDoc.dispatchEvent(touchEvt('touchend', list, 100, 320));

      // 4. Touch scrolling UP (finger moves up, revealing items below) on list is ALLOWED
      fakeDoc.dispatchEvent(touchEvt('touchstart', list, 100, 300));
      const scrollDown = touchEvt('touchmove', list, 100, 260);
      fakeDoc.dispatchEvent(scrollDown);
      expect(scrollDown.defaultPrevented).toBe(false);
      fakeDoc.dispatchEvent(touchEvt('touchend', list, 100, 260));

      // 5. Touch dragging range slider inside Player modal is ALLOWED
      fakeDoc.dispatchEvent(touchEvt('touchstart', slider, 50, 500));
      const sliderMove = touchEvt('touchmove', slider, 150, 500);
      fakeDoc.dispatchEvent(sliderMove);
      expect(sliderMove.defaultPrevented).toBe(false);
      fakeDoc.dispatchEvent(touchEvt('touchend', slider, 150, 500));
    } finally {
      globalThis.document = prevDoc;
      globalThis.Element = prevEl;
      globalThis.HTMLElement = prevHtmlEl;
      globalThis.getComputedStyle = prevGCS;
    }
  });
});
