import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { SongFactAnnotationOut, SongFactRelationOut, SongFactsOut } from '../api/types';
import {
  FACTS_FRESH_MS,
  isEnrichmentTimestampFresh,
  rememberSongFacts,
  useCachedEnrichment,
  useEnrichmentHydrated,
} from '../lib/enrichmentStore';
import { fmtNum } from '../lib/format';
import { isUpload, type ListenTrack } from '../lib/listenTrack';
import { isSafeHttpUrl, openExternalUrl } from '../lib/musicVideo';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import { Icon } from './Icon';
import type { PlayerCardStyle } from './PlayerDetails';
import { ServiceBadge } from './ServiceBadge';
import { cx } from './ui';

const CARD_SURFACE: Record<PlayerCardStyle, string> = {
  solid: 'rounded-2xl bg-surface',
  liquid: 'rounded-2xl hm-player-card-liquid',
  smoked: 'rounded-2xl hm-player-card-smoked',
};

const RELATION_LABEL: Record<string, string> = {
  samples: 'Сэмплирует',
  interpolates: 'Интерполяция',
  cover_of: 'Кавер на',
};

const RU_PLURAL = new Intl.PluralRules('ru');

export function formatMoreAnnotations(count: number): string {
  const cat = RU_PLURAL.select(count);
  const word = cat === 'one' ? 'разбор' : cat === 'few' ? 'разбора' : 'разборов';
  return `Ещё ${fmtNum(count)} ${word} строк`;
}

export function formatSampledInCount(count: number): string {
  const word = RU_PLURAL.select(count) === 'one' ? 'треке' : 'треках';
  return `Сэмплировано в ${fmtNum(count)} ${word}`;
}

export function formatRelationKind(kind: string): string {
  return RELATION_LABEL[kind] ?? kind;
}

function AnnotationCard({ annotation }: { annotation: SongFactAnnotationOut }) {
  return (
    <div className="rounded-xl bg-fg/[0.04] px-3 py-2.5">
      {annotation.verified && (
        <span className="mb-1.5 inline-flex items-center gap-1 rounded-full bg-accent/15 px-2 py-0.5 text-[11px] font-semibold text-accent">
          <Icon name="check" size={11} />
          {annotation.author ? `Слова артиста · ${annotation.author}` : 'Подтверждено артистом'}
        </span>
      )}
      {annotation.fragment && (
        <blockquote className="select-text line-clamp-3 border-l-2 border-accent/50 pl-2.5 text-xs italic leading-snug text-muted">
          «{annotation.fragment}»
        </blockquote>
      )}
      <p className="mt-1.5 select-text text-[13px] leading-relaxed text-fg/90 [text-wrap:pretty]">{annotation.body}</p>
    </div>
  );
}

function RelationRow({ relation }: { relation: SongFactRelationOut }) {
  const label = formatRelationKind(relation.kind);
  const content = (
    <>
      <span className="text-muted">{label}:</span>{' '}
      <span className="text-fg/90">
        {relation.title} — {relation.artist}
      </span>
    </>
  );
  const relationUrl = isSafeHttpUrl(relation.url) ? relation.url : null;
  if (relationUrl) {
    return (
      <button
        type="button"
        onClick={() => openExternalUrl(relationUrl)}
        className="inline-flex max-w-full items-center gap-1 rounded-lg bg-fg/[0.05] px-2.5 py-1 text-left text-xs transition-colors hover:bg-fg/[0.1]"
      >
        <span className="min-w-0 truncate">{content}</span>
        <Icon name="external" size={11} className="shrink-0 text-muted" />
      </button>
    );
  }
  return <div className="inline-flex max-w-full items-center rounded-lg bg-fg/[0.05] px-2.5 py-1 text-xs">{content}</div>;
}

