import { describe, expect, it } from 'vitest';
import { playbackRef, sourceOf } from '../lib/listenState';
import type { ListenTrack } from '../lib/listenTrack';

const baseTrack: ListenTrack = {
  ref: 'dz:123',
  title: 'Test Track',
  artist: 'Test Artist',
  duration_s: 180,
};

describe('listenState playbackRef and sourceOf', () => {
  it('prefers lib:<id> for library tracks and keeps raw ref for uploads or catalog tracks', () => {
    expect(playbackRef(baseTrack)).toBe('dz:123');
    expect(playbackRef({ ...baseTrack, library_track_id: 55 })).toBe('lib:55');
    expect(playbackRef({ ...baseTrack, ref: 'up:9', library_track_id: 55 })).toBe('up:9');
    expect(playbackRef({ ...baseTrack, ref: 'file:abc', library_track_id: 55 })).toBe('file:abc');
  });

  it('builds clean network stream URLs without legacy heard/wave SW query flags', () => {
    const src = sourceOf({ ...baseTrack, library_track_id: 77, verified_audio_ref: 'yt:abc' }, 'liked');
    expect(src.ref).toBe('lib:77');
    expect(src.localFile).toBeNull();
    expect(src.network).toContain('/api/listen/stream?ref=lib%3A77');
    expect(src.network).toContain('audio_ref=yt%3Aabc');
    expect(src.network).not.toContain('heard=1');
    expect(src.network).not.toContain('wave=');
    expect(src.url).toBe(src.network);
  });
});
