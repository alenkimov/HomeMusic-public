import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react';
import type { CommunityMapOut, MapEdgeOut, MapNodeOut } from '../api/types';
import { Icon } from './Icon';
import { Badge, Button, cx } from './ui';
import { imageUrl } from '../lib/img';
import { ROLE_LABELS } from '../lib/permissions';
import { navigate } from '../lib/router';
import {
  WORLD_CENTER,
  WORLD_RADIUS,
  centerOnWorldPoint,
  createForceNodes,
  stepForce,
  zoomAroundPoint,
  type ForceEdge,
  type ForceNode,
  type ViewportTransform,
} from '../lib/tasteForce';

const VIEW_SIZE = WORLD_CENTER * 2;
const INITIAL_VP: ViewportTransform = { x: 0, y: 0, scale: 1 };
const FACET_COLORS = [
  'var(--color-facet-1)',
  'var(--color-facet-2)',
  'var(--color-facet-3)',
  'var(--color-facet-4)',
  'var(--color-facet-5)',
];

type NodePosMap = Map<number, { x: number; y: number; r: number }>;

function svgPointFromClient(svg: SVGSVGElement, clientX: number, clientY: number): { x: number; y: number } {
  const rect = svg.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return { x: WORLD_CENTER, y: WORLD_CENTER };
  // Matches preserveAspectRatio="xMidYMid meet"
  const scale = Math.min(rect.width / VIEW_SIZE, rect.height / VIEW_SIZE);
  const offsetX = rect.left + (rect.width - VIEW_SIZE * scale) * 0.5;
  const offsetY = rect.top + (rect.height - VIEW_SIZE * scale) * 0.5;
  return { x: (clientX - offsetX) / scale, y: (clientY - offsetY) / scale };
}

function useForceLayout(data: CommunityMapOut | undefined) {
  const [livePositions, setLivePositions] = useState<{ data: CommunityMapOut | undefined; map: NodePosMap } | null>(null);
  const simNodesRef = useRef<ForceNode[]>([]);
  const dragNodeIdRef = useRef<number | null>(null);
  const rafRef = useRef<number>(0);

  const forceEdges = useMemo<ForceEdge[]>(
    () => (data?.edges ?? []).map((e) => ({ source: e.source, target: e.target, matchPct: e.match_pct })),
    [data],
  );

  const initialSim = useMemo(() => {
    if (!data) return { nodes: [] as ForceNode[], map: new Map() as NodePosMap };
    const nodes = createForceNodes(data.nodes, data.me_id);
    for (let i = 0; i < 60; i++) {
      if (stepForce(nodes, forceEdges, null, 1 / 60)) break;
    }
    const map: NodePosMap = new Map();
    for (const n of nodes) map.set(n.id, { x: n.x, y: n.y, r: n.radius });
    return { nodes, map };
  }, [data, forceEdges]);

  const positions = livePositions && livePositions.data === data ? livePositions.map : initialSim.map;

  const flushPositions = useCallback(() => {
    const next: NodePosMap = new Map();
    for (const n of simNodesRef.current) next.set(n.id, { x: n.x, y: n.y, r: n.radius });
    setLivePositions({ data, map: next });
  }, [data]);

  const wakeSimulation = useCallback(() => {
    if (rafRef.current) return;
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    if (reduced) {
      for (let i = 0; i < 40; i++) {
        if (stepForce(simNodesRef.current, forceEdges, dragNodeIdRef.current, 1 / 60)) break;
      }
      flushPositions();
      return;
    }
    let lastTs = performance.now();
    const tick = (now: number) => {
      const dt = (now - lastTs) / 1000;
      lastTs = now;
      const settled = stepForce(simNodesRef.current, forceEdges, dragNodeIdRef.current, dt);
      flushPositions();
      rafRef.current = settled ? 0 : requestAnimationFrame(tick);
    };
    rafRef.current = requestAnimationFrame(tick);
  }, [forceEdges, flushPositions]);

  useEffect(() => {
    simNodesRef.current = initialSim.nodes.map((n) => ({ ...n }));
    return () => {
      if (rafRef.current) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = 0;
      }
    };
  }, [initialSim]);

  return { positions, simNodesRef, dragNodeIdRef, wakeSimulation };
}

