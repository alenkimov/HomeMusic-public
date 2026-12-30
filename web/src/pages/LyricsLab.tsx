import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../api/client';
import { LabStandToolbar, LabSummaryCards, LabTrackInspector, LabTrackQueue, useLabTrackSearch, useLyricsLabActions, type BucketFilter } from '../components/LyricsLabWorkbench';
import { Button, Empty, ErrorState, Loading, PageHeader } from '../components/ui';
import { useDesktop } from '../lib/desktop';
import { useInterval } from '../lib/hooks';
import { useKaraokeClock } from '../lib/karaokeClock';
import { getListenState, listen, seek, toggle, useListen } from '../lib/listen';
import { type LyricLabItem } from '../lib/lyrics';
import { listenTrack } from '../lib/playList';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useDocumentVisible } from '../lib/visibility';

export function LyricsLabPage() {
  const res = useHubQuery({ queryKey: qk.system.lyricsLab(), queryFn: (s) => api.lyricsLab(s) });
  const visible = useDocumentVisible();
  const desktop = useDesktop();
  const data = res.data;

  const [bucket, setBucket] = useState<BucketFilter>('all');
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [mobileSide, setMobileSide] = useState<'after' | 'before'>('after');
  const { searchQ, searching, visibleHits, onSearchChange, clearSearch } = useLabTrackSearch();

  const isRunning = Boolean(data && (data.running || data.queued_count > 0));
  useInterval(() => res.reload(true), isRunning && visible ? 2500 : null);

  const filtered = useMemo(() => {
    const list = data?.items ?? [];
    return bucket === 'all' ? list : list.filter((it) => it.bucket === bucket);
  }, [bucket, data?.items]);

  const activeItem = useMemo(
    () => (filtered.length ? (filtered.find((it) => it.track_id === selectedId) ?? filtered[0]) : null),
    [filtered, selectedId],
  );

  const playingTrack = useListen((s) => s.track);
  const phase = useListen((s) => s.phase);
  const position = useListen((s) => s.position);
  const pendingSeek = useRef<{ ref: string; sec: number } | null>(null);
  const activeIsCurrent = Boolean(activeItem && playingTrack?.ref === activeItem.card.ref);
  const activeIsPlaying = activeIsCurrent && phase === 'playing';

  useEffect(() => {
    const target = pendingSeek.current;
    if (target && playingTrack?.ref === target.ref && phase === 'playing') {
      pendingSeek.current = null;
      seek(target.sec);
    }
  }, [phase, playingTrack?.ref]);

  const liveMs = useKaraokeClock({
    position,
    playing: phase === 'playing',
    active: activeIsPlaying && visible,
    stepMs: desktop ? 0 : 33,
    liveAudio: true,
    maxDriftMs: 750,
    syncKey: playingTrack?.ref ?? null,
  });

  const { busyAction, startStand, addCustomTrack, markVerdict, pickTiming, applyOne, applyBatch, toggleAutoV2 } = useLyricsLabActions({
    setData: res.setData,
    onAddedCustom: (trackId) => {
      setBucket('all');
      setSelectedId(trackId);
      clearSearch();
    },
  });

  const playAtPreview = (item: LyricLabItem, atMs = item.preview_ms) => {
    const sec = Math.max(0, atMs / 1000);
    const lt = listenTrack(item.card);
    const snap = getListenState();
    if (snap.track?.ref === lt.ref) {
      seek(sec);
      if (snap.phase !== 'playing') toggle();
      return;
    }
    pendingSeek.current = { ref: lt.ref, sec };
    listen(lt, filtered.map((x) => listenTrack(x.card)), 'other', 'lyrics_lab');
  };

  const selectNext = (dir: -1 | 1) => {
    if (!filtered.length || !activeItem) return;
    const idx = filtered.findIndex((x) => x.track_id === activeItem.track_id);
    const next = filtered[(idx + dir + filtered.length) % filtered.length];
    if (next) setSelectedId(next.track_id);
  };

  if (res.loading && !data) {
    return (
      <div className="mx-auto max-w-7xl pb-10">
        <PageHeader title="Стенд текстов и караоке" back="/lyrics-sources" />
        <Loading />
      </div>
    );
  }
  if (res.error || !data) {
    return (
      <div className="mx-auto max-w-7xl pb-10">
        <PageHeader title="Стенд текстов и караоке" back="/lyrics-sources" />
        <ErrorState text={res.error ?? 'Не удалось загрузить стенд'} onRetry={() => res.reload()} />
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-7xl space-y-4 px-4 pb-12">
      <div className="-mx-4">
        <PageHeader title="Стенд текстов и караоке (Было ↔ Стало)" back="/lyrics-sources" />
      </div>

      <LabSummaryCards data={data} isRunning={isRunning} busyAction={busyAction} onToggleAutoV2={(en) => void toggleAutoV2(en)} />
      <LabStandToolbar
        data={data}
        isRunning={isRunning}
        busyAction={busyAction}
        bucket={bucket}
        searchQ={searchQ}
        searching={searching}
        visibleHits={visibleHits}
        onBucketChange={setBucket}
        onSearchChange={onSearchChange}
        onStartStand={(reset) => void startStand(reset)}
        onApplyBatch={(inc) => void applyBatch(inc)}
        onAddCustomTrack={(hit) => void addCustomTrack(hit)}
      />

      {data.items.length === 0 ? (
        <Empty
          icon="lyrics"
          title="Стенд пока пуст"
          text="Нажмите «Собрать 40 треков по корзинам» или найдите любую песню через поиск выше — живые тексты слушателей при этом не изменятся."
        >
          <Button variant="primary" icon="sparkle" busy={busyAction === 'run'} onClick={() => void startStand(false)}>
            Собрать 40 треков
          </Button>
        </Empty>
      ) : (
        <div className="grid gap-4 lg:grid-cols-[330px_minmax(0,1fr)]">
          <LabTrackQueue
            items={filtered}
            activeTrackId={activeItem?.track_id ?? null}
            playingTrackRef={playingTrack?.ref}
            isPlaying={phase === 'playing'}
            onSelect={setSelectedId}
          />
          {activeItem && (
            <LabTrackInspector
              item={activeItem}
              activeIsCurrent={activeIsCurrent}
              activeIsPlaying={activeIsPlaying}
              liveMs={liveMs}
              desktop={desktop}
              mobileSide={mobileSide}
              busyAction={busyAction}
              onMobileSideChange={setMobileSide}
              onSelectNext={selectNext}
              onPlayAtPreview={playAtPreview}
              onSeekRelative={(deltaS) => seek(Math.max(0, getListenState().position + deltaS))}
              onMarkVerdict={markVerdict}
              onPickTiming={pickTiming}
              onApplyOne={applyOne}
            />
          )}
        </div>
      )}
    </div>
  );
}
