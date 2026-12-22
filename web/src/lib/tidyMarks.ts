import { useEffect, useSyncExternalStore } from 'react';
import { api } from '../api/client';
import type { TidyProposalOut } from '../api/types';
import { hubEvents } from './events';
import { onTrackEdited } from './queryClient';

/** What «Наведение порядка» offers to put right, by what it is about: the pages mark a track's row, an album's or an
 * artist's name, the lines of a text, and the mark leads to the proposal (`tidyPath`). One index per signed-in
 * session (`/api/tidy/marks`), asked anew when somebody answers, a look-through ends or the library changes. */

export type MarkSubject = { track: number } | { album: number } | { artist: number };

/** The kinds a text's lines are marked with; the other kinds mark the name of their subject. */
const TEXT_KINDS: ReadonlySet<TidyProposalOut['kind']> = new Set(['lyrics', 'uncensor']);

const NONE: TidyProposalOut[] = [];
let rows: TidyProposalOut[] = [];
let index = new Map<string, TidyProposalOut[]>();
const listeners = new Set<() => void>();

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

const keyOf = (type: string, id: number) => `${type}:${id}`;

export type MarkProposal = Pick<TidyProposalOut, 'id' | 'kind' | 'subject_type' | 'subject_id'> & {
  show: Pick<TidyProposalOut['show'], 'keep_id' | 'of_id' | 'into_id'>;
};

function peerSubjectOf(p: MarkProposal): { type: string; id: number } | null {
  if (p.subject_type === 'track' && (p.kind === 'double' || p.kind === 'listen' || p.kind === 'version')) {
    const peer = p.show.keep_id ?? p.show.of_id;
    return typeof peer === 'number' && peer > 0 && peer !== p.subject_id ? { type: 'track', id: peer } : null;
  }
  if (p.subject_type === 'artist' && (p.kind === 'artist' || p.kind === 'twin')) {
    const peer = p.show.into_id;
    return typeof peer === 'number' && peer > 0 && peer !== p.subject_id ? { type: 'artist', id: peer } : null;
  }
  return null;
}

export function indexTidyMarks<T extends MarkProposal>(open: T[]): Map<string, T[]> {
  const next = new Map<string, T[]>();
  const put = (key: string, p: T) => next.set(key, [...(next.get(key) ?? []), p]);
  for (const p of open) {
    put(keyOf(p.subject_type, p.subject_id), p);
    const peer = peerSubjectOf(p);
    if (peer) put(keyOf(peer.type, peer.id), p);
  }
  return next;
}

function setMarks(open: TidyProposalOut[]) {
  rows = open;
  index = indexTidyMarks(rows);
  for (const listener of listeners) listener();
}

/** A decided proposal is gone from the marks at once (the index is asked anew after it too). */
export function dropMark(id: number) {
  setMarks(rows.filter((p) => p.id !== id));
}

function lookup(on: MarkSubject | null | undefined): TidyProposalOut[] {
  if (!on) return NONE;
  const [type, id] = 'track' in on ? ['track', on.track] : 'album' in on ? ['album', on.album] : ['artist', on.artist];
  if (!id || id <= 0) return NONE;
  return index.get(keyOf(type, id)) ?? NONE;
}

/** The open proposals about the subject; `text`: those of its text, else those of its name. */
export function useTidyMarks(on: MarkSubject | null | undefined, text = false): TidyProposalOut[] {
  const all = useSyncExternalStore(subscribe, () => lookup(on));
  const some = all.filter((p) => TEXT_KINDS.has(p.kind) === text);
  return some.length === all.length ? all : some.length ? some : NONE;
}

/** Where a proposal is answered: its tab of «Наведение порядка», scrolled to it. */
export const tidyPath = (p: TidyProposalOut) => `/tidy?tab=${p.tab}&p=${p.id}`;

const QUIET_MS = 15_000;

export function useTidyMarksSync(account: number | null | undefined) {
  useEffect(() => {
    if (account == null) return;
    let request: AbortController | undefined;
    let timer: number | undefined;
    let loadedAt = 0;
    const load = () => {
      loadedAt = Date.now();
      request?.abort();
      const controller = new AbortController();
      request = controller;
      void api.tidyMarks(controller.signal).then((open) => {
        if (!controller.signal.aborted) setMarks(open);
      }).catch(() => { /* the last marks stay while the Hub is unreachable */ });
    };
    const refresh = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(load, 300);
    };
    // the Hub's background work (a track checked, a discography looked through) says «checked» every few seconds while
    // it goes: the marks are read again at most every `QUIET_MS` then — every open app asked for them each time, a
    // heavy read three times every three seconds. An answer given (here or elsewhere) is shown at once.
    const later = () => {
      if (timer !== undefined && Date.now() - loadedAt < QUIET_MS) return;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => { timer = undefined; load(); }, Math.max(300, loadedAt + QUIET_MS - Date.now()));
    };
    const offTidy = hubEvents.on('tidy', ({ kind }) => (kind === 'checked' ? later() : refresh()));
    const offLibrary = hubEvents.on('library', ({ kind }) => {
      if (kind === 'changed' || kind === 'imported') refresh();
    });
    const offReconnect = hubEvents.on('reconnect', refresh);
    const offEdited = onTrackEdited(refresh);
    load();
    return () => {
      request?.abort();
      window.clearTimeout(timer);
      offTidy();
      offLibrary();
      offReconnect();
      offEdited();
      setMarks([]);
    };
  }, [account]);
}