function GeniusSongFactsBody({
  data,
  expanded,
  onToggleExpanded,
}: {
  data: SongFactsOut;
  expanded: boolean;
  onToggleExpanded: () => void;
}) {
  const firstAnnotation = data.annotations[0];
  const extraAnnotations = data.annotations.slice(1);
  const aboutLong = (data.about?.length ?? 0) > 260;
  const geniusUrl = isSafeHttpUrl(data.genius_url) ? data.genius_url : null;
  const studioMeta = [
    data.producers.length > 0
      ? `${data.producers.length > 1 ? 'Продюсеры' : 'Продюсер'}: ${data.producers.join(', ')}`
      : '',
    data.recording_location ? `Записано: ${data.recording_location}` : '',
    data.release_date ? `Релиз: ${data.release_date}` : '',
  ]
    .filter(Boolean)
    .join(' · ');

  return (
    <>
      <div className="flex items-center justify-between gap-2">
        <ServiceBadge service="genius" label="О треке · Genius" size={16} className="font-semibold text-fg" />
        {geniusUrl && (
          <button
            type="button"
            onClick={() => openExternalUrl(geniusUrl)}
            className="inline-flex shrink-0 items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium text-muted transition-colors hover:bg-fg/10 hover:text-fg"
          >
            <span>На Genius</span>
            <Icon name="external" size={13} />
          </button>
        )}
      </div>

      {data.about && (
        <div className="mt-2.5">
          <p className={cx('select-text text-[13.5px] leading-relaxed text-fg/90 [text-wrap:pretty]', aboutLong && !expanded && 'line-clamp-4')}>
            {data.about}
          </p>
          {aboutLong && (
            <button
              type="button"
              aria-expanded={expanded}
              onClick={onToggleExpanded}
              className="mt-1 text-xs font-medium text-accent hover:underline"
            >
              {expanded ? 'Свернуть' : 'Читать полностью'}
            </button>
          )}
        </div>
      )}

      {firstAnnotation && (
        <div className="mt-3 space-y-2">
          <AnnotationCard annotation={firstAnnotation} />
          {extraAnnotations.length > 0 && (
            <details className="group mt-2.5">
              <summary className="cursor-pointer list-none text-xs font-medium text-accent hover:underline [&::-webkit-details-marker]:hidden">
                {formatMoreAnnotations(extraAnnotations.length)}
              </summary>
              <div className="mt-2 space-y-2">
                {extraAnnotations.map((annotation, idx) => (
                  <AnnotationCard key={`${annotation.fragment}:${idx}`} annotation={annotation} />
                ))}
              </div>
            </details>
          )}
        </div>
      )}

      {(data.relations.length > 0 || data.sampled_in_count > 0) && (
        <div className="mt-3 flex flex-wrap items-center gap-1.5">
          {data.relations.map((relation, idx) => (
            <RelationRow key={`${relation.kind}:${relation.title}:${idx}`} relation={relation} />
          ))}
          {data.sampled_in_count > 0 && (
            <span className="text-xs tabular-nums text-muted">{formatSampledInCount(data.sampled_in_count)}</span>
          )}
        </div>
      )}

      {studioMeta && <p className="mt-2.5 select-text text-xs text-muted">{studioMeta}</p>}
    </>
  );
}

export function GeniusSongFactsCard({
  track,
  libraryId,
  songId,
  cardStyle,
  unified,
}: {
  track: ListenTrack;
  libraryId?: number | null;
  songId?: string | null;
  cardStyle: PlayerCardStyle;
  unified: boolean;
}) {
  const online = useHubReachable();
  const enrichmentHydrated = useEnrichmentHydrated();
  const [expanded, setExpanded] = useState(false);
  const cached = useCachedEnrichment({
    trackId: libraryId ?? null,
    songId: songId ?? null,
    ref: track.ref,
    artist: track.artist,
    title: track.title,
  });
  const cachedFacts = cached?.facts ?? undefined;
  const freshLocal = cachedFacts !== undefined && isEnrichmentTimestampFresh(cached?.factsAt, FACTS_FRESH_MS);
  const key = `${libraryId ?? ''}:${songId ?? ''}:${track.ref}:${track.artist}:${track.title}`;
  const { data: queryData } = useHubQuery({
    queryKey: qk.system.songFacts(key),
    queryFn: (signal) =>
      api.songFacts(
        {
          track_id: libraryId ?? null,
          nd_song_id: songId ?? null,
          ref: track.ref,
          artist: track.artist,
          title: track.title,
        },
        signal,
      ),
    enabled: enrichmentHydrated && online && !isUpload(track) && !freshLocal,
    staleTime: 10 * 60_000,
  });

  useEffect(() => {
    if (!queryData) return;
    rememberSongFacts(
      {
        trackId: libraryId ?? null,
        songId: songId ?? null,
        ref: track.ref,
        artist: track.artist,
        title: track.title,
      },
      queryData,
    );
  }, [queryData, libraryId, songId, track.ref, track.artist, track.title]);

  const data = queryData ?? cachedFacts;
  const found = !!data?.found;
  const [wasWaiting] = useState(() => !found);
  const [revealed, setRevealed] = useState(() => found);
  const animate = wasWaiting && found;

  useEffect(() => {
    if (!found || revealed) return;
    if (typeof requestAnimationFrame !== 'function') {
      const timer = setTimeout(() => setRevealed(true), 0);
      return () => clearTimeout(timer);
    }
    const frame = requestAnimationFrame(() => setRevealed(true));
    return () => cancelAnimationFrame(frame);
  }, [found, revealed]);

  if (isUpload(track) || !data?.found) return null;

  return (
    <div
      className={cx(
        'grid',
        animate &&
          'transition-[grid-template-rows,opacity,margin-top,margin-bottom,border-color] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
        revealed ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0',
        unified
          ? cx('mt-0', !revealed && '!border-transparent')
          : cx('mx-4', revealed ? 'mt-3 [.hm-details>&]:mb-0' : 'mt-0 [.hm-details>&]:-mb-3'),
      )}
    >
      <div className="min-h-0 overflow-hidden">
        <section
          aria-label="О треке на Genius"
          className={cx(
            unified ? 'px-4 py-3.5' : cx('px-4 py-3.5', CARD_SURFACE[cardStyle]),
            animate && 'transition-transform duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
            revealed ? 'translate-y-0' : '-translate-y-1.5',
          )}
        >
          <GeniusSongFactsBody data={data} expanded={expanded} onToggleExpanded={() => setExpanded((v) => !v)} />
        </section>
      </div>
    </div>
  );
}
