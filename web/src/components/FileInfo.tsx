import { useEffect, useState } from 'react';
import type { FileOut, ListenOut } from '../api/types';
import { providerLabel } from '../lib/format';
import { Link } from '../lib/router';
import { ServiceBadge, ServiceIcon, ServiceText } from './ServiceBadge';
import { Icon } from './Icon';
import { IconButton, Spinner, cx } from './ui';

/** What plays, as a player says it: where the file came from — the mark of its source — then what it is and its
 * bitrate («MP3 · 320 кбит/с»). The Hub tells it with the file it picked (`ListenOut`): an own file says all of it, a
 * file still at its source only the source and, when the source names one, the bitrate. */

const CODECS: Record<string, string> = { mp3: 'MP3', flac: 'FLAC', opus: 'Opus', aac: 'AAC', vorbis: 'OGG', alac: 'ALAC', wav: 'WAV', pcm_s16le: 'WAV' };
const LOSSLESS = new Set(['flac', 'alac', 'wav', 'pcm_s16le']);

/** «MP3 · 320 кбит/с» of the file (empty: the Hub does not know). A lossless file says no bitrate: it tells nothing. */
/** What a file is said by: where it came from, what it is, its bitrate and what it sounds like — of the library's
 * own (`FileOut`), of what the player plays (`ListenOut`), of a file a download was offered. */
export type FileLook = Partial<Pick<FileOut, 'source' | 'codec' | 'bitrate_kbps' | 'sounds_like_kbps'>>;

export function fileWords(info: FileLook | null | undefined, short = false): string {
  if (!info) return '';
  const codec = info.codec ? (CODECS[info.codec.toLowerCase()] ?? info.codec.toUpperCase()) : '';
  const rate = info.bitrate_kbps && !(info.codec && LOSSLESS.has(info.codec.toLowerCase())) ? (short ? String(info.bitrate_kbps) : `${info.bitrate_kbps} кбит/с`) : '';
  return [codec, rate].filter(Boolean).join(short ? ' ' : ' · ');
}

/** In a line of text: the source's mark, then the file's words; yellow when the file sounds like less than it says. */
export function FileInfo({ info, className }: { info: FileLook | null | undefined; className?: string }) {
  const words = fileWords(info, true);
  if (!info || (!info.source && !words)) return null;
  return (
    <span className={cx(className, info.sounds_like_kbps ? '!text-warn' : undefined)} title={[providerLabel(info.source), fileWords(info), info.sounds_like_kbps ? `по звуку около ${info.sounds_like_kbps} кбит/с` : ''].filter(Boolean).join(' · ')}>
      {info.source && <ServiceBadge service={info.source} iconOnly={!!words} size={13} className={words ? "mr-1" : undefined} />}
      {words}
    </span>
  );
}

/** The file's line of a player, whatever the player is doing with the track. Playing: the file (`FileInfo`). Being
 * looked for: a ring that turns and «Ищу файл…». Found and being opened: the source's mark and «YouTube · загрузка…»
 * — in words, not as a bar: what takes the seconds is the source opening the file, and nothing says how far along
 * that is (once it opens the track plays, the rest comes as it plays); a bar would be an ornament. Not playing: the
 * source and what went wrong, in red («YouTube · не отдал файл»), the whole of it under the mouse. The line of the
 * artists above it stays the artists'. */
export function PlayLine({ phase, info, error, file, steady, local, className }: {
  phase: string; info: ListenOut | null | undefined; error?: string | null;
  /** the sound comes from this device: it is being read, not loaded — the file is said, not «загрузка…» */
  local?: boolean;
  /** the track's own file as its list knows it: shown until the Hub says what plays */
  file?: FileOut | null;
  /** the file's own line (a player's third line), not a status beside the artists: an own file — opened in a moment —
   * is said at once, with the name, not after a «загрузка…» of its own */
  steady?: boolean;
  className?: string;
}) {
  if (phase === 'error') {
    const message = error || 'не играет';
    const text = [providerLabel(info?.source), message].filter(Boolean).join(' · ');
    return (
      <span className={cx(className, '!text-danger')} title={text}>
        {info?.source ? <><ServiceBadge service={info.source} /> · </> : <Icon name="alert" size={13} className="mr-1 inline-block align-[-0.15em]" />}
        <ServiceText text={message} />
      </span>
    );
  }
  const own = info?.source ? (info.kind === 'library' ? info : null) : file?.source ? file : null;
  if (phase === 'resolving' || phase === 'loading') {
    if ((steady || local) && own) return <FileInfo info={own} className={className} />;
    if (local && info?.source) return <FileInfo info={info} className={className} />;
    // no source is picked yet: it is being looked for. One is: its file is being opened — «YouTube · загрузка…»
    if (!info?.source) return <Looking className={className} />;
    return (
      <span className={className} role="status">
        <ServiceBadge service={info.source} size={13} /> · загрузка…
      </span>
    );
  }
  if (!info?.source) return own ? <FileInfo info={own} className={className} /> : null;
  return <FileInfo info={info} className={className} />;
}

