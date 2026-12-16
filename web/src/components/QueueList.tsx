import { memo, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react';
import { tracksWord } from '../lib/format';
import { getListenState, moveInQueue, moveManualQueue, playManualQueueAt, playQueueAt, removeFromQueue, useListen } from '../lib/listen';
import { toggleAutoplay } from '../lib/listenQueue';
import { isUpload, type ListenTrack } from '../lib/listenTrack';
import { removeManualQueue } from '../lib/manualQueue';
import { useHubReachable } from '../lib/reach';
import { trackMenuProps } from '../lib/trackMenu';
import { Icon } from './Icon';
import { TrackCell } from './Track';
import { TrackMenuButton, menuTrackOf } from './TrackMenu';
import { VirtualRows, scrollContainer } from './VirtualRows';
import { IconButton, cx } from './ui';

type QueueRow =
  | { key: string; section: 'heading'; label: string; shuffle?: boolean; autoplay?: boolean }
  | { key: string; section: 'manual'; track: ListenTrack; manualKey: string }
  | { key: string; section: 'current' | 'automatic'; track: ListenTrack; index: number };

const rowKey = (row: QueueRow) => row.key;
const rowHeight = (row: QueueRow) => row.section === 'heading' ? 32 : 60;

/** The queue gives playback the full list and mounts only the rows near the viewport. Dragging previews the new
 * order in the view. Playback and the shared manual queue receive the move once, when the row is dropped. */
export const QueueList = memo(function QueueList({ queue, index, onWave, shuffle }: {
  queue: readonly ListenTrack[]; index: number; onWave: boolean; shuffle: boolean;
}) {
  const manual = useListen((s) => s.manualQueue);
  const autoplay = useListen((s) => s.autoplay);
  const repeat = useListen((s) => s.repeat);
  const canMoveManual = useHubReachable() && manual.every((entry) => entry.id != null);
  const ids = useRef(new WeakMap<ListenTrack, number>());
  const lastId = useRef(0);
  const cancelDrag = useRef<(() => void) | null>(null);
  const [drag, setDrag] = useState<{ key: string; from: number; to: number } | null>(null);
  useEffect(() => () => cancelDrag.current?.(), []);

  const rows = useMemo(() => {
    const seen = new Map<number, number>();
    const inList = (track: ListenTrack, at: number): QueueRow => {
      let id = ids.current.get(track);
      if (id === undefined) ids.current.set(track, (id = ++lastId.current));
      const occurrence = seen.get(id) ?? 0;
      seen.set(id, occurrence + 1);
      return { key: `${id}:${occurrence}`, section: at === index ? 'current' : 'automatic', track, index: at };
    };
    const out: QueueRow[] = [];
    if (queue[index]) out.push(inList(queue[index], index));
    if (manual.length) {
      out.push({ key: 'manual-heading', section: 'heading', label: `Ручная очередь · ${tracksWord(manual.length)}` });
      for (const { key, track } of manual) out.push({ key: `manual:${key}`, section: 'manual', track, manualKey: key });
    }
    const following = queue.slice(index + 1);
    const ownFollowing = following.filter((t) => !t.autoplay);
    const autoFollowing = following.filter((t) => !!t.autoplay);
    if (onWave || ownFollowing.length > 0) {
      const label = onWave ? 'Далее · подбирается на ходу' : `${shuffle ? 'Вперемешку' : 'Далее'} · ${tracksWord(ownFollowing.length)}`;
      out.push({ key: 'automatic-heading', section: 'heading', label, shuffle: shuffle && !onWave });
    }
    let autoHeadingAdded = false;
    for (let at = index + 1; at < queue.length; at++) {
      const t = queue[at];
      if (!onWave && t.autoplay && !autoHeadingAdded) {
        autoHeadingAdded = true;
        out.push({ key: 'autoplay-heading', section: 'heading', label: `Автовоспроизведение · ${t.autoplay.label}`, autoplay: true });
      }
      out.push(inList(t, at));
    }
    if (!onWave && autoFollowing.length === 0 && autoplay && repeat === 'off' && queue.length > 0) {
      out.push({ key: 'autoplay-hint', section: 'heading', label: 'После списка включатся похожие треки', autoplay: true });
    }
    return out;
  }, [autoplay, index, manual, onWave, queue, repeat, shuffle]);

  const preview = useMemo(() => {
    if (!drag || drag.from === drag.to) return rows;
    const source = rows[drag.from];
    if (source?.key !== drag.key || source.section !== rows[drag.to]?.section) return rows;
    const out = rows.slice();
    out.splice(drag.from, 1);
    out.splice(drag.to, 0, source);
    return out;
  }, [rows, drag]);

  const grab = (e: ReactPointerEvent, from: number) => {
    const element = e.currentTarget.closest('ul');
    const item = rows[from];
    if (!element || (item?.section !== 'manual' && item?.section !== 'automatic') || cancelDrag.current || e.button !== 0) return;
    e.preventDefault();
    const list = element;
    const source = item;
    const pointer = e.pointerId;
    list.setPointerCapture(pointer);
    const viewport = scrollContainer(list);
    const scroller = viewport ?? window;
    let x = e.clientX;
    let y = e.clientY;
    let to = from;
    let frame = 0;
    setDrag({ key: source.key, from, to });

    function update() {
      frame = 0;
      const box = viewport?.getBoundingClientRect();
      const top = Math.max(0, box?.top ?? 0);
      const bottom = Math.min(window.innerHeight, box?.bottom ?? window.innerHeight);
      const edge = Math.min(56, (bottom - top) / 3);
      const distance = y < top + edge ? y - top - edge : Math.max(0, y - bottom + edge);
      const previous = viewport?.scrollTop ?? window.scrollY;
      if (distance) scroller.scrollBy(0, Math.max(-20, Math.min(20, distance)));

      const { left, right } = list.getBoundingClientRect();
      const hit = document.elementFromPoint(Math.max(left + 1, Math.min(right - 1, x)), Math.max(top + 1, Math.min(bottom - 1, y)))
        ?.closest<HTMLElement>('[data-queue-row]');
      const at = hit && list.contains(hit) ? Number(hit.dataset.queueRow) : -1;
      if (at !== to && rows[at]?.section === source.section) {
        to = at;
        setDrag({ key: source.key, from, to });
      }
      if ((viewport?.scrollTop ?? window.scrollY) !== previous) frame = requestAnimationFrame(update);
    }

    function move(ev: PointerEvent) {
      if (ev.pointerId !== pointer) return;
      ({ clientX: x, clientY: y } = ev);
      if (!frame) frame = requestAnimationFrame(update);
    }

    function end(ev: PointerEvent) {
      if (ev.pointerId !== pointer) return;
      if (ev.type === 'pointerup' && frame) { cancelAnimationFrame(frame); update(); }
      cleanup();
      setDrag(null);
      if (ev.type !== 'pointerup' || to === from) return;
      const target = rows[to];
      if (source.section === 'manual' && target.section === 'manual') void moveManualQueue(source.manualKey, target.manualKey);
      if (source.section === 'automatic' && target.section === 'automatic') {
        const current = getListenState();
        if (current.queue === queue && current.index === index) moveInQueue(source.index, target.index);
      }
    }

    function cleanup() {
      cancelAnimationFrame(frame);
      if (list.hasPointerCapture(pointer)) list.releasePointerCapture(pointer);
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', end);
      window.removeEventListener('pointercancel', end);
      cancelDrag.current = null;
    }

    cancelDrag.current = cleanup;
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', end);
    window.addEventListener('pointercancel', end);
  };

  const render = (row: QueueRow, at: number) => {
    if (row.section === 'heading') return (
      <div className="flex h-full items-center gap-1.5 pb-1 pt-3 text-xs text-muted">
        {row.shuffle && <Icon name="shuffle" size={13} />}
        {row.autoplay && <Icon name="wave" size={13} className="text-accent" />}
        {row.label}
      </div>
    );
    const { track } = row;
    const current = row.section === 'current';
    const play = () => row.section === 'manual' ? playManualQueueAt(row.manualKey) : playQueueAt(row.index);
    const remove = () => row.section === 'manual' ? void removeManualQueue([row.manualKey]) : removeFromQueue(row.index);
    const menu = isUpload(track) ? null : menuTrackOf(track);
    const extra = current ? undefined : [{ icon: 'x' as const, label: 'Убрать из очереди', shortcut: 'Del', onClick: remove }];
    return (
      <div data-queue-row={at} {...(menu ? trackMenuProps(menu, extra, true) : {})} className={cx('flex h-full items-center gap-1 rounded-lg', drag?.key === row.key && 'bg-fg/10')}>
        <button type="button" onClick={play} className="flex min-w-0 flex-1 items-center gap-3 py-1.5 text-left" aria-label={`Слушать «${track.title}»`}>
          <TrackCell track={{ title: track.title, cover: track.cover_small_url || track.cover_url, identity: track }} playing={current}
            sub={<span className="flex items-center gap-1">
              {(track.rec || track.autoplay) && <span title={track.autoplay ? 'Автовоспроизведение' : 'Рекомендация'} className="shrink-0 text-accent"><Icon name={track.autoplay ? 'wave' : 'sparkle'} size={12} /></span>}
              <span className="truncate">{track.artist}</span>
            </span>} />
        </button>
        {menu && <TrackMenuButton track={menu} extra={extra} inPlayer className="w-9" />}
        {!current && <>
          <IconButton icon="x" label="Убрать из очереди" onClick={remove} size={18} className="w-9 text-muted" />
          {(row.section !== 'manual' || canMoveManual) && <span role="button" aria-label={`Перетащить «${track.title}»`} title="Перетащить"
            onPointerDown={(e) => { e.stopPropagation(); grab(e, at); }} className="-mr-2 flex h-11 w-9 shrink-0 cursor-grab touch-none items-center justify-center text-muted hover:text-fg active:cursor-grabbing">
            <Icon name="grip" size={18} />
          </span>}
        </>}
      </div>
    );
  };

  return (
    <div>
      {!onWave && (
        <label className="mb-2 flex cursor-pointer items-center justify-between gap-3 rounded-lg bg-fg/[0.04] px-3 py-2 text-xs text-muted hover:bg-fg/[0.07]">
          <span className="flex min-w-0 items-center gap-2">
            <Icon name="wave" size={14} className={autoplay ? 'shrink-0 text-accent' : 'shrink-0 text-muted'} />
            <span className="truncate font-medium text-fg">Автовоспроизведение похожих</span>
          </span>
          <input
            type="checkbox"
            role="switch"
            aria-label="Автовоспроизведение похожих треков"
            checked={autoplay}
            onChange={(e) => toggleAutoplay(e.currentTarget.checked)}
            className="hm-switch shrink-0"
          />
        </label>
      )}
      <VirtualRows items={preview} rowKey={rowKey} render={render} rowHeight={rowHeight} nested overscan={1} className={cx(drag && 'select-none')} />
    </div>
  );
});