function useGalaxyInteractions({
  hasCanvas,
  simNodesRef,
  dragNodeIdRef,
  wakeSimulation,
  onSelectNode,
}: {
  hasCanvas: boolean;
  simNodesRef: React.RefObject<ForceNode[]>;
  dragNodeIdRef: React.RefObject<number | null>;
  wakeSimulation: () => void;
  onSelectNode: (id: number) => void;
}) {
  const [vp, setVp] = useState<ViewportTransform>(INITIAL_VP);
  const [isPanning, setIsPanning] = useState(false);
  const svgRef = useRef<SVGSVGElement>(null);
  const dragRef = useRef<{ id: number; startClientX: number; startClientY: number; offsetX: number; offsetY: number; moved: boolean } | null>(null);
  const panRef = useRef<{ startClientX: number; startClientY: number; startVp: ViewportTransform } | null>(null);
  const pointersRef = useRef<Map<number, { clientX: number; clientY: number }>>(new Map());
  const pinchRef = useRef<{ startDist: number; startVp: ViewportTransform; startMidSvg: { x: number; y: number } } | null>(null);
  const vpRef = useRef<ViewportTransform>(INITIAL_VP);

  useEffect(() => {
    vpRef.current = vp;
  }, [vp]);

  // Native non-passive wheel listener so zooming never scrolls the outer page or triggers passive warnings
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg || !hasCanvas) return;
    const handleWheel = (e: WheelEvent) => {
      e.preventDefault();
      const pt = svgPointFromClient(svg, e.clientX, e.clientY);
      const factor = e.deltaY < 0 ? 1.14 : 1 / 1.14;
      setVp((prev) => zoomAroundPoint(prev, prev.scale * factor, pt.x, pt.y));
    };
    svg.addEventListener('wheel', handleWheel, { passive: false });
    return () => svg.removeEventListener('wheel', handleWheel);
  }, [hasCanvas]);

  const startPinchIfTwoPointers = (svg: SVGSVGElement) => {
    if (pointersRef.current.size !== 2) return false;
    const [p1, p2] = [...pointersRef.current.values()];
    const dist = Math.hypot(p2.clientX - p1.clientX, p2.clientY - p1.clientY);
    if (dist < 1) return false;
    dragRef.current = null;
    dragNodeIdRef.current = null;
    panRef.current = null;
    setIsPanning(false);
    pinchRef.current = {
      startDist: dist,
      startVp: vpRef.current,
      startMidSvg: svgPointFromClient(svg, (p1.clientX + p2.clientX) * 0.5, (p1.clientY + p2.clientY) * 0.5),
    };
    return true;
  };

  const onBgPointerDown = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (e.button !== 0) return;
    pointersRef.current.set(e.pointerId, { clientX: e.clientX, clientY: e.clientY });
    e.currentTarget.setPointerCapture(e.pointerId);
    if (startPinchIfTwoPointers(e.currentTarget) || dragRef.current != null) return;
    panRef.current = { startClientX: e.clientX, startClientY: e.clientY, startVp: vpRef.current };
    setIsPanning(true);
  };

  const onNodePointerDown = (e: ReactPointerEvent<SVGGElement>, id: number) => {
    if (e.button !== 0) return;
    e.stopPropagation();
    const svg = svgRef.current;
    if (!svg) return;
    pointersRef.current.set(e.pointerId, { clientX: e.clientX, clientY: e.clientY });
    svg.setPointerCapture(e.pointerId);
    if (startPinchIfTwoPointers(svg)) return;
    const pt = svgPointFromClient(svg, e.clientX, e.clientY);
    const curVp = vpRef.current;
    const node = simNodesRef.current.find((n) => n.id === id);
    dragRef.current = {
      id,
      startClientX: e.clientX,
      startClientY: e.clientY,
      offsetX: node ? node.x - (pt.x - curVp.x) / curVp.scale : 0,
      offsetY: node ? node.y - (pt.y - curVp.y) / curVp.scale : 0,
      moved: false,
    };
    dragNodeIdRef.current = id;
    wakeSimulation();
  };

  const onSvgPointerMove = (e: ReactPointerEvent<SVGSVGElement>) => {
    const svg = svgRef.current;
    if (!svg) return;
    if (pointersRef.current.has(e.pointerId)) pointersRef.current.set(e.pointerId, { clientX: e.clientX, clientY: e.clientY });
    if (pinchRef.current && pointersRef.current.size === 2) {
      const [p1, p2] = [...pointersRef.current.values()];
      const dist = Math.hypot(p2.clientX - p1.clientX, p2.clientY - p1.clientY);
      const midSvg = svgPointFromClient(svg, (p1.clientX + p2.clientX) * 0.5, (p1.clientY + p2.clientY) * 0.5);
      const zoomed = zoomAroundPoint(pinchRef.current.startVp, pinchRef.current.startVp.scale * (dist / pinchRef.current.startDist), pinchRef.current.startMidSvg.x, pinchRef.current.startMidSvg.y);
      setVp({ scale: zoomed.scale, x: zoomed.x + (midSvg.x - pinchRef.current.startMidSvg.x), y: zoomed.y + (midSvg.y - pinchRef.current.startMidSvg.y) });
      return;
    }
    if (dragRef.current) {
      const d = dragRef.current;
      if (!d.moved && Math.hypot(e.clientX - d.startClientX, e.clientY - d.startClientY) > 5) d.moved = true;
      if (!d.moved) return;
      const pt = svgPointFromClient(svg, e.clientX, e.clientY);
      const curVp = vpRef.current;
      const node = simNodesRef.current.find((n) => n.id === d.id);
      if (node) {
        node.x = (pt.x - curVp.x) / curVp.scale + d.offsetX;
        node.y = (pt.y - curVp.y) / curVp.scale + d.offsetY;
        node.vx = 0;
        node.vy = 0;
        wakeSimulation();
      }
      return;
    }
    if (panRef.current) {
      const rect = svg.getBoundingClientRect();
      const s = Math.min(rect.width / VIEW_SIZE, rect.height / VIEW_SIZE) || 1;
      setVp({ scale: panRef.current.startVp.scale, x: panRef.current.startVp.x + (e.clientX - panRef.current.startClientX) / s, y: panRef.current.startVp.y + (e.clientY - panRef.current.startClientY) / s });
    }
  };

  const onSvgPointerUp = (e: ReactPointerEvent<SVGSVGElement>) => {
    pointersRef.current.delete(e.pointerId);
    if (pointersRef.current.size < 2) pinchRef.current = null;
    if (dragRef.current) {
      const { id, moved } = dragRef.current;
      dragRef.current = null;
      dragNodeIdRef.current = null;
      if (!moved) onSelectNode(id);
      wakeSimulation();
    }
    if (panRef.current) {
      panRef.current = null;
      setIsPanning(false);
    }
    if (svgRef.current?.hasPointerCapture(e.pointerId)) svgRef.current.releasePointerCapture(e.pointerId);
  };

  return { svgRef, vp, setVp, isPanning, onBgPointerDown, onNodePointerDown, onSvgPointerMove, onSvgPointerUp };
}

