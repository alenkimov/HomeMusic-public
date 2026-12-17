import { useCallback, useEffect, useId, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type WheelEvent as ReactWheelEvent } from 'react';
import { api } from '../api/client';
import type { MapNodeOut } from '../api/types';
import { Icon } from '../components/Icon';
import { Badge, Button, Empty, ErrorState, PageHeader, SkeletonRows, cx } from '../components/ui';
import { UserAccessSheet } from '../components/UserAccessPanel';
import { imageUrl } from '../lib/img';
import { ROLE_LABELS } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { navigate } from '../lib/router';
import { useSession } from '../lib/session';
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

function svgPointFromClient(svg: SVGSVGElement, clientX: number, clientY: number): { x: number; y: number } {
  const rect = svg.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return { x: WORLD_CENTER, y: WORLD_CENTER };
  // Matches preserveAspectRatio="xMidYMid meet"
  const scale = Math.min(rect.width / VIEW_SIZE, rect.height / VIEW_SIZE);
  const offsetX = rect.left + (rect.width - VIEW_SIZE * scale) * 0.5;
  const offsetY = rect.top + (rect.height - VIEW_SIZE * scale) * 0.5;
  return {
    x: (clientX - offsetX) / scale,
    y: (clientY - offsetY) / scale,
  };
}

