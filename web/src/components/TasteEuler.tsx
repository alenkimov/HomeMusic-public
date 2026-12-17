import { useId } from 'react';
import type { CompatibilityOut, NdSongOut } from '../api/types';
import { listenTrack } from './catalog';
import { Icon } from './Icon';
import { Button, Cover, cx } from './ui';
import { imageUrl } from '../lib/img';
import { listen } from '../lib/listen';
import { navigate } from '../lib/router';

function AvatarCircle({ src, name, accent }: { src?: string | null; name: string; accent?: boolean }) {
  if (src) {
    return <img src={imageUrl(src)} alt={name} className="h-10 w-10 rounded-full border-2 border-bg object-cover shadow" />;
  }
  return (
    <span
      className={cx(
        'flex h-10 w-10 items-center justify-center rounded-full border-2 border-bg text-sm font-bold uppercase shadow',
        accent ? 'bg-accent text-on-accent' : 'bg-ai text-white',
      )}
    >
      {name.slice(0, 1)}
    </span>
  );
}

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
  const pct = compat.score_pct;
  // Circle separation maps 0% -> 108px apart (barely touching), 100% -> 26px apart (deep overlap)
  const sep = pct == null ? 96 : Math.round(108 - (Math.min(100, Math.max(0, pct)) / 100) * 82);
  const cx1 = 160 - sep / 2;
  const cx2 = 160 + sep / 2;
  const r = 64;

  const playList = (tracks: NdSongOut[], idx: number, title: string) => {
    const queue = tracks.map(listenTrack);
    if (queue[idx]) listen(queue[idx], queue, title);
  };

  return (
    <section className="rounded-3xl bg-surface p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-bold tracking-tight">Совместимость вкусов</h2>
          <p className="text-xs text-muted">
            {myName} × {theirName}
          </p>
        </div>
        <span
          className={cx(
            'rounded-full px-3 py-1 text-xs font-semibold',
            pct != null && pct >= 60 ? 'bg-accent/15 text-accent' : pct != null && pct >= 35 ? 'bg-ai/15 text-ai' : 'bg-raised text-muted',
          )}
        >
          {compat.verdict}
        </span>
      </div>

      {/* Euler / Venn SVG diagram */}
      <div className="relative mx-auto mt-3 flex max-w-[340px] flex-col items-center">
        <svg viewBox="0 0 320 156" className="h-[156px] w-full overflow-visible" aria-label={`Совместимость ${pct ?? 0}%`}>
          <defs>
            <radialGradient id={`${uid}-g1`} cx="35%" cy="35%" r="70%">
              <stop offset="0%" stopColor="var(--accent)" stopOpacity="0.65" />
              <stop offset="100%" stopColor="var(--accent)" stopOpacity="0.16" />
            </radialGradient>
            <radialGradient id={`${uid}-g2`} cx="65%" cy="35%" r="70%">
              <stop offset="0%" stopColor="#818cf8" stopOpacity="0.65" />
              <stop offset="100%" stopColor="#6366f1" stopOpacity="0.16" />
            </radialGradient>
            <clipPath id={`${uid}-c1`}>
              <circle cx={cx1} cy={78} r={r} />
            </clipPath>
          </defs>

          <circle
            cx={cx1}
            cy={78}
            r={r}
            fill={`url(#${uid}-g1)`}
            stroke="var(--accent)"
            strokeOpacity="0.55"
            strokeWidth="1.5"
          />
          <circle
            cx={cx2}
            cy={78}
            r={r}
            fill={`url(#${uid}-g2)`}
            stroke="#818cf8"
            strokeOpacity="0.55"
            strokeWidth="1.5"
          />
          {/* Highlight intersection */}
          <circle
            cx={cx2}
            cy={78}
            r={r}
            clipPath={`url(#${uid}-c1)`}
            fill="#ffffff"
            fillOpacity="0.12"
          />

          <text
            x={160}
            y={74}
            textAnchor="middle"
            dominantBaseline="central"
            className="fill-fg font-bold tabular-nums"
            style={{ fontSize: pct == null ? 15 : 28 }}
          >
            {pct == null ? '—' : `${pct}%`}
          </text>
          <text
            x={160}
            y={98}
            textAnchor="middle"
            dominantBaseline="central"
            className="fill-fg/75"
            style={{ fontSize: 10 }}
          >
            {compat.shared_tracks_count > 0 ? `${compat.shared_tracks_count} общих треков` : 'совпадение'}
          </text>
        </svg>

        <div className="-mt-2 flex w-full items-center justify-between px-4">
          <div className="flex items-center gap-2">
            <AvatarCircle src={myAvatar} name={myName} accent />
            <span className="max-w-[95px] truncate text-xs font-medium text-muted">{myName}</span>
          </div>
          <div className="flex items-center gap-2">
            <span className="max-w-[95px] truncate text-xs font-medium text-muted">{theirName}</span>
            <AvatarCircle src={theirAvatar} name={theirName} />
          </div>
        </div>
      </div>

      {/* Breakdown meters */}
      {pct != null && (
        <div className="mt-4 grid grid-cols-3 gap-2 text-center">
          <Metric label="Артисты" value={compat.artist_pct} />
          <Metric label="Вайб и жанры" value={compat.vibe_pct} />
          <Metric label="Общие треки" value={compat.track_pct} />
        </div>
      )}

      {/* Shared artists */}
      {compat.shared_artists.length > 0 && (
        <div className="mt-4">
          <div className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted">Общие исполнители</div>
          <div className="flex flex-wrap gap-1.5">
            {compat.shared_artists.map((a) => (
              <button
                key={a.id}
                type="button"
                onClick={() => navigate(`/artist-named/${encodeURIComponent(a.name)}`)}
                className="inline-flex items-center gap-1.5 rounded-full bg-raised py-1 pl-1.5 pr-3 text-xs font-medium transition hover:bg-hover"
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
        </div>
      )}

      {/* Shared tracks */}
      {compat.shared_tracks.length > 0 && (
        <div className="mt-4">
          <div className="mb-2 flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-muted">Любите оба</span>
            <Button small variant="ghost" icon="play" onClick={() => playList(compat.shared_tracks, 0, `Общее с ${theirName}`)}>
              Включить
            </Button>
          </div>
          <ul className="space-y-1">
            {compat.shared_tracks.slice(0, 5).map((t, i) => (
              <li key={t.id}>
                <button
                  type="button"
                  onClick={() => playList(compat.shared_tracks, i, `Общее с ${theirName}`)}
                  className="flex w-full items-center gap-2.5 rounded-xl px-2 py-1.5 text-left transition hover:bg-fg/[0.06]"
                >
                  <Cover src={t.cover_url ?? null} size={36} icon="note" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">{t.title}</span>
                    <span className="block truncate text-xs text-muted">{t.artist}</span>
                  </span>
                  <Icon name="play" size={14} className="shrink-0 text-muted" />
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Discover tracks from them */}
      {compat.discover_tracks.length > 0 && (
        <div className="mt-4 border-t border-line/60 pt-4">
          <div className="mb-2 flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-muted">Послушать у {theirName}</span>
            <Button small variant="primary" icon="play" onClick={() => playList(compat.discover_tracks, 0, `Открытия от ${theirName}`)}>
              Слушать микс
            </Button>
          </div>
          <ul className="space-y-1">
            {compat.discover_tracks.slice(0, 5).map((t, i) => (
              <li key={t.id}>
                <button
                  type="button"
                  onClick={() => playList(compat.discover_tracks, i, `Открытия от ${theirName}`)}
                  className="flex w-full items-center gap-2.5 rounded-xl px-2 py-1.5 text-left transition hover:bg-fg/[0.06]"
                >
                  <Cover src={t.cover_url ?? null} size={36} icon="note" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">{t.title}</span>
                    <span className="block truncate text-xs text-muted">{t.artist}</span>
                  </span>
                  <Icon name="play" size={14} className="shrink-0 text-muted" />
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function Metric({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-xl bg-raised px-2 py-2">
      <div className="text-sm font-bold tabular-nums">{value}%</div>
      <div className="truncate text-[11px] text-muted">{label}</div>
    </div>
  );
}
