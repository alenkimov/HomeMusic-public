import type { ReactNode } from 'react';
import type { TrackOut } from '../api/types';
import { cycleListShuffle, useListen } from '../lib/listen';
import { playAll } from '../lib/playList';
import { listPolicy, useListShuffle } from '../lib/playbackModes';
import { Icon } from './Icon';
import { Cover, IconButton } from './ui';

/** ▶ and the per-list shuffle toggle at the right of a list's head. Shuffle is remembered per `listId` (playlists,
 * «Любимое», albums, artists, selections); fixed-order feeds («Микс дня», «Открытия недели») show it disabled. */
export function PlayPair({ tracks, context, listId, onPlay }: {
  tracks: readonly TrackOut[];
  context?: string;
  listId?: string | null;
  onPlay?: () => void;
}) {
  const policy = listPolicy(listId, context);
  const savedMode = useListShuffle(listId, context);
  const playingThis = useListen((s) => !!listId && s.listId === listId && !!s.track);
  const activeMode = useListen((s) => (s.smart ? 'smart' : s.shuffle ? 'on' : 'off'));
  const mode = !policy.allowShuffle ? 'off' : playingThis ? activeMode : savedMode;
  const shuffleOn = mode !== 'off';
  const smart = mode === 'smart';
  const label = !policy.allowShuffle
    ? 'Перемешивание недоступно — треки идут в подобранном порядке'
    : !shuffleOn
      ? 'Включить перемешивание'
      : smart
        ? 'Умное перемешивание включено — выключить'
        : policy.allowSmart
          ? 'Перемешивание включено — включить умное'
          : 'Перемешивание включено — выключить';
  return (
    <div className="flex shrink-0 items-center gap-2">
      <IconButton
        icon={smart ? 'shuffleSmart' : 'shuffle'}
        size={23}
        aria-pressed={shuffleOn}
        disabled={!policy.allowShuffle}
        label={label}
        onClick={() => cycleListShuffle(listId, context)}
        className={!policy.allowShuffle ? 'text-muted' : shuffleOn ? '!text-accent' : 'text-muted hover:text-fg'}
      />
      <button
        type="button"
        aria-label="Слушать"
        title="Слушать"
        onClick={() => (onPlay ? onPlay() : playAll(tracks, { context, listId }))}
        className="flex size-12 shrink-0 items-center justify-center rounded-full bg-accent text-on-accent transition hover:scale-105 active:scale-95"
      >
        <Icon name="play" size={23} filled className="translate-x-0.5" />
      </button>
    </div>
  );
}

// Container width drives both the loaded header and its placeholder.
export function Hero({ cover, round, title, mark, sub, right, kicker, art, tracks, context, listId, onPlay, onCover }: { cover?: string | null; round?: boolean; title: string; /** after the name: the mark of «Наведение порядка» */ mark?: ReactNode; sub?: ReactNode; right?: ReactNode; kicker?: string; art?: ReactNode; tracks?: readonly TrackOut[]; context?: string; listId?: string | null; onPlay?: () => void; onCover?: () => void }) {
  const play = tracks?.length ? <PlayPair tracks={tracks} context={context} listId={listId} onPlay={onPlay} /> : null;
  const picture = art ?? <Cover src={cover} round={round} icon={round ? 'user' : 'disc'} alt="" className="aspect-square size-full" />;
  return (
    <div className="@container">
      <div className="hm-record">
        {onCover ? (
          <button type="button" onClick={onCover} aria-label="Открыть обложку" title="Открыть обложку" className="hm-record-art active:scale-[.98]">
            {picture}
          </button>
        ) : <div className="hm-record-art">{picture}</div>}
        <div className="hm-record-copy">
          {kicker && <div className="mb-1 text-[13px] font-medium text-muted">{kicker}</div>}
          <h2 data-list-title title={title} className="hm-record-name line-clamp-2 wrap-anywhere">
            {title}{mark && <span className="ml-2 inline-flex align-middle empty:hidden">{mark}</span>}
          </h2>
          {sub && <div className="mt-2 text-sm text-muted wrap-anywhere">{sub}</div>}
        </div>
        {(right || play) && <div className="hm-record-actions">{right}{play}</div>}
      </div>
    </div>
  );
}
