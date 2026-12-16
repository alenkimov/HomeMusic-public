import { beforeEach, describe, expect, it } from 'vitest';
import { getListenState, rt, setAutoplayMode, setRepeatMode, setState } from '../lib/listenState';
import { appendAutoplay, clearUpcomingAutoplay, cycleRepeat, replaceAutoplay, toggleAutoplay } from '../lib/listenQueue';
import type { ListenTrack } from '../lib/listenTrack';

const mk = (ref: string, auto = false): ListenTrack => ({
  ref,
  title: ref,
  artist: 'Artist',
  nd_song_id: null,
  ...(auto ? { autoplay: { session: 's1', label: 'Похожие треки' } } : {}),
});

describe('autoplay queue helpers and mode toggles', () => {
  beforeEach(() => {
    rt.prefetchNext = () => {};
    rt.advance = () => false;
    setRepeatMode('off');
    setAutoplayMode(true);
    setState({
      track: mk('t1'),
      queue: [mk('t1'), mk('t2')],
      index: 0,
      phase: 'playing',
      context: 'playlist',
    });
  });

  it('appends autoplay tracks without duplicating existing refs', () => {
    appendAutoplay([mk('t2', true), mk('a1', true), mk('a2', true)]);
    expect(getListenState().queue.map((t) => t.ref)).toEqual(['t1', 't2', 'a1', 'a2']);
  });

  it('replaces only upcoming autoplay tracks while preserving remaining original tracks', () => {
    appendAutoplay([mk('a1', true), mk('a2', true)]);
    replaceAutoplay([mk('a3', true), mk('a4', true)]);
    expect(getListenState().queue.map((t) => t.ref)).toEqual(['t1', 't2', 'a3', 'a4']);
  });

  it('clears upcoming autoplay tracks when toggling autoplay off or enabling repeat', () => {
    appendAutoplay([mk('a1', true), mk('a2', true)]);
    toggleAutoplay(false);
    expect(getListenState().autoplay).toBe(false);
    expect(getListenState().queue.map((t) => t.ref)).toEqual(['t1', 't2']);

    toggleAutoplay(true);
    appendAutoplay([mk('a1', true), mk('a2', true)]);
    cycleRepeat();
    expect(getListenState().repeat).toBe('all');
    expect(getListenState().queue.map((t) => t.ref)).toEqual(['t1', 't2']);
  });

  it('keeps the currently playing autoplay track intact when clearing upcoming autoplay', () => {
    const a1 = mk('a1', true);
    const a2 = mk('a2', true);
    setState({ track: a1, queue: [mk('t1'), a1, a2], index: 1 });
    clearUpcomingAutoplay();
    expect(getListenState().queue.map((t) => t.ref)).toEqual(['t1', 'a1']);
  });

  it('auto-advances when autoplay arrives after the last track already ended', () => {
    let advanced = false;
    rt.advance = (auto) => {
      advanced = auto;
      return true;
    };
    setState({ track: mk('t2'), queue: [mk('t1'), mk('t2')], index: 1, phase: 'ended' });
    appendAutoplay([mk('a1', true)]);
    expect(advanced).toBe(true);
  });
});
