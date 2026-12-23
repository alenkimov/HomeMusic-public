import { describe, expect, it } from 'vitest';
import { livePlaybackMs, retryStreamSource } from '../lib/karaokeClock';
import { rt } from '../lib/listenState';

describe('karaokeClock livePlaybackMs and retryStreamSource', () => {
  it('falls back to extrapolated clock when no active HTMLAudioElement is playing', () => {
    const prev = rt.audio;
    rt.audio = null;
    try {
      expect(livePlaybackMs({ pos: 12.5, at: 1000 }, 1250)).toBe(12750);
    } finally {
      rt.audio = prev;
    }
  });

  it('samples live audio.currentTime directly without waiting for timeupdate', () => {
    const prev = rt.audio;
    const fakeAudio: Partial<HTMLAudioElement> = {
      paused: false,
      ended: false,
      currentTime: 42.4,
      playbackRate: 1,
    };
    rt.audio = fakeAudio as HTMLAudioElement;
    try {
      const t0 = livePlaybackMs({ pos: 41.9, at: 1000 }, 2000);
      expect(t0).toBe(42400);
      const t1 = livePlaybackMs({ pos: 41.9, at: 1000 }, 2016);
      expect(t1).toBe(42416);
    } finally {
      rt.audio = prev;
    }
  });

  it('appends fresh=1 once when retrying a failed /api/listen/stream URL', () => {
    let assigned = '/api/listen/stream?ref=dz%3A555';
    let loaded = 0;
    const fakeAudio: Pick<HTMLAudioElement, 'src' | 'getAttribute' | 'load'> = {
      get src() {
        return assigned;
      },
      set src(v: string) {
        assigned = v;
      },
      getAttribute: () => assigned,
      load: () => {
        loaded += 1;
      },
    };

    retryStreamSource(fakeAudio);
    expect(assigned).toBe('/api/listen/stream?ref=dz%3A555&fresh=1');
    expect(loaded).toBe(0);

    retryStreamSource(fakeAudio);
    expect(assigned).toBe('/api/listen/stream?ref=dz%3A555&fresh=1');
    expect(loaded).toBe(1);
  });
});