/** «Ищу файл…» — only once the looking has lasted (`LOOKING_SHOWN_MS`): a file is found in a fraction of a second
 * as a rule, and a word that flashes up for it at every switch of the track was noise. Until then the line is
 * there, empty, so nothing under it moves. */
const LOOKING_SHOWN_MS = 700;
function Looking({ className }: { className?: string }) {
  const [shown, setShown] = useState(false);
  useEffect(() => {
    const t = window.setTimeout(() => setShown(true), LOOKING_SHOWN_MS);
    return () => window.clearTimeout(t);
  }, []);
  if (!shown) return <span className={className} aria-hidden="true">{'\u00a0'}</span>;
  return (
    <span className={className} role="status">
      <span className="hm-spin mr-1.5 inline-block h-3 w-3 rounded-full border-[1.5px] border-fg/25 border-t-fg/80 align-[-0.15em]" />
      Ищу файл…
    </span>
  );
}

/** The file's row of the full player's card (`pages/Player.tsx`, under the artists and the album): the source
 * by its mark alone (in the place of the pictures above it, not in a circle of its own), the file's words, its
 * current state (loading from network, playback error, or quality warning). An own file's row opens «Файлы трека» —
 * the track's files and their journal, how each came; no arrow, as the rows above it have none. On its right, where
 * an artist's row has its ♥: the magnifier, to find another file (`onFind`). */
export function FileRow({ info: told, file, trackId, phase, error, waiting, local, onFind }: {
  info: ListenOut | null | undefined;
  /** the track's own file as its list knows it (`trackId`: the track): its row until the Hub says what plays */
  file?: FileOut | null; trackId?: number | null;
  phase?: string; error?: string | null; waiting?: boolean; local?: boolean;
  onFind?: () => void;
}) {
  const info: Pick<ListenOut, 'source' | 'codec' | 'bitrate_kbps' | 'sounds_like_kbps' | 'kind' | 'track_id'> | null =
    told?.source ? told : file?.source ? { ...file, kind: 'library', track_id: trackId ?? null } : null;
  const isError = phase === 'error';
  const loadingNet = !!waiting && !local;
  const row = 'group/file flex min-w-0 flex-1 items-center gap-3';

  if (!info?.source) {
    if (!isError && !waiting) return null;
    const message = error || 'не играет';
    return (
      <div className="flex min-h-16 items-center gap-2 py-2" role={isError ? 'alert' : 'status'}>
        <div className={row}>
          <span className="flex h-12 w-12 shrink-0 items-center justify-center">
            {isError ? <Icon name="alert" size={24} className="text-danger" /> : <Spinner size={20} className="text-muted" />}
          </span>
          <span className="min-w-0 flex-1">
            {isError ? (
              <>
                <span className="block text-[15px] font-medium text-danger">Не удалось воспроизвести</span>
                <span className="block select-text wrap-anywhere text-[13px] text-danger/90"><ServiceText text={message} /></span>
              </>
            ) : (
              <span className="block text-[15px] font-medium text-muted">Ищу файл…</span>
            )}
          </span>
        </div>
        {onFind && <IconButton icon="search" label="Выбрать файл" onClick={onFind} className="-mr-2 shrink-0 text-muted hover:text-fg" />}
      </div>
    );
  }

  const words = fileWords(info);
  const journal = info.kind === 'library' && info.track_id ? `/file/${info.track_id}` : null;
  const sourceName = providerLabel(info.source);
  const subtitle = isError ? (
    <span className="block select-text wrap-anywhere text-[13px] text-danger" role="alert">
      {words && <>{sourceName} · </>}
      <ServiceText text={error || 'не играет'} />
    </span>
  ) : loadingNet ? (
    <span className="block text-[13px] text-muted" role="status">
      {words && <>{sourceName} · </>}загрузка…
    </span>
  ) : (
    <span className="block text-[13px] text-muted">
      {words && sourceName}
      {info.kind === 'full' && <>{words && ' · '}играет из источника, на сервер ещё не скачан</>}
    </span>
  );
  const body = (
    <>
      <span className="flex h-12 w-12 shrink-0 items-center justify-center">
        <ServiceIcon service={info.source} size={30} />
      </span>
      <span className="min-w-0 flex-1">
        <span className={cx('block truncate text-[15px] font-medium', journal && 'group-hover/file:underline')}>{words || sourceName}</span>
        {subtitle}
        {info.sounds_like_kbps ? <span className="block text-[13px] text-warn">По звуку около {info.sounds_like_kbps} кбит/с: похоже, файл сделан из худшего</span> : null}
      </span>
    </>
  );
  return (
    <div className={cx('-mx-2.5 flex min-h-16 select-none items-center gap-2 rounded-xl px-2.5 py-2 transition-colors duration-150', journal && 'hover:bg-fg/[0.06] active:bg-fg/[0.11]')}>
      {journal
        ? <Link to={journal} className={row} title="Файлы трека: откуда каждый, какой играет">{body}</Link>
        : <div className={row}>{body}</div>}
      {onFind && <IconButton icon="search" label={info.kind === 'library' ? 'Найти другой файл' : 'Выбрать файл'} onClick={onFind} className="-mr-1 shrink-0 text-muted hover:text-fg" />}
    </div>
  );
}
