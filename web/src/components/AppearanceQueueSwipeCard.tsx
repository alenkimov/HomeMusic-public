import { useEffect, useRef, useState, type RefObject } from 'react';
import { setQueueSwipeStyle, useQueueSwipeStyle, type QueueSwipeStyle } from '../lib/appearance';
import { prefersReducedMotion } from '../lib/queueSwipeFeedback';
import { Icon } from './Icon';
import { SwipeRow, type SwipeActionContext } from './SwipeRow';
import { cx } from './ui';

const SWIPE_STYLE_OPTIONS: ReadonlyArray<{ value: QueueSwipeStyle; label: string; subtitle: string }> = [
  { value: 'fly', label: 'Полёт в ⏭', subtitle: 'Обложка летит дугой в кнопку ⏭ со счётчиком' },
  { value: 'stack', label: 'Стопка у ⏭', subtitle: 'Полёт обложки и живой корешок очереди у ⏭' },
  { value: 'undo', label: 'Отклик с отменой', subtitle: 'Улёт строки и кнопка «Отменить» в плеере' },
];

const DEMO_TRACKS = [
  { title: 'Ночной экспресс', artist: 'Спутник-7', tint: 'from-[#42d675] to-[#1b7a42]' },
  { title: 'Огни проспекта', artist: 'Северный ветер', tint: 'from-[#65aeff] to-[#285ea8]' },
  { title: 'Тёплая плёнка', artist: 'Винил-клуб', tint: 'from-[#ff914d] to-[#a84819]' },
] as const;

interface DemoEntry { id: number; title: string; tint: string; front: boolean; }
interface DemoFlight { id: number; sx: number; sy: number; tx: number; ty: number; arcRight: boolean; tint: string; front: boolean; title: string; total: number; }
interface DemoNotice { id: number; front: boolean; title: string; total: number; tint: string; entryId?: number; }

function QueueSwipeMiniPreview({ mode }: { mode: QueueSwipeStyle }) {
  return (
    <div className="flex h-24 w-full flex-col justify-between rounded-xl border border-line/50 bg-[#0e0e11] p-2">
      <div className="relative flex items-center gap-1.5 rounded-lg bg-white/[0.04] px-2 py-1.5">
        <span className={cx('size-4 shrink-0 rounded bg-gradient-to-br from-[#42d675] to-[#1b7a42]', mode === 'undo' && 'translate-x-2 opacity-45')} />
        <span className={cx('flex min-w-0 flex-1 flex-col gap-0.5', mode === 'undo' && 'translate-x-2 opacity-45')}>
          <span className="h-1.5 w-14 rounded-full bg-fg/25" />
          <span className="h-1 w-9 rounded-full bg-fg/12" />
        </span>
        {(mode === 'fly' || mode === 'stack') && (
          <span aria-hidden="true" className="absolute right-5 top-3 size-3.5 rounded border border-accent/70 bg-accent/25 shadow" />
        )}
      </div>
      <div className="flex items-center justify-between gap-1.5 rounded-lg bg-raised px-2 py-1.5">
        <span className="flex min-w-0 items-center gap-1.5">
          <span className="size-4 shrink-0 rounded bg-fg/15" />
          <span className="h-1.5 w-12 rounded-full bg-accent/75" />
        </span>
        {mode === 'undo' ? (
          <span className="flex items-center gap-1">
            <span className="rounded bg-accent/18 px-1 py-0.5 text-[8px] font-semibold text-accent">Следующим</span>
            <span className="rounded-full bg-fg/15 px-1.5 py-0.5 text-[8px] font-semibold text-fg">Отменить</span>
          </span>
        ) : (
          <span className="relative flex items-center gap-1">
            {mode === 'stack' && (
              <span className="relative flex items-center">
                <span className="size-3.5 translate-x-0.5 rounded-[3px] bg-[#65aeff]/60" />
                <span className="-ml-2.5 size-3.5 rounded-[3px] bg-[#42d675] ring-1 ring-fg/30" />
              </span>
            )}
            <Icon name="next" size={12} filled className="text-accent" />
            {mode === 'fly' && <span className="-ml-1 -mt-2 rounded-full bg-accent px-1 text-[8px] font-extrabold text-on-accent">+2</span>}
          </span>
        )}
      </div>
    </div>
  );
}