function GalaxyNode({
  uid,
  node,
  nx,
  ny,
  radius,
  isMe,
  isPicked,
  isLit,
  dimmed,
  onHover,
  onPointerDown,
  onKeyDown,
}: {
  uid: string;
  node: MapNodeOut;
  nx: number;
  ny: number;
  radius: number;
  isMe: boolean;
  isPicked: boolean;
  isLit: boolean;
  dimmed: boolean;
  onHover: (id: number | null) => void;
  onPointerDown: (e: ReactPointerEvent<SVGGElement>) => void;
  onKeyDown: (e: ReactKeyboardEvent<SVGGElement>) => void;
}) {
  return (
    <g
      role="button"
      tabIndex={0}
      aria-label={`${node.username}${node.match_with_me != null && !isMe ? `, совпадение ${node.match_with_me}%` : ''}`}
      className="cursor-pointer outline-none transition-opacity duration-200 focus-visible:opacity-100"
      style={{ opacity: isLit || !dimmed ? 1 : 0.32 }}
      onMouseEnter={() => onHover(node.id)}
      onMouseLeave={() => onHover(null)}
      onFocus={() => onHover(node.id)}
      onBlur={() => onHover(null)}
      onPointerDown={onPointerDown}
      onKeyDown={onKeyDown}
    >
      {(isMe || isPicked) && (
        <>
          <circle cx={nx} cy={ny} r={radius + 11} fill={isMe ? 'var(--color-accent)' : '#818cf8'} fillOpacity={isPicked ? 0.16 : 0.1} />
          <circle cx={nx} cy={ny} r={radius + 5} fill="none" stroke={isMe ? 'var(--color-accent)' : '#818cf8'} strokeWidth={isPicked ? 2.5 : 1.5} strokeOpacity={0.9} />
        </>
      )}
      <circle cx={nx} cy={ny} r={radius} className={isMe ? 'fill-accent/25' : 'fill-raised'} stroke="var(--color-bg)" strokeWidth={2} />
      {node.avatar_url ? (
        <image href={imageUrl(node.avatar_url)} x={nx - radius} y={ny - radius} width={radius * 2} height={radius * 2} preserveAspectRatio="xMidYMid slice" clipPath={`url(#${uid}-av-${node.id})`} />
      ) : (
        <text x={nx} y={ny} textAnchor="middle" dominantBaseline="central" className={cx('pointer-events-none font-bold uppercase', isMe ? 'fill-accent' : 'fill-fg')} style={{ fontSize: 14 }}>
          {node.username.slice(0, 1)}
        </text>
      )}
      {node.online && <circle cx={nx + radius * 0.72} cy={ny + radius * 0.72} r={4.8} fill="var(--color-accent)" stroke="var(--color-surface)" strokeWidth={2} />}
      <text
        x={nx}
        y={ny + radius + 14}
        textAnchor="middle"
        className={cx('pointer-events-none font-semibold', isMe ? 'fill-accent' : 'fill-fg/95')}
        style={{ fontSize: 11, paintOrder: 'stroke', stroke: 'var(--color-surface)', strokeWidth: 4, strokeLinejoin: 'round' }}
      >
        {node.username.length > 15 ? `${node.username.slice(0, 14)}…` : node.username}
      </text>
    </g>
  );
}

