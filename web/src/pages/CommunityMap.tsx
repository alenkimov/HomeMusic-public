import { useCallback, useMemo, useState } from 'react';
import { api } from '../api/client';
import type { MapNodeOut } from '../api/types';
import { NodeInspectorSidebar, TasteGalaxyCanvas } from '../components/CommunityMapGalaxy';
import { Button, Empty, ErrorState, PageHeader } from '../components/ui';
import { CanvasStageSkeleton } from '../components/Skeletons';
import { UserAccessSheet } from '../components/UserAccessPanel';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { navigate } from '../lib/router';
import { useSession } from '../lib/session';

export function CommunityMapPage() {
  const { me } = useSession();
  const res = useHubQuery({
    queryKey: qk.social.map(),
    queryFn: (s) => api.communityMap(s),
    keep: 'social:map',
  });

  const data = res.data;
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [hoverId, setHoverId] = useState<number | null>(null);
  const [accessTarget, setAccessTarget] = useState<{ id: number; username: string } | null>(null);
  const [focusTrigger, setFocusTrigger] = useState<{ id: number; scale?: number; seq: number } | null>(null);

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

  const focusNode = useCallback((id: number, scale?: number) => {
    setSelectedId(id);
    setFocusTrigger((prev) => ({ id, scale, seq: (prev?.seq ?? 0) + 1 }));
  }, []);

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
        <CanvasStageSkeleton />
      ) : res.error || !data ? (
        <ErrorState text={res.error ?? 'Не удалось построить карту'} onRetry={() => res.reload()} />
      ) : data.nodes.length === 0 ? (
        <Empty icon="nodes" title="Пока нет данных для карты" />
      ) : (
        <div className="grid gap-5 px-4 pt-2 sm:px-6 lg:grid-cols-[1fr_320px] lg:items-start">
          <TasteGalaxyCanvas
            data={data}
            selectedNode={selectedNode}
            hoverId={hoverId}
            activeId={activeId}
            activeEdges={activeEdges}
            activeNeighbors={activeNeighbors}
            focusTrigger={focusTrigger}
            onSelectNode={setSelectedId}
            onFocusNode={focusNode}
            onHoverNode={setHoverId}
          />
          {selectedNode && (
            <NodeInspectorSidebar
              meId={data.me_id}
              viewerIsAdmin={me.is_admin}
              selectedNode={selectedNode}
              selectedEdges={selectedEdges}
              nodeById={nodeById}
              onFocusNode={(id) => focusNode(id)}
              onOpenAccess={setAccessTarget}
            />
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
