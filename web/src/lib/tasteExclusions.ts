import { api } from '../api/client';
import type { TasteExclusionsOut, TasteTrackExclusionIn } from '../api/types';
import { useHubQuery } from './query';
import { queryClient } from './queryClient';
import { qk } from './queryKeys';
import { toast, toastError } from './ui';

export function useTasteExclusions() {
  return useHubQuery({
    queryKey: qk.system.tasteExclusions(),
    queryFn: (signal) => api.tasteExclusions(signal),
    keep: 'taste-exclusions',
  });
}

export function isTrackExcludedFromTaste(
  data: TasteExclusionsOut | null | undefined,
  target: { track_id?: number | null; ref?: string | null; nd_song_id?: string | null },
): boolean {
  if (!data) return false;
  if (target.track_id != null && data.track_ids.includes(target.track_id)) return true;
  if (target.ref && data.refs.includes(target.ref)) return true;
  if (target.nd_song_id && data.nd_song_ids.includes(target.nd_song_id)) return true;
  return false;
}

export function isPlaylistExcludedFromTaste(
  data: TasteExclusionsOut | null | undefined,
  playlistId: number | null | undefined,
): boolean {
  if (!data || playlistId == null) return false;
  return data.playlist_ids.includes(playlistId);
}

function applyTasteExclusionsUpdate(res: TasteExclusionsOut) {
  queryClient.setQueryData(qk.system.tasteExclusions(), res);
  void queryClient.invalidateQueries({ queryKey: qk.forYou.all });
  void queryClient.invalidateQueries({ queryKey: qk.stats.all });
  void queryClient.invalidateQueries({ queryKey: qk.social.all });
}

export async function toggleTrackTasteExclusion(
  target: Omit<TasteTrackExclusionIn, 'excluded'>,
  nextExcluded: boolean,
): Promise<TasteExclusionsOut | null> {
  try {
    const res = await api.setTrackTasteExcluded({ ...target, excluded: nextExcluded });
    applyTasteExclusionsUpdate(res);
    toast(
      nextExcluded ? 'Трек не учитывается во вкусе и статистике' : 'Трек снова учитывается во вкусе',
      'success',
      undefined,
      false,
      { icon: nextExcluded ? 'eyeOff' : 'check' },
    );
    return res;
  } catch (err) {
    toastError(err);
    return null;
  }
}

export async function togglePlaylistTasteExclusion(
  playlistId: number,
  nextExcluded: boolean,
): Promise<TasteExclusionsOut | null> {
  try {
    const res = await api.setPlaylistTasteExcluded(playlistId, nextExcluded);
    applyTasteExclusionsUpdate(res);
    toast(
      nextExcluded ? 'Плейлист не учитывается во вкусе и статистике' : 'Плейлист снова учитывается во вкусе',
      'success',
      undefined,
      false,
      { icon: nextExcluded ? 'eyeOff' : 'check' },
    );
    return res;
  } catch (err) {
    toastError(err);
    return null;
  }
}
