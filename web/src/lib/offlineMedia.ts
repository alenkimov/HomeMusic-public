import { api } from '../api/client';
import { noteCoverKept, readFile, writeFile } from './deviceFiles';
import { imageUrl } from './img';
import { translatePrefs, type LyricsOut, type LyricsTranslation } from './lyrics';
import { isNativeIos } from './nativeIos';
import { iosFileDownload, iosFileStat } from './nativeIosFs';
import { putTrack, translationKey, type KeptTrack } from './offlineDb';
import { hubFetch, hubReachable } from './reach';
import { setDeviceLyrics } from './trackLyrics';

const textBySong = new Map<string, KeptTrack>();
const textByTrack = new Map<number, KeptTrack>();

export function indexOfflineText(kept: KeptTrack): void {
  for (const song of [kept.info.nd_song_id, kept.track.nd_song_id]) {
    if (song) textBySong.set(song, kept);
  }
  if (kept.text?.track_id != null) textByTrack.set(kept.text.track_id, kept);
}

export function releaseOfflineText(had: KeptTrack): void {
  for (const song of [had.info.nd_song_id, had.track.nd_song_id]) {
    if (song && textBySong.get(song) === had) textBySong.delete(song);
  }
  const id = had.text?.track_id;
  if (id != null && textByTrack.get(id) === had) textByTrack.delete(id);
}

export function clearOfflineTextIndex(): void {
  textBySong.clear();
  textByTrack.clear();
}

export function bindOfflineDeviceLyrics(lookupKept: (ref: string) => KeptTrack | undefined): void {
  const keptLyrics = (ref: string, songId?: string | null): LyricsOut | null | undefined => {
    const kept = (songId ? textBySong.get(songId) : undefined) ?? lookupKept(ref);
    return kept?.texted ? kept.text : undefined;
  };
  const keptTranslation = (trackId: number, key: string): LyricsTranslation | undefined => {
    const kept = textByTrack.get(trackId);
    return kept?.translation?.key === key ? kept.translation.value : undefined;
  };
  setDeviceLyrics(keptLyrics, keptTranslation);
}

/** Persist a kept track's small cover to device storage (shared covers saved once). */
export async function keepOfflineCover(
  kept: KeptTrack,
  isCurrent: (k: KeptTrack) => boolean,
): Promise<void> {
  const url = kept.track.cover_small_url ?? kept.track.cover_url;
  if (!url) return;
  if (isNativeIos()) {
    if (!(await iosFileStat('covers', url))) await iosFileDownload('covers', url, imageUrl(url));
  } else if (!(await readFile('covers', url))) {
    const res = await hubFetch(imageUrl(url), { credentials: 'include' });
    if (!res.ok) throw new Error(`обложка: ${res.status}`);
    await writeFile('covers', url, await res.blob());
  }
  if (!isCurrent(kept)) return;
  kept.covered = true;
  await putTrack(kept);
  noteCoverKept(url, [kept.track.cover_url]);
}

export async function keepMissingOfflineCovers(
  items: Iterable<KeptTrack>,
  isCurrent: (k: KeptTrack) => boolean,
): Promise<void> {
  for (const kept of items) {
    if (kept.covered || !hubReachable()) continue;
    try {
      await keepOfflineCover(kept, isCurrent);
    } catch (e) {
      console.info("offline: a kept track's cover was not kept", kept.ref, e);
    }
  }
}

/** Fetch and persist lyrics (and active translation) alongside the kept track so they render offline. */
export async function keepOfflineText(
  kept: KeptTrack,
  isCurrent: (k: KeptTrack) => boolean,
): Promise<void> {
  try {
    const text = await api.lyrics({ nd_song_id: kept.info.nd_song_id ?? kept.track.nd_song_id ?? null, ref: kept.ref });
    const tr = translatePrefs();
    let translation: KeptTrack['translation'] = null;
    if (tr.on && text.track_id != null && text.kind !== 'none') {
      const value = await api.lyricsTranslation(text.track_id, tr.lang, tr.skip, false, text.variant_id).catch((e) => {
        console.debug('offline lyrics translation fetch failed', e);
        return null;
      });
      if (value) translation = { key: translationKey(text.track_id, tr.lang, tr.skip, text.variant_id), value };
    }
    if (!isCurrent(kept)) return;
    kept.texted = true;
    kept.text = text.kind === 'none' ? null : text;
    kept.translation = translation;
    await putTrack(kept);
    indexOfflineText(kept);
  } catch (e) {
    console.info("offline: a kept track's text was not asked for", kept.ref, e);
  }
}

export async function keepMissingOfflineTexts(
  items: readonly KeptTrack[],
  isCurrent: (k: KeptTrack) => boolean,
): Promise<void> {
  for (const kept of items) {
    if (!hubReachable()) return;
    if ((!kept.texted || kept.text === undefined) && isCurrent(kept)) {
      await keepOfflineText(kept, isCurrent);
    }
  }
}