export function CommunityMapPage() {
  const uid = useId();
  const { me } = useSession();
  const res = useHubQuery({
    queryKey: qk.social.map(),
    queryFn: (s) => api.communityMap(s),
    keep: 'social:map',
  });

  const data = res.data;
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [hoverId, setHoverId] = useState<number | null>(null);
  const [vp, setVp] = useState<ViewportTransform>(INITIAL_VP);
  const [isPanning, setIsPanning] = useState(false);
  const [accessTarget, setAccessTarget] = useState<{ id: number; username: string } | null>(null);
  const [livePositions, setLivePositions] = useState<{ data: typeof data; map: Map<number, { x: number; y: number; r: number }> } | null>(null);

  const svgRef = useRef<SVGSVGElement>(null);
  const simNodesRef = useRef<ForceNode[]>([]);
  const draggedIdRef = useRef<number | null>(null);
  const dragMovedRef = useRef(false);
  const panRef = useRef<{ startClientX: number; startClientY: number; startVp: ViewportTransform } | null>(null);
  const rafRef = useRef<number>(0);

  const forceEdges = useMemo<ForceEdge[]>(
    () =>
      (data?.edges ?? []).map((e) => ({
        source: e.source,
        target: e.target,
        matchPct: e.match_pct,
      })),
    [data],
  );

  const initialSim = useMemo(() => {
    if (!data) return { nodes: [] as ForceNode[], map: new Map<number, { x: number; y: number; r: number }>() };
    const nodes = createForceNodes(data.nodes, data.me_id);
    for (let i = 0; i < 24; i++) {
      if (stepForce(nodes, forceEdges, null, 1 / 60)) break;
    }
    const map = new Map<number, { x: number; y: number; r: number }>();
    for (const n of nodes) map.set(n.id, { x: n.x, y: n.y, r: n.radius });
    return { nodes, map };
  }, [data, forceEdges]);

  const positions = livePositions && livePositions.data === data ? livePositions.map : initialSim.map;

  const flushPositions = useCallback(() => {
    const next = new Map<number, { x: number; y: number; r: number }>();
    for (const n of simNodesRef.current) {
      next.set(n.id, { x: n.x, y: n.y, r: n.radius });
    }
    setLivePositions({ data, map: next });
  }, [data]);

  const wakeSimulation = useCallback(() => {
    if (rafRef.current) return;
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    if (reduced) {
      for (let i = 0; i < 40; i++) {
        if (stepForce(simNodesRef.current, forceEdges, draggedIdRef.current, 1 / 60)) break;
      }
      flushPositions();
      return;
    }

    let lastTs = performance.now();
    const tick = (now: number) => {
      const dt = (now - lastTs) / 1000;
      lastTs = now;
      const settled = stepForce(simNodesRef.current, forceEdges, draggedIdRef.current, dt);
      flushPositions();
      if (!settled) {
        rafRef.current = requestAnimationFrame(tick);
      } else {
        rafRef.current = 0;
      }
    };
    rafRef.current = requestAnimationFrame(tick);
  }, [forceEdges, flushPositions]);

  // Keep mutable simulation node array synced with latest server layout and cancel RAF on unmount
  useEffect(() => {
    simNodesRef.current = initialSim.nodes.map((n) => ({ ...n }));
    return () => {
      if (rafRef.current) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = 0;
      }
    };
  }, [initialSim]);

  const nodeById = useMemo(() => {
    const m = new Map<number, MapNodeOut>();
    for (const n of data?.nodes ?? []) m.set(n.id, n);
    return m;
  }, [data]);

  const activeId = hoverId ?? selectedId ?? data?.me_id ?? null;
  const selectedNode =
    (selectedId != null ? nodeById.get(selectedId) : null) ??
    (data ? nodeById.get(data.me_id) ?? data.nodes[0] ?? null : null);

  const activeEdges = useMemo(() => {
    if (!data || activeId == null) return [];
    return data.edges
      .filter((e) => e.source === activeId || e.target === activeId)
      .sort((a, b) => b.match_pct - a.match_pct);
  }, [data, activeId]);

  const selectedEdges = useMemo(() => {
    if (!data || !selectedNode) return [];
    return data.edges
      .filter((e) => e.source === selectedNode.id || e.target === selectedNode.id)
      .sort((a, b) => b.match_pct - a.match_pct);
  }, [data, selectedNode]);

  const activeNeighbors = useMemo(() => {
    const s = new Set<number>();
    if (activeId != null) s.add(activeId);
    for (const e of activeEdges) {
      s.add(e.source);
      s.add(e.target);
    }
    return s;
  }, [activeEdges, activeId]);

  const focusNode = useCallback(
    (id: number, targetScale?: number) => {
      setSelectedId(id);
      const pos = positions.get(id);
      if (pos) {
        setVp((prev) => centerOnWorldPoint(pos.x, pos.y, targetScale ?? Math.max(prev.scale, 1.25), VIEW_SIZE));
      }
    },
    [positions],
  );

  // Wheel zoom centered on pointer (`react-force-graph` ergonomics)
  const onWheel = (e: ReactWheelEvent<SVGSVGElement>) => {
    if (!svgRef.current) return;
    e.preventDefault();
    const pt = svgPointFromClient(svgRef.current, e.clientX, e.clientY);
    const factor = e.deltaY < 0 ? 1.14 : 1 / 1.14;
    setVp((prev) => zoomAroundPoint(prev, prev.scale * factor, pt.x, pt.y));
  };

  // Pan background or drag individual user nodes
  const onBgPointerDown = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (e.button !== 0 || draggedIdRef.current != null) return;
    panRef.current = { startClientX: e.clientX, startClientY: e.clientY, startVp: vp };
    setIsPanning(true);
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const onNodePointerDown = (e: ReactPointerEvent<SVGGElement>, id: number) => {
    if (e.button !== 0) return;
    e.stopPropagation();
    draggedIdRef.current = id;
    dragMovedRef.current = false;
    svgRef.current?.setPointerCapture(e.pointerId);
    wakeSimulation();
  };

  const onSvgPointerMove = (e: ReactPointerEvent<SVGSVGElement>) => {
    const svg = svgRef.current;
    if (!svg) return;
    if (draggedIdRef.current != null) {
      const pt = svgPointFromClient(svg, e.clientX, e.clientY);
      const wx = (pt.x - vp.x) / vp.scale;
      const wy = (pt.y - vp.y) / vp.scale;
      const node = simNodesRef.current.find((n) => n.id === draggedIdRef.current);
      if (node) {
        if (Math.hypot(wx - node.x, wy - node.y) > 4) dragMovedRef.current = true;
        node.x = wx;
        node.y = wy;
        node.vx = 0;
        node.vy = 0;
        wakeSimulation();
      }
      return;
    }
    if (panRef.current) {
      const rect = svg.getBoundingClientRect();
      const s = Math.min(rect.width / VIEW_SIZE, rect.height / VIEW_SIZE) || 1;
      const dx = (e.clientX - panRef.current.startClientX) / s;
      const dy = (e.clientY - panRef.current.startClientY) / s;
      setVp({
        scale: panRef.current.startVp.scale,
        x: panRef.current.startVp.x + dx,
        y: panRef.current.startVp.y + dy,
      });
    }
  };

  const onSvgPointerUp = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (draggedIdRef.current != null) {
      const id = draggedIdRef.current;
      draggedIdRef.current = null;
      if (!dragMovedRef.current) {
        setSelectedId(id);
      }
      wakeSimulation();
    }
    if (panRef.current) {
      panRef.current = null;
      setIsPanning(false);
    }
    if (svgRef.current?.hasPointerCapture(e.pointerId)) {
      svgRef.current.releasePointerCapture(e.pointerId);
    }
  };

  return (
    <div className="mx-auto max-w-6xl pb-10">
      <PageHeader
        title="Карта вкусов"
        sub="Перетаскивайте аватарки, крутите колёсико для масштаба"
        back="/users"
        right={
          <Button small variant="outline" icon="user" onClick={() => navigate('/users')} className="mr-2">
            Люди
          </Button>
        }
      />

      {res.loading && !data ? (
        <SkeletonRows n={5} />
      ) : res.error || !data ? (
        <ErrorState text={res.error ?? 'Не удалось построить карту'} onRetry={() => res.reload()} />
      ) : data.nodes.length === 0 ? (
        <Empty icon="nodes" title="Пока нет данных для карты" />
      ) : (
        <div className="grid gap-5 px-4 pt-2 sm:px-6 lg:grid-cols-[1fr_320px] lg:items-start">
          {/* Interactive Force-Directed Dark Galaxy Canvas */}
          <div className="relative overflow-hidden rounded-3xl border border-line/60 bg-surface">
            <svg
              ref={svgRef}
              viewBox={`0 0 ${VIEW_SIZE} ${VIEW_SIZE}`}
              className="block h-[440px] w-full touch-none select-none sm:h-[580px]"
              style={{ cursor: isPanning ? 'grabbing' : 'grab' }}
              onWheel={onWheel}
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
                  const nx = pos?.x ?? WORLD_CENTER + n.x * WORLD_RADIUS;
                  const ny = pos?.y ?? WORLD_CENTER + n.y * WORLD_RADIUS;
                  const r = pos?.r ?? (n.id === data.me_id ? 24 : 20);
                  return (
                    <clipPath key={n.id} id={`${uid}-av-${n.id}`}>
                      <circle cx={nx} cy={ny} r={r} />
                    </clipPath>
                  );
                })}
              </defs>

              <g transform={`translate(${vp.x} ${vp.y}) scale(${vp.scale})`}>
                {/* Ambient core & radar rings */}
                <circle cx={WORLD_CENTER} cy={WORLD_CENTER} r={300} fill={`url(#${uid}-core)`} />
                {[95, 185, 275].map((r) => (
                  <circle
                    key={r}
                    cx={WORLD_CENTER}
                    cy={WORLD_CENTER}
                    r={r}
                    fill="none"
                    stroke="currentColor"
                    className="text-fg/[0.06]"
                    strokeDasharray={r === 275 ? '4 6' : undefined}
                  />
                ))}

                {/* Soft genre territory clouds (`spotify-playlist-graph` / `visuify` atmosphere) */}
                {data.anchors.map((a, idx) => {
                  const ax = WORLD_CENTER + a.x * 290;
                  const ay = WORLD_CENTER + a.y * 290;
                  return (
                    <g key={a.label} className="pointer-events-none">
                      <circle cx={ax} cy={ay} r={96} fill={`url(#${uid}-cloud-${idx})`} />
                      <text
                        x={ax}
                        y={ay}
                        textAnchor="middle"
                        dominantBaseline="central"
                        fill={FACET_COLORS[idx % FACET_COLORS.length]}
                        fillOpacity="0.72"
                        className="font-semibold tracking-wide"
                        style={{ fontSize: 11.5 }}
                      >
                        {a.label}
                      </text>
                    </g>
                  );
                })}

                {/* Taste similarity constellation links */}
                {data.edges.map((e) => {
                  const pa = positions.get(e.source);
                  const pb = positions.get(e.target);
                  if (!pa || !pb) return null;
                  const isActive = e.source === activeId || e.target === activeId;
                  const dimmed = activeId != null && !isActive;
                  return (
                    <g key={`${e.source}-${e.target}`}>
                      <line
                        x1={pa.x}
                        y1={pa.y}
                        x2={pb.x}
                        y2={pb.y}
                        stroke={isActive ? 'var(--color-accent)' : 'currentColor'}
                        className={isActive ? undefined : 'text-fg/20'}
                        strokeOpacity={isActive ? 0.72 : dimmed ? 0.12 : 0.28}
                        strokeWidth={isActive ? 1.5 + (e.match_pct / 100) * 2.5 : 1}
                      />
                      {isActive && (
                        <g className="pointer-events-none">
                          <rect
                            x={(pa.x + pb.x) / 2 - 17}
                            y={(pa.y + pb.y) / 2 - 9}
                            width={34}
                            height={18}
                            rx={9}
                            className="fill-raised"
                            stroke="var(--color-accent)"
                            strokeOpacity="0.5"
                          />
                          <text
                            x={(pa.x + pb.x) / 2}
                            y={(pa.y + pb.y) / 2}
                            textAnchor="middle"
                            dominantBaseline="central"
                            className="fill-accent font-bold tabular-nums"
                            style={{ fontSize: 10 }}
                          >
                            {e.match_pct}%
                          </text>
                        </g>
                      )}
                    </g>
                  );
                })}

                {/* Interactive draggable user nodes */}
                {data.nodes.map((n) => {
                  const pos = positions.get(n.id);
                  const nx = pos?.x ?? WORLD_CENTER + n.x * WORLD_RADIUS;
                  const ny = pos?.y ?? WORLD_CENTER + n.y * WORLD_RADIUS;
                  const radius = pos?.r ?? (n.id === data.me_id ? 24 : 20);
                  const isMe = n.id === data.me_id;
                  const isPicked = n.id === selectedNode?.id;
                  const isLit = activeNeighbors.has(n.id);

                  return (
                    <g
                      key={n.id}
                      className="cursor-pointer transition-opacity duration-200"
                      style={{ opacity: isLit || !hoverId ? 1 : 0.34 }}
                      onMouseEnter={() => setHoverId(n.id)}
                      onMouseLeave={() => setHoverId(null)}
                      onPointerDown={(e) => onNodePointerDown(e, n.id)}
                    >
                      {/* Soft halo glow for active / self / selected */}
                      {(isMe || isPicked) && (
                        <>
                          <circle
                            cx={nx}
                            cy={ny}
                            r={radius + 11}
                            fill={isMe ? 'var(--color-accent)' : '#818cf8'}
                            fillOpacity={isPicked ? 0.16 : 0.1}
                          />
                          <circle
                            cx={nx}
                            cy={ny}
                            r={radius + 5}
                            fill="none"
                            stroke={isMe ? 'var(--color-accent)' : '#818cf8'}
                            strokeWidth={isPicked ? 2.5 : 1.5}
                            strokeOpacity={0.9}
                          />
                        </>
                      )}

                      <circle
                        cx={nx}
                        cy={ny}
                        r={radius}
                        className={isMe ? 'fill-accent/25' : 'fill-raised'}
                        stroke="var(--color-bg)"
                        strokeWidth={2}
                      />

                      {n.avatar_url ? (
                        <image
                          href={imageUrl(n.avatar_url)}
                          x={nx - radius}
                          y={ny - radius}
                          width={radius * 2}
                          height={radius * 2}
                          preserveAspectRatio="xMidYMid slice"
                          clipPath={`url(#${uid}-av-${n.id})`}
                        />
                      ) : (
                        <text
                          x={nx}
                          y={ny}
                          textAnchor="middle"
                          dominantBaseline="central"
                          className={cx('pointer-events-none font-bold uppercase', isMe ? 'fill-accent' : 'fill-fg')}
                          style={{ fontSize: 14 }}
                        >
                          {n.username.slice(0, 1)}
                        </text>
                      )}

                      {n.online && (
                        <circle
                          cx={nx + radius * 0.72}
                          cy={ny + radius * 0.72}
                          r={4.8}
                          fill="var(--color-accent)"
                          stroke="var(--color-surface)"
                          strokeWidth={2}
                        />
                      )}

                      <text
                        x={nx}
                        y={ny + radius + 14}
                        textAnchor="middle"
                        className={cx('pointer-events-none font-semibold', isMe ? 'fill-accent' : 'fill-fg/95')}
                        style={{ fontSize: 11.5 }}
                      >
                        {n.username.length > 15 ? `${n.username.slice(0, 14)}…` : n.username}
                      </text>
                    </g>
                  );
                })}
              </g>
            </svg>

            {/* Floating zoom / camera control bar */}
            <div className="absolute bottom-3 right-3 flex items-center gap-1 rounded-full border border-line/70 bg-bg/85 p-1 backdrop-blur-md">
              <button
                type="button"
                aria-label="Приблизить"
                title="Приблизить"
                onClick={() => setVp((prev) => zoomAroundPoint(prev, prev.scale * 1.25, WORLD_CENTER, WORLD_CENTER))}
                className="flex h-8 w-8 items-center justify-center rounded-full text-fg transition hover:bg-fg/10"
              >
                <Icon name="plus" size={16} />
              </button>
              <button
                type="button"
                aria-label="Отдалить"
                title="Отдалить"
                onClick={() => setVp((prev) => zoomAroundPoint(prev, prev.scale / 1.25, WORLD_CENTER, WORLD_CENTER))}
                className="flex h-8 w-8 items-center justify-center rounded-full text-fg transition hover:bg-fg/10"
              >
                <Icon name="minus" size={16} />
              </button>
              <span className="h-4 w-px bg-line/70" aria-hidden="true" />
              <button
                type="button"
                aria-label="Найти меня"
                title="Найти меня"
                onClick={() => focusNode(data.me_id, 1.35)}
                className="flex h-8 w-8 items-center justify-center rounded-full text-accent transition hover:bg-accent/15"
              >
                <Icon name="target" size={16} />
              </button>
              <button
                type="button"
                aria-label="Сбросить вид"
                title="Сбросить вид"
                onClick={() => setVp(INITIAL_VP)}
                className="flex h-8 w-8 items-center justify-center rounded-full text-muted transition hover:bg-fg/10 hover:text-fg"
              >
                <Icon name="refresh" size={15} />
              </button>
            </div>
          </div>

          {/* Selected Node Inspector Sidebar (`NodeDetails` pattern) */}
          {selectedNode && (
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
                  {selectedNode.online && (
                    <span className="absolute bottom-0 right-0 h-3 w-3 rounded-full border-2 border-surface bg-accent" />
                  )}
                </div>

                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="truncate font-bold">{selectedNode.username}</span>
                    {selectedNode.role === 'admin' && (
                      <Badge solid tone="accent">
                        {ROLE_LABELS.admin}
                      </Badge>
                    )}
                    {selectedNode.role === 'moderator' && (
                      <span className="inline-flex shrink-0 items-center rounded-full bg-[#818cf8]/15 px-2 py-0.5 text-[11px] font-semibold text-[#a5b4fc]">
                        {ROLE_LABELS.moderator}
                      </span>
                    )}
                  </div>
                  {selectedNode.id === data.me_id ? (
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
                      <span key={g} className="rounded-full bg-fg/[0.06] px-2.5 py-0.5 text-xs text-fg/90">
                        {g}
                      </span>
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
                  <div className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-muted">
                    Созвездие вкусов
                  </div>
                  <ul className="divide-y divide-line/40 overflow-hidden rounded-2xl border border-line/45 bg-raised/40">
                    {selectedEdges.slice(0, 4).map((e) => {
                      const otherId = e.source === selectedNode.id ? e.target : e.source;
                      const other = nodeById.get(otherId);
                      if (!other) return null;
                      return (
                        <li key={`${e.source}-${e.target}`}>
                          <button
                            type="button"
                            onClick={() => focusNode(other.id)}
                            className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs transition hover:bg-fg/[0.05]"
                          >
                            <span className="min-w-0 flex-1">
                              <span className="block truncate font-semibold text-fg">{other.username}</span>
                              {e.shared_artists.length > 0 && (
                                <span className="block truncate text-[11px] text-muted">
                                  {e.shared_artists.join(', ')}
                                </span>
                              )}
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
                <Button
                  variant="primary"
                  block
                  onClick={() => navigate(selectedNode.id === data.me_id ? '/user/me' : `/user/${selectedNode.id}`)}
                >
                  Открыть профиль
                </Button>
                {me.is_admin && selectedNode.id !== data.me_id && (
                  <Button
                    small
                    variant="outline"
                    icon="sliders"
                    block
                    onClick={() => setAccessTarget({ id: selectedNode.id, username: selectedNode.username })}
                  >
                    Права и квоты
                  </Button>
                )}
              </div>
            </aside>
          )}
        </div>
      )}

      {me.is_admin && (
        <UserAccessSheet
          userId={accessTarget?.id ?? null}
          username={accessTarget?.username}
          onClose={() => setAccessTarget(null)}
          onUpdated={() => res.reload(true)}
        />
      )}
    </div>
  );
}