function GalaxyZoomControls({
  meId,
  onZoomIn,
  onZoomOut,
  onFindMe,
  onReset,
}: {
  meId: number;
  onZoomIn: () => void;
  onZoomOut: () => void;
  onFindMe: (id: number) => void;
  onReset: () => void;
}) {
  return (
    <div className="absolute bottom-3 right-3 flex items-center gap-1 rounded-full border border-line/70 bg-bg/85 p-1 backdrop-blur-md">
      <button type="button" aria-label="Приблизить" title="Приблизить" onClick={onZoomIn} className="flex h-8 w-8 items-center justify-center rounded-full text-fg transition hover:bg-fg/10">
        <Icon name="plus" size={16} />
      </button>
      <button type="button" aria-label="Отдалить" title="Отдалить" onClick={onZoomOut} className="flex h-8 w-8 items-center justify-center rounded-full text-fg transition hover:bg-fg/10">
        <Icon name="minus" size={16} />
      </button>
      <span className="h-4 w-px bg-line/70" aria-hidden="true" />
      <button type="button" aria-label="Найти меня" title="Найти меня" onClick={() => onFindMe(meId)} className="flex h-8 w-8 items-center justify-center rounded-full text-accent transition hover:bg-accent/15">
        <Icon name="target" size={16} />
      </button>
      <button type="button" aria-label="Сбросить вид" title="Сбросить вид" onClick={onReset} className="flex h-8 w-8 items-center justify-center rounded-full text-muted transition hover:bg-fg/10 hover:text-fg">
        <Icon name="refresh" size={15} />
      </button>
    </div>
  );
}

