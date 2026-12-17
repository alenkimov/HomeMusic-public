import { useId, useMemo, useState } from 'react';
import type { CompatibilityOut, NdSongOut, SocialArtistOut } from '../api/types';
import { plural } from '../lib/format';
import { imageUrl } from '../lib/img';
import { listen } from '../lib/listen';
import { navigate } from '../lib/router';
import { layoutTwoCircleVenn } from '../lib/vennMath';
import { listenTrack } from './catalog';
import { Icon } from './Icon';
import { Button, Cover, cx } from './ui';

type VennZone = 'both' | 'left' | 'right';

function AvatarCircle({ src, name, accent }: { src?: string | null; name: string; accent?: boolean }) {
  if (src) {
    return <img src={imageUrl(src)} alt={name} className="h-10 w-10 rounded-full border-2 border-bg object-cover shadow" />;
  }
  return (
    <span
      className={cx(
        'flex h-10 w-10 items-center justify-center rounded-full border-2 border-bg text-sm font-bold uppercase shadow',
        accent ? 'bg-accent text-on-accent' : 'bg-[#818cf8] text-white',
      )}
    >
      {name.slice(0, 1)}
    </span>
  );
}

function ArtistPills({ artists }: { artists: SocialArtistOut[] }) {
  if (!artists.length) return null;
  return (
    <div className="flex flex-wrap gap-1.5">
      {artists.map((a) => (
        <button
          key={a.id}
          type="button"
          onClick={() => navigate(`/artist-named/${encodeURIComponent(a.name)}`)}
          className="inline-flex items-center gap-1.5 rounded-full bg-fg/[0.06] py-1 pl-1.5 pr-3 text-xs font-medium text-fg transition hover:bg-fg/[0.12]"
        >
          {a.photo_url ? (
            <img src={imageUrl(a.photo_url)} alt="" className="h-5 w-5 rounded-full object-cover" />
          ) : (
            <span className="flex h-5 w-5 items-center justify-center rounded-full bg-fg/10 text-[10px] font-bold">
              {a.name.slice(0, 1)}
            </span>
          )}
          <span className="max-w-[140px] truncate">{a.name}</span>
        </button>
      ))}
    </div>
  );
}

function GenrePills({ genres, tone }: { genres: string[]; tone: 'accent' | 'indigo' | 'muted' }) {
  if (!genres.length) return null;
  const cls =
    tone === 'accent'
      ? 'bg-accent/12 text-accent'
      : tone === 'indigo'
        ? 'bg-[#818cf8]/15 text-[#a5b4fc]'
        : 'bg-fg/[0.06] text-muted';
  return (
    <div className="flex flex-wrap gap-1.5">
      {genres.map((g) => (
        <span key={g} className={cx('rounded-full px-2.5 py-1 text-xs font-medium', cls)}>
          {g}
        </span>
      ))}
    </div>
  );
}

/**
 * Interactive Spotify Blend + `venn.js` + `upsetjs` compatibility experience:
 * - Proportional circle radii & exact area-matched overlap solved via `layoutTwoCircleVenn`
 * - Interactive 3-zone highlight (`Только у вас` / `Общее` / `Только у {name}`)
 * - Top shared track spotlight + visual breakdown bars + playable shared & discover mixes.
 */
