import { imageUrl } from '../lib/img';
import { useListen } from '../lib/listenState';
import { isUpload } from '../lib/listenTrack';

function formatClock(seconds: number): string {
  const safe = Number.isFinite(seconds) && seconds > 0 ? Math.floor(seconds) : 0;
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${mins}:${secs < 10 ? '0' : ''}${secs}`;
}

/**
 * Visually hidden DOM mirror compatible with Web Scrobbler's built-in «Navidrome» connector
 * (`src/connectors/navidrome.ts`). Adding the Hub origin under Custom URL Patterns → Navidrome
 * enables free Last.fm / ListenBrainz browser scrobbling without rebuilding the extension.
 */
export function ScrobblerBridge() {
  const track = useListen((s) => s.track);
  const phase = useListen((s) => s.phase);
  const posSec = useListen((s) => Math.floor(s.position));
  const durSec = useListen((s) => Math.floor(s.duration > 0 ? s.duration : (s.track?.duration_s ?? 0)));

  if (!track || isUpload(track)) return null;

  const isPlaying = phase === 'playing';
  const cover = track.cover_url ? imageUrl(track.cover_url) : '';

  return (
    <div className="music-player-panel sr-only" aria-hidden="true" data-hm-scrobbler="navidrome">
      <span className="songTitle">{track.title}</span>
      <span className="songArtist">{track.artist}</span>
      <span className="songAlbum">{track.album ?? ''}</span>
      <span className="current-time">{formatClock(posSec)}</span>
      <span className="duration">{formatClock(durSec)}</span>
      {!isPlaying && <span className="img-rotate-pause" />}
      {cover && <img className="img-content" src={cover} alt="" decoding="async" />}
    </div>
  );
}
