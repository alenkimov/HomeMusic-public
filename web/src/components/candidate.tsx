import { TrackTitle } from './TrackTitle';
import { useEffect, useRef, type ReactNode } from 'react';
import type { Candidate, FileOut, TrackOut } from '../api/types';
import { fmtDate, fmtDuration } from '../lib/format';
import { ServiceBadge } from './ServiceBadge';
import { listen, touchTrack, useListen, watchOnScreen } from '../lib/listen';
import { type ListenTrack } from '../lib/listenTrack';
import { ListenButton } from './catalog';
import { Icon } from './Icon';
import { SaveButton } from './PlaylistsButton';
import { TrackMenuButton } from './TrackMenu';
import { Cover, cx } from './ui';

/** A provider's file named like a catalog track: the Hub streams it (`/api/listen`) and downloads it by this ref.
 * The Hub remembers files it has just shown in search results or a download's details. */
export const fileRef = (c: Candidate) => `file:${c.provider}:${c.provider_id}`;

/** What a file says it is: its provider, its codec (hitmoz's are mp3; YouTube's `mp4a.*` is AAC), its bitrate. */
export function candidateFile(c: Candidate): FileOut {
  const audio = c.extra?.acodec;
  const codec = typeof audio === 'string' && audio !== 'none' ? audio : null;
  return {
    source: c.provider,
    bitrate_kbps: c.bitrate_kbps,
    codec: c.provider === 'hitmoz' || c.provider === 'hitmos_fm' ? 'mp3' : codec?.startsWith('mp4a.') ? 'aac' : codec,
    sounds_like_kbps: null,
    uid: null,
  };
}

/** A file as a row of a track list (a download's «Выберите файл»): a song of no catalog, as the Hub makes one of a
 * file (`mixes.wave`), its file said beside it. */
export const candidateTrack = (c: Candidate): TrackOut & { page_url: string } => ({
  ref: fileRef(c), source: 'file', id: c.provider_id, title: c.title, alternate_titles: [],
  artist: c.artist, artists: [c.artist], artist_refs: [], credits_complete: false, artist_ref: null,
  album_ref: null, album_title: c.album, album_artist: null, duration_s: c.duration_s, track_no: null, disc_no: null,
  isrc: null, explicit: c.explicit, release_date: null, cover_url: c.cover_url, cover_small_url: c.cover_url,
  preview_url: null, rank: null, spotify_id: null, spotify_plays: null, corrections: [], verified_audio_ref: null,
  album_bonus: false, owned: false, versions: 0, file: candidateFile(c), library_track_id: null, release_id: null,
  hub_artist_id: null, hub_artist_ids: [], nd_song_id: null, downloading: false, unknown: false, unavailable: false,
  added_at: null, page_url: c.page_url,
});

const fileTrack = (c: Candidate): ListenTrack => ({
  ref: fileRef(c),
  title: c.title,
  artist: c.artist,
  album: c.album ?? undefined,
  cover_url: c.cover_url,
  page_url: c.page_url,
  duration_s: c.duration_s,
});

/** Plays the files of one search from `c` on. */
function listenFiles(list: readonly Candidate[], c: Candidate) {
  const tracks = list.map(fileTrack);
  const i = Math.max(0, list.indexOf(c));
  listen(tracks[i], tracks);
}

/** Uploads before this date predate the law of 2026-03-01 that got tracks edited (PLAN 3.2). */
const CENSORSHIP_LAW = '2026-03-01';

/** What a file says about censorship: its re-uploader's word, else its upload date (as the Hub's
 * `trusted_original`: an official YouTube Music copy doesn't count by date, labels replace its audio in place). */
function censorship(c: Candidate): { text: string; tone: 'good' | 'bad' } | null {
  const marker = c.extra?.uncensored;
  if (marker === true) return { text: 'без цензуры', tone: 'good' };
  if (marker === false) return { text: 'с цензурой', tone: 'bad' };
  const old = c.upload_date && c.upload_date < CENSORSHIP_LAW;
  if (old && c.explicit !== false && c.extra?.source !== 'ytmusic') return { text: 'до 01.03.2026', tone: 'good' };
  return null;
}

/** A raw downloadable file from a provider (hitmoz / hitmos.fm / YouTube / a re-upload …). With `queue` (the
 * search's files it is among) it can be listened to: ▷ plays the list from it on, and while the row is on screen
 * the Hub opens the file in the background (`watchOnScreen`), so the tap starts at once. ♥ downloads that very file
 * and stars it after the import, like ♥ on a catalog track. */
export function CandidateRow({ c, action, queue }: { c: Candidate; action?: ReactNode; queue?: readonly Candidate[] }) {
  const ref = fileRef(c);
  const listenable = !!queue;
  const rowRef = useRef<HTMLDivElement>(null);
  const current = useListen((s) => listenable && s.track?.ref === ref);
  useEffect(() => (rowRef.current && listenable ? watchOnScreen(rowRef.current, ref) : undefined), [ref, listenable]);
  const str = (k: string) => (typeof c.extra?.[k] === 'string' ? (c.extra[k] as string) : null);
  // hitmoz's full title with the version; a re-upload's own title ("Трек – Исполнитель (без цензуры)")
  const version = str('full_title') ?? str('original_title');
  const channel = c.extra?.reupload ? str('channel') : null;
  const mark = censorship(c);
  const facts = [
    c.bitrate_kbps ? `${c.bitrate_kbps} kbps` : null,
    fmtDuration(c.duration_s) || null,
    c.upload_date ? `загружен ${fmtDate(c.upload_date)}` : null,
  ].filter(Boolean);
  return (
    <div ref={rowRef} className={cx('flex gap-3 py-3 pl-4', listenable ? 'pr-1' : 'pr-4')}>
      <Cover src={c.cover_url} size={52} />
      <div className="min-w-0 flex-1">
        <div className={cx('truncate text-[15px]', current && 'text-accent')}><TrackTitle title={c.title} track={c} /></div>
        <div className="truncate text-[13px] text-muted">{[c.artist, c.album, c.year].filter(Boolean).join(' · ')}</div>
        {version && version !== c.title && <div className="truncate text-xs text-dim">{version}</div>}
        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
          <ServiceBadge service={c.provider} className="rounded bg-fg/8 px-1.5 py-0.5 font-medium text-fg" />
          {mark && (
            <span className={cx('rounded px-1.5 py-0.5 font-medium', mark.tone === 'good' ? 'bg-accent/15 text-accent' : 'bg-warn/15 text-warn')}>
              {mark.text}
            </span>
          )}
          {channel && <span className="max-w-full truncate">канал {channel}</span>}
          {facts.map((f) => (
            <span key={f as string}>{f}</span>
          ))}
          {c.score ? <span className="text-dim">совпадение {Math.round(c.score * 100)}%</span> : null}
          {c.page_url && (
            <a href={c.page_url} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-0.5 text-dim underline-offset-2 hover:underline" aria-label="Открыть страницу источника">
              источник <Icon name="external" size={12} />
            </a>
          )}
        </div>
        {action && <div className="mt-2">{action}</div>}
      </div>
      {queue && (
        <div className="flex shrink-0 items-center self-center">
          <SaveButton refId={ref} title={c.title} className="!w-10" />
          <span onPointerDown={() => touchTrack(ref)}>
            <ListenButton track={{ ref, title: c.title }} onListen={() => listenFiles(queue, c)} />
          </span>
          <TrackMenuButton track={{ ...fileTrack(c), listen: fileTrack(c) }} className="w-8" />
        </div>
      )}
    </div>
  );
}
