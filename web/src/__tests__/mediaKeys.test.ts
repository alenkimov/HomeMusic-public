import { afterEach, describe, expect, it, vi } from 'vitest';
import { rt, setState } from '../lib/listenState';
import { cancelFade, pauseAudio, playAudio, setMediaPlaybackState, updateMediaSession } from '../lib/listenMedia';

afterEach(() => {
  cancelFade();
  rt.audio = null;
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('media key routing', () => {
  it.each([0, 60, 300])('routes a second press after %i ms to play', (delay) => {
    vi.useFakeTimers();
    const actions = new Map<string, () => void>();
    const mediaSession = {
      playbackState: 'playing',
      setActionHandler: (action: string, handler: () => void) => actions.set(action, handler),
      setPositionState: vi.fn(),
    };
    vi.stubGlobal('navigator', { mediaSession });
    vi.stubGlobal('MediaMetadata', class {});
    vi.stubGlobal('window', { setInterval, clearInterval });
    vi.stubGlobal('document', { hidden: false });
    const audio = {
      paused: false, currentTime: 42, duration: 180, playbackRate: 1,
      pause() { this.paused = true; },
      play: vi.fn(async () => {
        if (audio.paused) setMediaPlaybackState('playing');
        audio.paused = false;
      }),
    };
    Reflect.set(rt, 'audio', audio);
    const a = rt.audio!;
    const track = { ref: 'dz:1', artist: 'Artist', title: 'Title', duration_s: 180 };
    setState({ track, phase: 'playing' });
    updateMediaSession(track, { pause: () => pauseAudio(a), resume: () => playAudio(a, true), seek: vi.fn(), next: null, prev: vi.fn() });
    const key = () => actions.get(mediaSession.playbackState === 'playing' ? 'pause' : 'play')!();
    key();
    expect(mediaSession.playbackState).toBe('paused');
    expect(mediaSession.setPositionState).toHaveBeenLastCalledWith(expect.objectContaining({ position: 42 }));
    vi.advanceTimersByTime(delay);
    key();
    vi.advanceTimersByTime(500);
    expect(audio.play).toHaveBeenCalledOnce();
    expect(mediaSession.playbackState).toBe('playing');
    expect(a.paused).toBe(false);
  });

  it('publishes album, current position, and seek updates to MediaSession', () => {
    const actions = new Map<string, (d?: MediaSessionActionDetails) => void>();
    const mediaSession = {
      metadata: null as { title?: string; artist?: string; album?: string } | null,
      playbackState: 'none',
      setActionHandler: (action: string, handler: (d?: MediaSessionActionDetails) => void) => actions.set(action, handler),
      setPositionState: vi.fn(),
    };
    vi.stubGlobal('navigator', { mediaSession });
    vi.stubGlobal('MediaMetadata', class {
      title: string;
      artist: string;
      album: string;
      constructor(init: MediaMetadataInit) {
        this.title = init.title ?? '';
        this.artist = init.artist ?? '';
        this.album = init.album ?? '';
      }
    });
    vi.stubGlobal('window', { location: { origin: 'https://music.example' }, setInterval, clearInterval });

    const seekSpy = vi.fn();
    const track = { ref: 'dz:2', artist: 'Daft Punk', title: 'Instant Crush', album: 'RAM', duration_s: 337 };
    setState({ track, phase: 'playing', position: 65, duration: 337 });
    updateMediaSession(track, { pause: vi.fn(), resume: vi.fn(), seek: seekSpy, next: null, prev: vi.fn() });

    expect(mediaSession.metadata?.album).toBe('RAM');
    expect(mediaSession.playbackState).toBe('playing');
    expect(mediaSession.setPositionState).toHaveBeenLastCalledWith({ duration: 337, playbackRate: 1, position: 65 });

    actions.get('seekto')?.({ action: 'seekto', seekTime: 80 });
    expect(seekSpy).toHaveBeenCalledWith(80);
    // Keep seekbackward/seekforward unset so iOS lock screen shows prev/next track instead of ±10s skip.
    expect(actions.get('seekbackward')).toBeNull();
    expect(actions.get('seekforward')).toBeNull();
  });
});