function DemoFlightToken({ flight, onDone }: { flight: DemoFlight; onDone: (flight: DemoFlight) => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const onDoneRef = useRef(onDone);
  useEffect(() => {
    onDoneRef.current = onDone;
  }, [onDone]);
  useEffect(() => {
    const el = ref.current;
    let finished = false;
    const finish = () => { if (!finished) { finished = true; onDoneRef.current(flight); } };
    const midX = (flight.sx + flight.tx) / 2 + (flight.arcRight ? 22 : -22);
    const midY = Math.min(flight.sy, flight.ty) - 20;
    const anim = el && typeof el.animate === 'function' ? el.animate([
      { transform: `translate3d(${flight.sx}px, ${flight.sy}px, 0) scale(1) rotate(0deg)`, opacity: 1 },
      { transform: `translate3d(${midX}px, ${midY}px, 0) scale(0.9) rotate(${flight.arcRight ? 6 : -6}deg)`, opacity: 0.95, offset: 0.45 },
      { transform: `translate3d(${flight.tx}px, ${flight.ty}px, 0) scale(0.45) rotate(${flight.arcRight ? 12 : -12}deg)`, opacity: 0.2 },
    ], { duration: 400, easing: 'cubic-bezier(0.22, 1, 0.36, 1)', fill: 'forwards' }) : null;
    if (anim) anim.onfinish = finish;
    const timer = window.setTimeout(finish, 430);
    return () => { finished = true; window.clearTimeout(timer); anim?.cancel(); };
  }, [flight]);
  return (
    <div ref={ref} aria-hidden="true" className={cx('pointer-events-none absolute left-0 top-0 z-20 size-9 rounded-lg bg-gradient-to-br shadow-xl ring-2 ring-accent will-change-transform', flight.tint)} style={{ transform: `translate3d(${flight.sx}px, ${flight.sy}px, 0)` }} />
  );
}

function DemoMiniBar({ style, queue, landing, undo, pulsing, ringing, nextBtnRef, onUndo }: {
  style: QueueSwipeStyle; queue: readonly DemoEntry[]; landing: DemoNotice | null; undo: DemoNotice | null;
  pulsing: boolean; ringing: boolean; nextBtnRef: RefObject<HTMLDivElement | null>; onUndo: () => void;
}) {
  return (
    <div className="flex items-center justify-between gap-2 rounded-xl bg-raised px-2.5 py-2">
      <div className="flex min-w-0 flex-1 items-center gap-2.5">
        <div className="grid size-9 shrink-0 place-items-center rounded-md bg-fg/12 text-muted"><Icon name="disc" size={17} /></div>
        <div className="min-w-0 flex-1">
          <div className="truncate text-xs font-semibold text-fg">Сейчас играет</div>
          {style === 'undo' && undo ? (
            <div className="truncate text-[11px] font-medium text-accent">«{undo.title}»</div>
          ) : (style === 'fly' || style === 'stack') && landing ? (
            <div className="truncate text-[11px] font-medium text-accent">
              {landing.front ? `↳ Следующим: «${landing.title}»` : `↳ В очереди (#${landing.total}): «${landing.title}»`}
            </div>
          ) : <div className="truncate text-[11px] text-muted">Любимый микс</div>}
        </div>
      </div>
      {style === 'undo' && undo ? (
        <div className="flex shrink-0 items-center gap-1">
          <span className="inline-flex items-center gap-1.5 rounded-lg border border-accent/40 bg-accent/15 px-2 py-1">
            <span className={cx('size-4 shrink-0 rounded bg-gradient-to-br', undo.tint)} />
            <span className="whitespace-nowrap text-[11px] font-semibold text-accent tabular-nums">
              {undo.front ? 'Следующим' : `#${undo.total}`}
            </span>
          </span>
          <button type="button" onClick={onUndo} className="group inline-flex min-h-11 shrink-0 items-center px-1">
            <span className="rounded-full bg-fg/12 px-2.5 py-1 text-[11px] font-semibold text-fg transition group-hover:bg-fg/20 group-active:scale-95">Отменить</span>
          </button>
        </div>
      ) : (
        <div className="flex shrink-0 items-center gap-1">
          {style === 'stack' && queue.length > 0 && (
            <div className="pointer-events-none relative mr-0.5 size-5.5 shrink-0" aria-hidden="true">
              {queue[1] && <span className={cx('absolute inset-0 translate-x-1 scale-90 rounded-[5px] bg-gradient-to-br opacity-55', queue[1].tint)} />}
              <span className={cx('absolute inset-0 rounded-[5px] bg-gradient-to-br ring-1 ring-fg/30 shadow-md', queue[0].tint)} />
              {queue.length > 1 && <span className="absolute -bottom-1 -left-1 grid h-3.5 min-w-3.5 place-items-center rounded-full bg-accent px-1 text-[9px] font-extrabold text-on-accent tabular-nums">{queue.length}</span>}
            </div>
          )}
          <span className="grid size-8 place-items-center text-fg"><Icon name="pause" size={16} stroke={2.8} /></span>
          <div ref={nextBtnRef} className="relative grid size-8 place-items-center">
            <Icon name="next" size={17} filled className={cx('transition-transform duration-150', pulsing ? 'scale-[1.18] text-accent motion-reduce:scale-100' : 'text-fg')} />
            {ringing && <span aria-hidden="true" className="pointer-events-none absolute inset-2 rounded-full border-2 border-accent animate-ping motion-reduce:hidden" />}
            {style === 'fly' && landing && (
              <span className="pointer-events-none absolute -top-1 -right-1">
                {landing.front ? (
                  <span className="flex items-center gap-0.5 rounded-full bg-bg p-0.5 ring-2 ring-accent shadow-md">
                    <span className={cx('size-3 rounded-full bg-gradient-to-br', landing.tint)} />
                    <span className="px-0.5 text-[8px] font-extrabold text-accent tabular-nums">1</span>
                  </span>
                ) : <span className="grid h-4 min-w-4 place-items-center rounded-full bg-accent px-1 text-[9px] font-extrabold text-on-accent shadow-md tabular-nums">+{landing.total}</span>}
              </span>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function QueueSwipeLiveStand({ style }: { style: QueueSwipeStyle }) {
  const [sampleIndex, setSampleIndex] = useState(0);
  const [queue, setQueue] = useState<DemoEntry[]>([]);
  const [flight, setFlight] = useState<DemoFlight | null>(null);
  const [landing, setLanding] = useState<DemoNotice | null>(null);
  const [undo, setUndo] = useState<DemoNotice | null>(null);
  const [pulsing, setPulsing] = useState(false);
  const [ringing, setRinging] = useState(false);
  const standRef = useRef<HTMLDivElement>(null);
  const coverRef = useRef<HTMLDivElement>(null);
  const rowRef = useRef<HTMLDivElement>(null);
  const nextBtnRef = useRef<HTMLDivElement>(null);
  const seqRef = useRef(1);
  const settledFlightsRef = useRef<Set<number>>(new Set());
  const timersRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());

  const clearTimers = () => {
    for (const id of timersRef.current) clearTimeout(id);
    timersRef.current.clear();
  };
  const schedule = (fn: () => void, ms: number) => {
    const id = setTimeout(() => {
      timersRef.current.delete(id);
      fn();
    }, ms);
    timersRef.current.add(id);
  };
  useEffect(() => clearTimers, []);

  const currentSample = DEMO_TRACKS[sampleIndex % DEMO_TRACKS.length];
  const commitLanding = (notice: Omit<DemoNotice, 'id'>) => {
    const noticeId = seqRef.current++;
    setLanding({ ...notice, id: noticeId });
    if (!prefersReducedMotion()) {
      setPulsing(true);
      setRinging(true);
      schedule(() => setPulsing(false), 240);
      schedule(() => setRinging(false), 520);
    }
    schedule(() => setLanding((c) => (c?.id === noticeId ? null : c)), 1800);
  };

  const finishFlight = (doneFlight: DemoFlight) => {
    if (settledFlightsRef.current.has(doneFlight.id)) return;
    settledFlightsRef.current.add(doneFlight.id);
    setFlight((c) => (c?.id === doneFlight.id ? null : c));
    commitLanding({ front: doneFlight.front, title: doneFlight.title, total: doneFlight.total, tint: doneFlight.tint });
  };

  const triggerDemo = (front: boolean, ctx?: SwipeActionContext) => {
    const sample = currentSample;
    const entryId = seqRef.current++;
    const nextQueue = front ? [{ id: entryId, title: sample.title, tint: sample.tint, front }, ...queue] : [...queue, { id: entryId, title: sample.title, tint: sample.tint, front }];
    setQueue(nextQueue);
    setSampleIndex((i) => (i + 1) % DEMO_TRACKS.length);
    if (style === 'undo') {
      const targetRow = ctx?.rowEl ?? rowRef.current;
      if (targetRow && !prefersReducedMotion() && typeof targetRow.animate === 'function') {
        const startX = ctx?.dx || 0;
        const peakX = front ? Math.min(startX - 28, -112) : Math.max(startX + 28, 112);
        targetRow.animate([
          { transform: `translate3d(${startX}px, 0, 0) scale(1)`, opacity: 0.92 },
          { transform: `translate3d(${peakX}px, 0, 0) scale(0.965)`, opacity: 0.38, offset: 0.32 },
          { transform: 'translate3d(0, 0, 0) scale(1)', opacity: 1 },
        ], { duration: 340, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' });
      }
      setLanding(null);
      const undoId = seqRef.current++;
      setUndo({ id: undoId, entryId, front, title: sample.title, total: nextQueue.length, tint: sample.tint });
      schedule(() => setUndo((c) => (c?.entryId === entryId ? null : c)), 2400);
      return;
    }
    setUndo(null);
    const standRect = standRef.current?.getBoundingClientRect();
    const startRect = (ctx?.coverEl ?? coverRef.current)?.getBoundingClientRect();
    const endRect = nextBtnRef.current?.getBoundingClientRect();
    if (prefersReducedMotion() || !standRect || !startRect || !endRect || startRect.width <= 0 || endRect.width <= 0) {
      commitLanding({ front, title: sample.title, total: nextQueue.length, tint: sample.tint });
      return;
    }
    const nextFlight: DemoFlight = {
      id: seqRef.current++, sx: startRect.left - standRect.left, sy: startRect.top - standRect.top,
      tx: endRect.left - standRect.left + endRect.width / 2 - 18, ty: endRect.top - standRect.top + endRect.height / 2 - 18,
      arcRight: !front, tint: sample.tint, front, title: sample.title, total: nextQueue.length,
    };
    setFlight(nextFlight);
    schedule(() => finishFlight(nextFlight), 450);
  };

  const resetStand = () => {
    clearTimers();
    if (flight) settledFlightsRef.current.add(flight.id);
    setFlight(null);
    setPulsing(false);
    setRinging(false);
    setLanding(null);
    setUndo(null);
    setQueue([]);
  };

  return (
    <div ref={standRef} className="relative space-y-2.5 overflow-hidden rounded-xl border border-line/50 bg-[#0e0e11] p-3">
      <div className="flex items-center justify-between gap-2 text-[11px] text-muted">
        <span>Попробуйте свайпнуть строку или нажать кнопку</span>
        {queue.length > 0 && (
          <button type="button" onClick={resetStand} className="inline-flex min-h-11 shrink-0 items-center px-1">
            <span className="rounded-full bg-fg/10 px-2.5 py-1 text-[11px] font-medium text-fg transition hover:bg-fg/18">Сбросить ({queue.length})</span>
          </button>
        )}
      </div>
      <SwipeRow right={{ icon: 'queue', onAction: (ctx) => triggerDemo(false, ctx) }} left={{ icon: 'queueNext', onAction: (ctx) => triggerDemo(true, ctx) }}>
        <div ref={rowRef} className="flex items-center gap-2.5 rounded-lg border border-line/40 bg-surface px-2.5 py-2">
          <div ref={coverRef} role="img" aria-label={`Обложка «${currentSample.title}»`} className={cx('grid size-9 shrink-0 place-items-center rounded-md bg-gradient-to-br text-bg', currentSample.tint)}>
            <Icon name="note" size={16} />
          </div>
          <div className="min-w-0 flex-1">
            <div className="truncate text-xs font-semibold text-fg">{currentSample.title}</div>
            <div className="truncate text-[11px] text-muted">{currentSample.artist}</div>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <button type="button" onClick={() => triggerDemo(true)} className="inline-flex min-h-11 items-center rounded-full bg-fg/10 px-3 text-[11px] font-medium text-fg transition hover:bg-fg/18 active:scale-95">← Следующим</button>
            <button type="button" onClick={() => triggerDemo(false)} className="inline-flex min-h-11 items-center rounded-full bg-accent/18 px-3 text-[11px] font-semibold text-accent transition hover:bg-accent/26 active:scale-95">→ В конец</button>
          </div>
        </div>
      </SwipeRow>
      <DemoMiniBar style={style} queue={queue} landing={landing} undo={undo} pulsing={pulsing} ringing={ringing} nextBtnRef={nextBtnRef} onUndo={() => { if (!undo?.entryId) return; const id = undo.entryId; setUndo(null); setQueue((p) => p.filter((x) => x.id !== id)); }} />
      {flight && <DemoFlightToken flight={flight} onDone={finishFlight} />}
    </div>
  );
}

/** Interactive selector and isolated live stand for mobile swipe-to-queue MiniPlayer feedback. */
export function QueueSwipeStyleSection() {
  const value = useQueueSwipeStyle();
  return (
    <div className="space-y-3 rounded-2xl border border-line/70 bg-surface p-3.5">
      <div className="flex items-center gap-3">
        <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-fg/[0.06] text-muted"><Icon name="queueNext" size={17} /></span>
        <div className="min-w-0">
          <div className="text-[15px] font-semibold leading-snug text-fg">Анимация свайпа в очередь</div>
          <p className="text-xs text-muted">Отклик нижнего плеера при смахивании песни влево («Следующим») или вправо («В конец»)</p>
        </div>
      </div>
      <div role="radiogroup" aria-label="Анимация свайпа в очередь" className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
        {SWIPE_STYLE_OPTIONS.map((opt) => {
          const active = value === opt.value;
          return (
            <button key={opt.value} type="button" role="radio" aria-checked={active} onClick={() => setQueueSwipeStyle(opt.value)} className={cx('flex min-h-11 flex-col gap-2 rounded-xl border bg-[#101013] p-2 text-left transition-colors', active ? 'border-accent ring-1 ring-accent/40' : 'border-line/60 hover:border-fg/30')}>
              <QueueSwipeMiniPreview mode={opt.value} />
              <span className="flex w-full items-start justify-between gap-2 px-1 pb-0.5">
                <span className="min-w-0">
                  <span className="block truncate text-xs font-semibold text-fg">{opt.label}</span>
                  <span className="mt-0.5 block text-[11px] leading-snug text-muted">{opt.subtitle}</span>
                </span>
                <span aria-hidden="true" className={cx('grid size-5 shrink-0 place-items-center rounded-full border transition-colors', active ? 'border-accent bg-accent text-on-accent' : 'border-fg/25 bg-transparent text-transparent')}>
                  <Icon name="check" size={12} stroke={3} />
                </span>
              </span>
            </button>
          );
        })}
      </div>
      <QueueSwipeLiveStand style={value} />
    </div>
  );
}
