/** Maps vertical mouse-wheel scrolling to horizontal strips on desktop without requiring Shift.
 * Passes through to normal vertical page scrolling at the left/right edges, on horizontal trackpad
 * gestures, with modifier keys held, or inside vertically scrollable panes. */
export function installHorizontalWheel(): () => void {
  const onWheel = (e: WheelEvent) => {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
    if (e.deltaY === 0 || Math.abs(e.deltaX) >= Math.abs(e.deltaY)) return;
    let el = e.target instanceof Element ? e.target : null;
    while (el && el !== document.body && el !== document.documentElement) {
      const style = getComputedStyle(el);
      const canX = (style.overflowX === 'auto' || style.overflowX === 'scroll') && el.scrollWidth > el.clientWidth + 2;
      const canY = (style.overflowY === 'auto' || style.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 4;
      if (canY) return;
      if (canX) {
        const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaMode === 2 ? e.deltaY * el.clientWidth : e.deltaY;
        const hasRoom = dy < 0 ? el.scrollLeft > 1 : el.scrollLeft + el.clientWidth < el.scrollWidth - 1;
        if (hasRoom) {
          e.preventDefault();
          el.scrollLeft += dy;
        }
        return;
      }
      el = el.parentElement;
    }
  };
  document.addEventListener('wheel', onWheel, { passive: false });
  return () => document.removeEventListener('wheel', onWheel);
}