function GalaxyBackdropAndEdges({
  uid,
  data,
  positions,
  activeId,
  hoverId,
  activeEdges,
}: {
  uid: string;
  data: CommunityMapOut;
  positions: NodePosMap;
  activeId: number | null;
  hoverId: number | null;
  activeEdges: MapEdgeOut[];
}) {
  return (
    <>
      <circle cx={WORLD_CENTER} cy={WORLD_CENTER} r={300} fill={`url(#${uid}-core)`} />
      {[95, 185, 275].map((r) => (
        <circle key={r} cx={WORLD_CENTER} cy={WORLD_CENTER} r={r} fill="none" stroke="currentColor" className="text-fg/[0.06]" strokeDasharray={r === 275 ? '4 6' : undefined} />
      ))}
      {data.anchors.map((a, idx) => {
        const ax = WORLD_CENTER + a.x * 290;
        const ay = WORLD_CENTER + a.y * 290;
        return (
          <g key={a.label} className="pointer-events-none">
            <circle cx={ax} cy={ay} r={96} fill={`url(#${uid}-cloud-${idx})`} />
            <text x={ax} y={ay} textAnchor="middle" dominantBaseline="central" fill={FACET_COLORS[idx % FACET_COLORS.length]} fillOpacity="0.72" className="font-semibold tracking-wide" style={{ fontSize: 11.5 }}>
              {a.label}
            </text>
          </g>
        );
      })}
      {data.edges.map((e) => {
        const pa = positions.get(e.source);
        const pb = positions.get(e.target);
        if (!pa || !pb) return null;
        const isActive = e.source === activeId || e.target === activeId;
        return (
          <line
            key={`${e.source}-${e.target}`}
            x1={pa.x} y1={pa.y} x2={pb.x} y2={pb.y}
            stroke={isActive ? 'var(--color-accent)' : 'currentColor'}
            className={isActive ? undefined : 'text-fg/20'}
            strokeOpacity={isActive ? 0.68 : activeId != null ? 0.1 : 0.24}
            strokeWidth={isActive ? 1.5 + (e.match_pct / 100) * 2.2 : 1}
          />
        );
      })}
      {hoverId != null && activeEdges.slice(0, 4).map((e) => {
        const pa = positions.get(e.source);
        const pb = positions.get(e.target);
        if (!pa || !pb || Math.hypot(pb.x - pa.x, pb.y - pa.y) < 72) return null;
        const mx = (pa.x + pb.x) * 0.5;
        const my = (pa.y + pb.y) * 0.5;
        return (
          <g key={`pill-${e.source}-${e.target}`} className="pointer-events-none">
            <rect x={mx - 17} y={my - 9} width={34} height={18} rx={9} className="fill-raised" stroke="var(--color-accent)" strokeOpacity="0.6" />
            <text x={mx} y={my} textAnchor="middle" dominantBaseline="central" className="fill-accent font-bold tabular-nums" style={{ fontSize: 10 }}>
              {e.match_pct}%
            </text>
          </g>
        );
      })}
    </>
  );
}

