import { useId, useMemo, useState } from 'react';
import { api } from '../api/client';
import type { MapNodeOut } from '../api/types';
import { Badge, Button, Empty, ErrorState, PageHeader, SkeletonRows, cx } from '../components/ui';
import { imageUrl } from '../lib/img';
import { ROLE_LABELS } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { navigate } from '../lib/router';

const CX = 300;
const CY = 300;
const SCALE = 235;

export function CommunityMapPage() {
  const uid = useId();
  const res = useHubQuery({
    queryKey: qk.social.map(),
    queryFn: (s) => api.communityMap(s),
    keep: 'social:map',
  });
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [hoverId, setHoverId] = useState<number | null>(null);

  const data = res.data;
  const activeId = hoverId ?? selectedId ?? data?.me_id ?? null;

  const nodeById = useMemo(() => {
    const m = new Map<number, MapNodeOut>();
    for (const n of data?.nodes ?? []) m.set(n.id, n);
    return m;
  }, [data]);

  const selectedNode = (selectedId != null ? nodeById.get(selectedId) : null) ?? (data ? nodeById.get(data.me_id) ?? data.nodes[0] ?? null : null);

  const activeEdges = useMemo(() => {
    if (!data || activeId == null) return [];
    return data.edges
      .filter((e) => e.source === activeId || e.target === activeId)
      .sort((a, b) => b.match_pct - a.match_pct);
  }, [data, activeId]);

  const activeNeighbors = useMemo(() => {
    const s = new Set<number>();
    if (activeId != null) s.add(activeId);
    for (const e of activeEdges) {
      s.add(e.source);
      s.add(e.target);
    }
    return s;
  }, [activeEdges, activeId]);

  return (
    <div className="mx-auto max-w-5xl pb-8">
      <PageHeader
        title="Карта вкусов"
        back="/users"
        right={
          <Button small variant="ghost" icon="user" onClick={() => navigate('/users')} className="mr-2">
            Список людей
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
        <div className="grid gap-5 px-4 pt-2 lg:grid-cols-[1fr_300px] lg:items-start">
          {/* Interactive radial SVG map */}
          <div className="relative overflow-hidden rounded-3xl border border-line/60 bg-surface p-2 sm:p-4">
            <p className="px-2 pb-1 text-xs text-muted">
              Чем ближе аватарки друг к другу — тем сильнее совпадает музыкальный вкус. Нажмите на участника, чтобы увидеть связи.
            </p>
            <svg viewBox="0 0 600 600" className="mx-auto aspect-square w-full max-w-[560px] select-none">
              <defs>
                <radialGradient id={`${uid}-bg`} cx="50%" cy="50%" r="50%">
                  <stop offset="0%" stopColor="var(--accent)" stopOpacity="0.10" />
                  <stop offset="65%" stopColor="#6366f1" stopOpacity="0.04" />
                  <stop offset="100%" stopColor="#000000" stopOpacity="0" />
                </radialGradient>
                {data.nodes.map((n) => (
                  <clipPath key={n.id} id={`${uid}-av-${n.id}`}>
                    <circle cx={CX + n.x * SCALE} cy={CY + n.y * SCALE} r={n.id === data.me_id ? 21 : 18} />
                  </clipPath>
                ))}
              </defs>

              {/* Soft ambient backdrop & concentric radar rings */}
              <circle cx={CX} cy={CY} r={255} fill={`url(#${uid}-bg)`} />
              {[85, 165, 235].map((r) => (
                <circle
                  key={r}
                  cx={CX}
                  cy={CY}
                  r={r}
                  fill="none"
                  stroke="currentColor"
                  className="text-fg/[0.06]"
                  strokeDasharray={r === 235 ? '4 6' : undefined}
                />
              ))}

              {/* Genre anchors around the rim */}
              {data.anchors.map((a) => {
                const ax = CX + a.x * 265;
                const ay = CY + a.y * 265;
                return (
                  <g key={a.label}>
                    <text
                      x={ax}
                      y={ay}
                      textAnchor="middle"
                      dominantBaseline="central"
                      className="fill-muted/80 font-medium"
                      style={{ fontSize: 11 }}
                    >
                      {a.label}
                    </text>
                  </g>
                );
              })}

              {/* Similarity edges */}
              {data.edges.map((e) => {
                const a = nodeById.get(e.source);
                const b = nodeById.get(e.target);
                if (!a || !b) return null;
                const isActive = e.source === activeId || e.target === activeId;
                const x1 = CX + a.x * SCALE;
                const y1 = CY + a.y * SCALE;
                const x2 = CX + b.x * SCALE;
                const y2 = CY + b.y * SCALE;
                return (
                  <g key={`${e.source}-${e.target}`}>
                    <line
                      x1={x1}
                      y1={y1}
                      x2={x2}
                      y2={y2}
                      stroke={isActive ? 'var(--accent)' : 'currentColor'}
                      className={isActive ? undefined : 'text-fg/20'}
                      strokeOpacity={isActive ? 0.65 : 0.25}
                      strokeWidth={isActive ? 1.5 + (e.match_pct / 100) * 2.2 : 1}
                    />
                    {isActive && (
                      <g>
                        <rect
                          x={(x1 + x2) / 2 - 16}
                          y={(y1 + y2) / 2 - 9}
                          width={32}
                          height={18}
                          rx={9}
                          className="fill-raised"
                          stroke="var(--accent)"
                          strokeOpacity="0.4"
                        />
                        <text
                          x={(x1 + x2) / 2}
                          y={(y1 + y2) / 2}
                          textAnchor="middle"
                          dominantBaseline="central"
                          className="fill-accent font-semibold tabular-nums"
                          style={{ fontSize: 10 }}
                        >
                          {e.match_pct}%
                        </text>
                      </g>
                    )}
                  </g>
                );
              })}

              {/* User nodes */}
              {data.nodes.map((n) => {
                const nx = CX + n.x * SCALE;
                const ny = CY + n.y * SCALE;
                const isMe = n.id === data.me_id;
                const isPicked = n.id === selectedNode?.id;
                const isLit = activeNeighbors.has(n.id);
                const radius = isMe ? 21 : 18;
                return (
                  <g
                    key={n.id}
                    className="cursor-pointer transition-opacity duration-200"
                    style={{ opacity: isLit || !hoverId ? 1 : 0.42 }}
                    onMouseEnter={() => setHoverId(n.id)}
                    onMouseLeave={() => setHoverId(null)}
                    onClick={() => setSelectedId(n.id)}
                  >
                    {/* Outer halo for self / selected */}
                    {(isMe || isPicked) && (
                      <circle
                        cx={nx}
                        cy={ny}
                        r={radius + 5}
                        fill="none"
                        stroke={isMe ? 'var(--accent)' : '#818cf8'}
                        strokeWidth={isPicked ? 2.5 : 1.5}
                        strokeOpacity={0.85}
                      />
                    )}
                    <circle
                      cx={nx}
                      cy={ny}
                      r={radius}
                      className={isMe ? 'fill-accent/25' : 'fill-raised'}
                      stroke="var(--bg)"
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
                        className={cx('font-bold uppercase', isMe ? 'fill-accent' : 'fill-fg')}
                        style={{ fontSize: 13 }}
                      >
                        {n.username.slice(0, 1)}
                      </text>
                    )}
                    {n.online && (
                      <circle
                        cx={nx + radius * 0.72}
                        cy={ny + radius * 0.72}
                        r={4.5}
                        fill="var(--accent)"
                        stroke="var(--surface)"
                        strokeWidth={2}
                      />
                    )}
                    <text
                      x={nx}
                      y={ny + radius + 13}
                      textAnchor="middle"
                      className={cx('font-semibold', isMe ? 'fill-accent' : 'fill-fg/90')}
                      style={{ fontSize: 11 }}
                    >
                      {n.username.length > 14 ? `${n.username.slice(0, 13)}…` : n.username}
                    </text>
                  </g>
                );
              })}
            </svg>
          </div>

          {/* Selected user detail panel */}
          {selectedNode && (
            <aside className="space-y-4 rounded-3xl bg-surface p-4">
              <div className="flex items-center gap-3">
                {selectedNode.avatar_url ? (
                  <img src={imageUrl(selectedNode.avatar_url)} alt="" className="h-12 w-12 shrink-0 rounded-full object-cover" />
                ) : (
                  <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-accent/15 text-base font-bold uppercase text-accent">
                    {selectedNode.username.slice(0, 1)}
                  </span>
                )}
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <span className="truncate font-bold">{selectedNode.username}</span>
                    {selectedNode.role !== 'user' && (
                      <Badge solid={selectedNode.role === 'admin'} tone={selectedNode.role === 'admin' ? 'accent' : 'muted'}>
                        {ROLE_LABELS[selectedNode.role]}
                      </Badge>
                    )}
                  </div>
                  {selectedNode.id === data.me_id ? (
                    <span className="text-xs text-accent">Это вы</span>
                  ) : selectedNode.match_with_me != null ? (
                    <span className="text-xs text-muted">
                      Совпадение с вами: <strong className="text-accent">{selectedNode.match_with_me}%</strong>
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
                      <span key={g} className="rounded-full bg-raised px-2.5 py-0.5 text-xs text-fg/90">
                        {g}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {selectedNode.top_artists.length > 0 && (
                <div>
                  <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted">Топ артистов</div>
                  <p className="text-xs text-fg/90">{selectedNode.top_artists.join(' · ')}</p>
                </div>
              )}

              {activeEdges.length > 0 && (
                <div>
                  <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted">Ближе всего по вкусу</div>
                  <ul className="space-y-1.5">
                    {activeEdges.slice(0, 4).map((e) => {
                      const otherId = e.source === selectedNode.id ? e.target : e.source;
                      const other = nodeById.get(otherId);
                      if (!other) return null;
                      return (
                        <li key={`${e.source}-${e.target}`}>
                          <button
                            type="button"
                            onClick={() => setSelectedId(other.id)}
                            className="flex w-full items-center justify-between gap-2 rounded-xl bg-raised/70 px-3 py-2 text-left text-xs transition hover:bg-raised"
                          >
                            <span className="min-w-0 flex-1">
                              <span className="block truncate font-semibold">{other.username}</span>
                              {e.shared_artists.length > 0 && (
                                <span className="block truncate text-[11px] text-muted">{e.shared_artists.join(', ')}</span>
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

              <Button
                variant="primary"
                block
                onClick={() => navigate(selectedNode.id === data.me_id ? '/user/me' : `/user/${selectedNode.id}`)}
              >
                Открыть профиль
              </Button>
            </aside>
          )}
        </div>
      )}
    </div>
  );
}
