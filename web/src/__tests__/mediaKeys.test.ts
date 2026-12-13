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
    const a = rt.audio = audio as unknown as HTMLAudioElement;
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
});