export function TasteGalaxyCanvas({
  data,
  selectedNode,
  hoverId,
  activeId,
  activeEdges,
  activeNeighbors,
  focusTrigger,
  onSelectNode,
  onFocusNode,
  onHoverNode,
}: {
  data: CommunityMapOut;
  selectedNode: MapNodeOut | null;
  hoverId: number | null;
  activeId: number | null;
  activeEdges: MapEdgeOut[];
  activeNeighbors: Set<number>;
  focusTrigger: { id: number; scale?: number; seq: number } | null;
  onSelectNode: (id: number) => void;
  onFocusNode: (id: number, scale?: number) => void;
  onHoverNode: (id: number | null) => void;
}) {
  const uid = useId();
  const { positions, simNodesRef, dragNodeIdRef, wakeSimulation } = useForceLayout(data);
  const { svgRef, vp, setVp, isPanning, onBgPointerDown, onNodePointerDown, onSvgPointerMove, onSvgPointerUp } = useGalaxyInteractions({
    hasCanvas: data.nodes.length > 0,
    simNodesRef,
    dragNodeIdRef,
    wakeSimulation,
    onSelectNode,
  });

  const lastSeq = useRef(0);
  useEffect(() => {
    if (!focusTrigger || focusTrigger.seq === lastSeq.current) return;
    lastSeq.current = focusTrigger.seq;
    const pos = positions.get(focusTrigger.id);
    if (pos) setVp((prev) => centerOnWorldPoint(pos.x, pos.y, focusTrigger.scale ?? Math.max(prev.scale, 1.25), VIEW_SIZE));
  }, [focusTrigger, positions, setVp]);

  return (
    <div className="relative overflow-hidden rounded-3xl border border-line/60 bg-surface">
      <svg
        ref={svgRef}
        viewBox={`0 0 ${VIEW_SIZE} ${VIEW_SIZE}`}
        className="block h-[440px] w-full touch-none select-none sm:h-[580px]"
        style={{ cursor: isPanning ? 'grabbing' : 'grab' }}
        onPointerDown={onBgPointerDown}
        onPointerMove={onSvgPointerMove}
        onPointerUp={onSvgPointerUp}
        onPointerCancel={onSvgPointerUp}
        role="img"
        aria-label="Интерактивная 2D-карта музыкальных вкусов сообщества"
      >
        <defs>
          <radialGradient id={`${uid}-core`} cx="50%" cy="50%" r="52%">
            <stop offset="0%" stopColor="var(--color-accent)" stopOpacity="0.11" />
            <stop offset="55%" stopColor="#6366f1" stopOpacity="0.05" />
            <stop offset="100%" stopColor="#000000" stopOpacity="0" />
          </radialGradient>
          {data.anchors.map((a, idx) => (
            <radialGradient key={`cloud-${a.label}`} id={`${uid}-cloud-${idx}`} cx="50%" cy="50%" r="50%">
              <stop offset="0%" stopColor={FACET_COLORS[idx % FACET_COLORS.length]} stopOpacity="0.16" />
              <stop offset="60%" stopColor={FACET_COLORS[idx % FACET_COLORS.length]} stopOpacity="0.04" />
              <stop offset="100%" stopColor={FACET_COLORS[idx % FACET_COLORS.length]} stopOpacity="0" />
            </radialGradient>
          ))}
          {data.nodes.map((n) => {
            const pos = positions.get(n.id);
            return (
              <clipPath key={n.id} id={`${uid}-av-${n.id}`}>
                <circle cx={pos?.x ?? WORLD_CENTER + n.x * WORLD_RADIUS} cy={pos?.y ?? WORLD_CENTER + n.y * WORLD_RADIUS} r={pos?.r ?? (n.id === data.me_id ? 24 : 20)} />
              </clipPath>
            );
          })}
        </defs>

        <g transform={`translate(${vp.x} ${vp.y}) scale(${vp.scale})`}>
          <GalaxyBackdropAndEdges uid={uid} data={data} positions={positions} activeId={activeId} hoverId={hoverId} activeEdges={activeEdges} />
          {data.nodes.map((n) => {
            const pos = positions.get(n.id);
            return (
              <GalaxyNode
                key={n.id}
                uid={uid}
                node={n}
                nx={pos?.x ?? WORLD_CENTER + n.x * WORLD_RADIUS}
                ny={pos?.y ?? WORLD_CENTER + n.y * WORLD_RADIUS}
                radius={pos?.r ?? (n.id === data.me_id ? 24 : 20)}
                isMe={n.id === data.me_id}
                isPicked={n.id === selectedNode?.id}
                isLit={activeNeighbors.has(n.id)}
                dimmed={Boolean(hoverId)}
                onHover={onHoverNode}
                onPointerDown={(e) => onNodePointerDown(e, n.id)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    onFocusNode(n.id);
                  }
                }}
              />
            );
          })}
        </g>
      </svg>

      <GalaxyZoomControls
        meId={data.me_id}
        onZoomIn={() => setVp((prev) => zoomAroundPoint(prev, prev.scale * 1.25, WORLD_CENTER, WORLD_CENTER))}
        onZoomOut={() => setVp((prev) => zoomAroundPoint(prev, prev.scale / 1.25, WORLD_CENTER, WORLD_CENTER))}
        onFindMe={(id) => onFocusNode(id, 1.35)}
        onReset={() => setVp(INITIAL_VP)}
      />
    </div>
  );
}