export function TasteEuler({
  compat,
  myName,
  myAvatar,
  theirName,
  theirAvatar,
}: {
  compat: CompatibilityOut;
  myName: string;
  myAvatar?: string | null;
  theirName: string;
  theirAvatar?: string | null;
}) {
  const uid = useId();
  const [selectedZone, setSelectedZone] = useState<VennZone>('both');
  const [hoverZone, setHoverZone] = useState<VennZone | null>(null);
  const activeZone = hoverZone ?? selectedZone;

  const pct = compat.score_pct;
  const geom = useMemo(
    () =>
      layoutTwoCircleVenn({
        myCount: compat.my_tracks_count,
        theirCount: compat.their_tracks_count,
        scorePct: pct,
        viewWidth: 360,
        viewHeight: 192,
      }),
    [compat.my_tracks_count, compat.their_tracks_count, pct],
  );

  const playList = (tracks: NdSongOut[], idx: number, title: string) => {
    const queue = tracks.map(listenTrack);
    if (queue[idx]) listen(queue[idx], queue, title);
  };

  const myOnlyArtists = compat.my_only_artists ?? [];
  const theirOnlyArtists = compat.their_only_artists ?? [];
  const myOnlyGenres = compat.my_only_genres ?? [];
  const sharedGenres = compat.shared_genres ?? [];
  const theirOnlyGenres = compat.their_only_genres ?? [];
  const topSharedTrack = compat.shared_tracks[0] ?? null;

  const verdictTone =
    pct != null && pct >= 65
      ? 'bg-accent/15 text-accent'
      : pct != null && pct >= 35
        ? 'bg-[#818cf8]/15 text-[#a5b4fc]'
        : 'bg-fg/[0.08] text-muted';

  return (
    <div className="space-y-6">
      {/* Blend Hero + Interactive Venn Diagram */}
      <section className="relative overflow-hidden rounded-3xl border border-line/60 bg-surface/80 p-5 sm:p-6">
        {/* Subtle dual-tone ambient glow */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 opacity-40"
          style={{
            background:
              'radial-gradient(circle at 22% 30%, color-mix(in srgb, var(--color-accent) 20%, transparent), transparent 55%), radial-gradient(circle at 78% 30%, rgba(129, 140, 248, 0.22), transparent 55%)',
          }}
        />

        <div className="relative flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-lg font-bold tracking-tight">Совместимость вкусов</h2>
            <p className="text-xs text-muted">
              Нажмите на любую зону диаграммы, чтобы сравнить коллекции
            </p>
          </div>
          <span className={cx('rounded-full px-3 py-1 text-xs font-semibold', verdictTone)}>
            {compat.verdict}
          </span>
        </div>

        {/* Exact proportional Euler/Venn SVG */}
        <div className="relative mx-auto mt-3 flex max-w-[390px] flex-col items-center">
          <svg
            viewBox="0 0 360 192"
            className="h-[192px] w-full select-none overflow-visible"
            role="img"
            aria-label={`Совместимость ${pct ?? 0}%`}
          >
            <defs>
              <radialGradient id={`${uid}-g1`} cx="35%" cy="35%" r="72%">
                <stop offset="0%" stopColor="var(--color-accent)" stopOpacity="0.62" />
                <stop offset="100%" stopColor="var(--color-accent)" stopOpacity="0.14" />
              </radialGradient>
              <radialGradient id={`${uid}-g2`} cx="65%" cy="35%" r="72%">
                <stop offset="0%" stopColor="#818cf8" stopOpacity="0.64" />
                <stop offset="100%" stopColor="#6366f1" stopOpacity="0.15" />
              </radialGradient>
              <clipPath id={`${uid}-c1`}>
                <circle cx={geom.cx1} cy={geom.cy} r={geom.r1} />
              </clipPath>
            </defs>

            {/* Left circle: Only You */}
            <circle
              cx={geom.cx1}
              cy={geom.cy}
              r={geom.r1}
              fill={`url(#${uid}-g1)`}
              stroke="var(--color-accent)"
              strokeWidth={activeZone === 'left' ? 2.5 : 1.5}
              strokeOpacity={activeZone === 'left' ? 0.95 : activeZone === 'right' ? 0.25 : 0.6}
              fillOpacity={activeZone === 'right' ? 0.35 : 1}
              className="cursor-pointer transition-all duration-200"
              onMouseEnter={() => setHoverZone('left')}
              onMouseLeave={() => setHoverZone(null)}
              onClick={() => setSelectedZone('left')}
            />

            {/* Right circle: Only Them */}
            <circle
              cx={geom.cx2}
              cy={geom.cy}
              r={geom.r2}
              fill={`url(#${uid}-g2)`}
              stroke="#818cf8"
              strokeWidth={activeZone === 'right' ? 2.5 : 1.5}
              strokeOpacity={activeZone === 'right' ? 0.95 : activeZone === 'left' ? 0.25 : 0.6}
              fillOpacity={activeZone === 'left' ? 0.35 : 1}
              className="cursor-pointer transition-all duration-200"
              onMouseEnter={() => setHoverZone('right')}
              onMouseLeave={() => setHoverZone(null)}
              onClick={() => setSelectedZone('right')}
            />

            {/* Clickable Intersection Lens */}
            {geom.intersects && (
              <circle
                cx={geom.cx2}
                cy={geom.cy}
                r={geom.r2}
                clipPath={`url(#${uid}-c1)`}
                fill="#ffffff"
                fillOpacity={activeZone === 'both' ? 0.2 : 0.08}
                className="cursor-pointer transition-all duration-200"
                onMouseEnter={() => setHoverZone('both')}
                onMouseLeave={() => setHoverZone(null)}
                onClick={() => setSelectedZone('both')}
              />
            )}

            {/* Center compatibility percentage */}
            <text
              x={geom.lensCenterX}
              y={geom.cy - 6}
              textAnchor="middle"
              dominantBaseline="central"
              className="pointer-events-none fill-fg font-bold tabular-nums"
              style={{
                fontSize: pct == null ? 16 : 30,
                paintOrder: 'stroke',
                stroke: 'var(--color-surface)',
                strokeWidth: 4,
                strokeLinejoin: 'round',
              }}
            >
              {pct == null ? '—' : `${pct}%`}
            </text>
            <text
              x={geom.lensCenterX}
              y={geom.cy + 18}
              textAnchor="middle"
              dominantBaseline="central"
              className="pointer-events-none fill-fg/80 font-medium"
              style={{
                fontSize: 10.5,
                paintOrder: 'stroke',
                stroke: 'var(--color-surface)',
                strokeWidth: 3,
                strokeLinejoin: 'round',
              }}
            >
              {compat.shared_tracks_count > 0
                ? `${compat.shared_tracks_count} ${plural(compat.shared_tracks_count, ['общий трек', 'общих трека', 'общих треков'])}`
                : 'совпадение'}
            </text>
          </svg>

          {/* Dual avatars + collection size captions */}
          <div className="-mt-2 flex w-full items-center justify-between gap-2 px-2">
            <button
              type="button"
              onClick={() => setSelectedZone('left')}
              className={cx(
                'flex items-center gap-2 rounded-full py-1 pl-1 pr-3 text-left transition',
                selectedZone === 'left' ? 'bg-accent/15' : 'hover:bg-fg/[0.06]',
              )}
            >
              <AvatarCircle src={myAvatar} name={myName} accent />
              <span className="min-w-0">
                <span className="block max-w-[96px] truncate text-xs font-semibold text-fg">{myName}</span>
                <span className="block text-[11px] tabular-nums text-muted">{compat.my_tracks_count} тр.</span>
              </span>
            </button>

            <button
              type="button"
              onClick={() => setSelectedZone('right')}
              className={cx(
                'flex items-center gap-2 rounded-full py-1 pl-3 pr-1 text-right transition',
                selectedZone === 'right' ? 'bg-[#818cf8]/15' : 'hover:bg-fg/[0.06]',
              )}
            >
              <span className="min-w-0">
                <span className="block max-w-[96px] truncate text-xs font-semibold text-fg">{theirName}</span>
                <span className="block text-[11px] tabular-nums text-muted">{compat.their_tracks_count} тр.</span>
              </span>
              <AvatarCircle src={theirAvatar} name={theirName} />
            </button>
          </div>
        </div>

        {/* Interactive Zone Selector Pills */}
        <div className="relative mt-5 flex flex-wrap justify-center gap-1.5" role="group" aria-label="Зоны диаграммы">
          <ZoneChip active={selectedZone === 'left'} tone="accent" onClick={() => setSelectedZone('left')}>
            Только у вас
          </ZoneChip>
          <ZoneChip active={selectedZone === 'both'} tone="neutral" onClick={() => setSelectedZone('both')}>
            Общее
          </ZoneChip>
          <ZoneChip active={selectedZone === 'right'} tone="indigo" onClick={() => setSelectedZone('right')}>
            Только у {theirName}
          </ZoneChip>
        </div>

        {/* Breakdown bars */}
        {pct != null && (
          <div className="relative mt-5 grid gap-3 border-t border-line/50 pt-4 sm:grid-cols-3">
            <BreakdownBar label="Артисты" value={compat.artist_pct} color="bg-accent" />
            <BreakdownBar label="Вайб и жанры" value={compat.vibe_pct} color="bg-[#818cf8]" />
            <BreakdownBar label="Общие треки" value={compat.track_pct} color="bg-facet-5" />
          </div>
        )}
      </section>

      {/* Interactive Zone Detail Panel */}
      {selectedZone === 'left' ? (
        <section className="space-y-4 rounded-2xl border border-accent/25 bg-surface/60 p-4 sm:p-5">
          <div>
            <h3 className="text-sm font-bold text-accent">Ваша уникальная территория</h3>
            <p className="text-xs text-muted">Исполнители и жанры, которые слушаете вы, но пока не слушает {theirName}</p>
          </div>
          {myOnlyGenres.length > 0 && (
            <div className="space-y-1.5">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-muted">Жанры</div>
              <GenrePills genres={myOnlyGenres} tone="accent" />
            </div>
          )}
          {myOnlyArtists.length > 0 ? (
            <div className="space-y-2">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-muted">Исполнители</div>
              <ArtistPills artists={myOnlyArtists} />
            </div>
          ) : (
            <p className="text-sm text-muted">Пока нет уникальных исполнителей для сравнения.</p>
          )}
        </section>
      ) : selectedZone === 'right' ? (
        <section className="space-y-4 rounded-2xl border border-[#818cf8]/30 bg-surface/60 p-4 sm:p-5">
          <div>
            <h3 className="text-sm font-bold text-[#a5b4fc]">Открытия от {theirName}</h3>
            <p className="text-xs text-muted">То, что любит {theirName}, но ещё не звучало у вас</p>
          </div>
          {theirOnlyGenres.length > 0 && (
            <div className="space-y-1.5">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-muted">Жанры</div>
              <GenrePills genres={theirOnlyGenres} tone="indigo" />
            </div>
          )}
          {theirOnlyArtists.length > 0 && (
            <div className="space-y-2">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-muted">Исполнители</div>
              <ArtistPills artists={theirOnlyArtists} />
            </div>
          )}
          {compat.discover_tracks.length > 0 ? (
            <TrackMixList
              title={`Микс открытий от ${theirName}`}
              cta="Слушать микс"
              primaryCta
              tracks={compat.discover_tracks}
              onPlay={(idx) => playList(compat.discover_tracks, idx, `Открытия от ${theirName}`)}
            />
          ) : (
            <p className="text-sm text-muted">Пока нет новых треков для рекомендации.</p>
          )}
        </section>
      ) : (
        <div className="space-y-5">
          {!topSharedTrack &&
            sharedGenres.length === 0 &&
            compat.shared_artists.length === 0 &&
            compat.shared_tracks.length === 0 &&
            compat.discover_tracks.length === 0 && (
              <section className="rounded-2xl border border-line/50 bg-surface/60 p-5 text-sm text-muted">
                У вас с {theirName} пока нет общих треков и исполнителей — посмотрите вкладки «Только у вас» и «Только у {theirName}» выше, чтобы сравнить коллекции.
              </section>
            )}

          {/* Spotify Blend "Top Shared Track" spotlight */}
          {topSharedTrack && (
            <section className="flex flex-wrap items-center gap-4 rounded-2xl border border-line/60 bg-surface/80 p-4">
              <Cover src={topSharedTrack.cover_url ?? null} size={64} icon="note" className="rounded-xl shadow-md" />
              <div className="min-w-0 flex-1">
                <div className="text-[11px] font-semibold uppercase tracking-wider text-accent">
                  Ваш главный общий трек
                </div>
                <div className="mt-0.5 truncate text-base font-bold">{topSharedTrack.title}</div>
                <div className="truncate text-sm text-muted">{topSharedTrack.artist}</div>
              </div>
              <Button
                small
                variant="primary"
                icon="play"
                onClick={() => playList(compat.shared_tracks, 0, `Общее с ${theirName}`)}
              >
                Включить
              </Button>
            </section>
          )}

          {/* Shared genres & artists */}
          {(sharedGenres.length > 0 || compat.shared_artists.length > 0) && (
            <section className="space-y-4 rounded-2xl border border-line/50 bg-surface/60 p-4 sm:p-5">
              {sharedGenres.length > 0 && (
                <div className="space-y-2">
                  <div className="text-xs font-semibold uppercase tracking-wider text-muted">Общие жанры</div>
                  <GenrePills genres={sharedGenres} tone="accent" />
                </div>
              )}
              {compat.shared_artists.length > 0 && (
                <div className="space-y-2">
                  <div className="text-xs font-semibold uppercase tracking-wider text-muted">Общие исполнители</div>
                  <ArtistPills artists={compat.shared_artists} />
                </div>
              )}
            </section>
          )}

          {/* Shared tracks & Discover mix side-by-side on wide screens */}
          {(compat.shared_tracks.length > 0 || compat.discover_tracks.length > 0) && (
            <div className="grid gap-5 lg:grid-cols-2">
              {compat.shared_tracks.length > 0 && (
                <section className="rounded-2xl border border-line/50 bg-surface/60 p-4">
                  <TrackMixList
                    title="Любите оба"
                    cta="Включить всё"
                    tracks={compat.shared_tracks.slice(0, 6)}
                    onPlay={(idx) => playList(compat.shared_tracks, idx, `Общее с ${theirName}`)}
                  />
                </section>
              )}
              {compat.discover_tracks.length > 0 && (
                <section className="rounded-2xl border border-line/50 bg-surface/60 p-4">
                  <TrackMixList
                    title={`Послушать у ${theirName}`}
                    cta="Слушать микс"
                    primaryCta
                    tracks={compat.discover_tracks.slice(0, 6)}
                    onPlay={(idx) => playList(compat.discover_tracks, idx, `Открытия от ${theirName}`)}
                  />
                </section>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function ZoneChip({
  active,
  tone,
  onClick,
  children,
}: {
  active: boolean;
  tone: 'accent' | 'indigo' | 'neutral';
  onClick: () => void;
  children: React.ReactNode;
}) {
  const activeCls =
    tone === 'accent'
      ? 'border-accent/50 bg-accent/15 text-accent'
      : tone === 'indigo'
        ? 'border-[#818cf8]/50 bg-[#818cf8]/15 text-[#a5b4fc]'
        : 'border-fg/30 bg-fg/12 text-fg';
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cx(
        'rounded-full border px-3 py-1 text-xs font-semibold transition',
        active ? activeCls : 'border-line/70 bg-transparent text-muted hover:border-fg/30 hover:text-fg',
      )}
    >
      {children}
    </button>
  );
}

function BreakdownBar({ label, value, color }: { label: string; value: number; color: string }) {
  const clamped = Math.min(100, Math.max(0, value));
  return (
    <div className="space-y-1.5">
      <div className="flex items-baseline justify-between text-xs">
        <span className="text-muted">{label}</span>
        <span className="font-bold tabular-nums text-fg">{clamped}%</span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-fg/[0.08]">
        <div className={cx('h-full rounded-full transition-[width] duration-300', color)} style={{ width: `${clamped}%` }} />
      </div>
    </div>
  );
}

function TrackMixList({
  title,
  cta,
  primaryCta,
  tracks,
  onPlay,
}: {
  title: string;
  cta: string;
  primaryCta?: boolean;
  tracks: NdSongOut[];
  onPlay: (index: number) => void;
}) {
  return (
    <div>
      <div className="mb-2.5 flex items-center justify-between gap-2">
        <span className="text-xs font-semibold uppercase tracking-wider text-muted">{title}</span>
        <Button small variant={primaryCta ? 'primary' : 'ghost'} icon="play" onClick={() => onPlay(0)}>
          {cta}
        </Button>
      </div>
      <ul className="divide-y divide-line/35">
        {tracks.map((t, i) => (
          <li key={t.id}>
            <button
              type="button"
              onClick={() => onPlay(i)}
              className="group flex w-full items-center gap-3 py-2 text-left transition hover:bg-fg/[0.04]"
            >
              <Cover src={t.cover_url ?? null} size={40} icon="note" />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm font-medium group-hover:text-accent">{t.title}</span>
                <span className="block truncate text-xs text-muted">{t.artist}</span>
              </span>
              <Icon name="play" size={14} className="shrink-0 text-muted opacity-70 transition group-hover:text-accent group-hover:opacity-100" />
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
