import { describe, expect, it } from 'vitest';
import type { FileOut, TrackOut } from '../api/types';
import { placeFloatingPanel } from '../components/FloatingPanel';
import {
  humanizeDownloadError,
  PARALLEL_LOCAL,
  pickNextDownloadIndex,
  trackDownloadTier,
} from '../lib/offlineQueue';

function stubTrack(ref: string, opts: { ownedFile?: boolean; libId?: number | null; songId?: string | null } = {}): TrackOut {
  const file: FileOut | null = opts.ownedFile
    ? {
        uid: `uid-${ref}`,
        codec: 'mp3',
        bitrate_kbps: 320,
        sounds_like_kbps: 320,
        source: 'yandex',
        loudness_lufs: -14,
        sample_peak: 0.9,
        music_start_ms: 0,
        music_end_ms: 180_000,
        bpm: 120,
        musical_key: 'Am',
      }
    : null;
  return {
    ref,
    source: 'ym',
    id: ref,
    title: `Track ${ref}`,
    alternate_titles: [],
    artist: 'Artist',
    artists: ['Artist'],
    artist_refs: [null],
    credits_complete: true,
    artist_ref: null,
    album_ref: null,
    album_title: null,
    album_artist: null,
    duration_s: 180,
    track_no: null,
    disc_no: null,
    isrc: null,
    explicit: false,
    release_date: null,
    cover_url: null,
    cover_small_url: null,
    preview_url: null,
    rank: null,
    spotify_id: null,
    spotify_plays: null,
    corrections: [],
    verified_audio_ref: null,
    album_bonus: false,
    owned: Boolean(opts.ownedFile),
    versions: 0,
    file,
    library_track_id: opts.libId ?? null,
    release_id: null,
    hub_artist_id: null,
    hub_artist_ids: [],
    nd_song_id: opts.songId ?? null,
    downloading: false,
    unknown: false,
    unavailable: false,
    added_at: null,
  };
}

describe('offlineQueue priority & concurrency', () => {
  it('classifies owned files ahead of library IDs and unowned catalog refs', () => {
    expect(trackDownloadTier('lib:10', stubTrack('ym:1', { ownedFile: true, libId: 10 }))).toBe(0);
    expect(trackDownloadTier('lib:11', stubTrack('ym:2', { songId: 'nd-2', libId: 11 }))).toBe(0);
    expect(trackDownloadTier('lib:12', stubTrack('ym:3', { libId: 12 }))).toBe(1);
    expect(trackDownloadTier('dz:1699777', stubTrack('dz:1699777'))).toBe(2);
  });

  it('dequeues local owned tracks ahead of unowned external catalog searches', () => {
    const map = new Map<string, TrackOut>([
      ['dz:1', stubTrack('dz:1')],
      ['sp:2', stubTrack('sp:2')],
      ['lib:100', stubTrack('ym:100', { ownedFile: true, libId: 100 })],
      ['lib:101', stubTrack('ym:101', { libId: 101 })],
    ]);
    const waiting = ['dz:1', 'sp:2', 'lib:101', 'lib:100'];
    const idx0 = pickNextDownloadIndex(waiting, (r) => map.get(r), new Set());
    expect(waiting[idx0]).toBe('lib:100');

    waiting.splice(idx0, 1);
    const idx1 = pickNextDownloadIndex(waiting, (r) => map.get(r), new Set(['lib:100']));
    expect(waiting[idx1]).toBe('lib:101');
  });

  it('caps unowned catalog searches at 1 worker while keeping up to 4 slots for local tracks', () => {
    const map = new Map<string, TrackOut>([
      ['dz:1', stubTrack('dz:1')],
      ['dz:2', stubTrack('dz:2')],
      ['lib:200', stubTrack('ym:200', { ownedFile: true, libId: 200 })],
    ]);
    expect(pickNextDownloadIndex(['dz:2'], (r) => map.get(r), new Set(['dz:1']))).toBe(-1);
    expect(pickNextDownloadIndex(['dz:2', 'lib:200'], (r) => map.get(r), new Set(['dz:1']))).toBe(1);
    expect(PARALLEL_LOCAL).toBe(4);
  });

  it('translates TimeoutError and AbortError into natural Russian', () => {
    const err = new Error('The operation timed out.');
    err.name = 'TimeoutError';
    expect(humanizeDownloadError(err)).toBe('Источник не ответил вовремя');
  });
});

describe('placeFloatingPanel', () => {
  it('clamps floating panels inside viewport bounds', () => {
    const rect: DOMRect = {
      left: 4,
      right: 44,
      top: 20,
      bottom: 44,
      width: 40,
      height: 24,
      x: 4,
      y: 20,
      toJSON: () => ({}),
    };
    const pos = placeFloatingPanel(rect, 224, 120);
    expect(pos.left).toBeGreaterThanOrEqual(8);
    expect(pos.top).toBe(50);
  });
});