export function NodeInspectorSidebar({
  meId,
  viewerIsAdmin,
  selectedNode,
  selectedEdges,
  nodeById,
  onFocusNode,
  onOpenAccess,
}: {
  meId: number;
  viewerIsAdmin: boolean;
  selectedNode: MapNodeOut;
  selectedEdges: MapEdgeOut[];
  nodeById: Map<number, MapNodeOut>;
  onFocusNode: (id: number) => void;
  onOpenAccess: (target: { id: number; username: string }) => void;
}) {
  return (
    <aside className="space-y-4 rounded-3xl border border-line/60 bg-surface/85 p-5">
      <div className="flex items-center gap-3.5">
        <div className="relative shrink-0">
          {selectedNode.avatar_url ? (
            <img src={imageUrl(selectedNode.avatar_url)} alt="" className="h-12 w-12 rounded-full object-cover ring-1 ring-fg/10" />
          ) : (
            <span className="flex h-12 w-12 items-center justify-center rounded-full bg-accent/15 text-base font-bold uppercase text-accent">
              {selectedNode.username.slice(0, 1)}
            </span>
          )}
          {selectedNode.online && <span className="absolute bottom-0 right-0 h-3 w-3 rounded-full border-2 border-surface bg-accent" />}
        </div>

        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="truncate font-bold">{selectedNode.username}</span>
            {selectedNode.role === 'admin' && <Badge solid tone="accent">{ROLE_LABELS.admin}</Badge>}
            {selectedNode.role === 'moderator' && (
              <span className="inline-flex shrink-0 items-center rounded-full bg-[#818cf8]/15 px-2 py-0.5 text-[11px] font-semibold text-[#a5b4fc]">
                {ROLE_LABELS.moderator}
              </span>
            )}
          </div>
          {selectedNode.id === meId ? (
            <span className="text-xs font-medium text-accent">Это вы</span>
          ) : selectedNode.match_with_me != null ? (
            <span className="text-xs text-muted">
              Совпадение с вами: <strong className="font-bold tabular-nums text-accent">{selectedNode.match_with_me}%</strong>
            </span>
          ) : (
            <span className="text-xs text-dim">Пока мало прослушиваний</span>
          )}
        </div>
      </div>

      {selectedNode.top_genres.length > 0 && (
        <div>
          <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted">Жанры</div>
          <div className="flex flex-wrap gap-1.5">
            {selectedNode.top_genres.map((g) => (
              <span key={g} className="rounded-full bg-fg/[0.06] px-2.5 py-0.5 text-xs text-fg/90">{g}</span>
            ))}
          </div>
        </div>
      )}

      {selectedNode.top_artists.length > 0 && (
        <div>
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-muted">Топ артистов</div>
          <p className="text-xs leading-relaxed text-fg/90">{selectedNode.top_artists.join(' · ')}</p>
        </div>
      )}

      {selectedEdges.length > 0 && (
        <div>
          <div className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-muted">Созвездие вкусов</div>
          <ul className="divide-y divide-line/40 overflow-hidden rounded-2xl border border-line/45 bg-raised/40">
            {selectedEdges.slice(0, 4).map((e) => {
              const other = nodeById.get(e.source === selectedNode.id ? e.target : e.source);
              if (!other) return null;
              return (
                <li key={`${e.source}-${e.target}`}>
                  <button
                    type="button"
                    onClick={() => onFocusNode(other.id)}
                    className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs transition hover:bg-fg/[0.05]"
                  >
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-semibold text-fg">{other.username}</span>
                      {e.shared_artists.length > 0 && <span className="block truncate text-[11px] text-muted">{e.shared_artists.join(', ')}</span>}
                    </span>
                    <span className="shrink-0 font-bold tabular-nums text-accent">{e.match_pct}%</span>
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      <div className="flex flex-col gap-2 pt-1">
        <Button variant="primary" block onClick={() => navigate(selectedNode.id === meId ? '/user/me' : `/user/${selectedNode.id}`)}>
          Открыть профиль
        </Button>
        {viewerIsAdmin && selectedNode.id !== meId && (
          <Button small variant="outline" icon="sliders" block onClick={() => onOpenAccess({ id: selectedNode.id, username: selectedNode.username })}>
            Права и квоты
          </Button>
        )}
      </div>
    </aside>
  );
}
