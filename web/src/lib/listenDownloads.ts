import { api } from '../api/client';
import { startDownload } from './actions';
import { hubEvents } from './events';
import { updateMediaTitle } from './listenMedia';
import { getListenState, setState } from './listenState';

/** Queues one catalog track (the Hub downloads the file that was listened to, if any). */
export async function downloadRef(ref: string): Promise<boolean> {
  const r = await startDownload({ track_refs: [ref] });
  if (r) markQueued(ref);
  return !!r;
}

/** A download of this catalog track was queued elsewhere: rows show «качается». */
export function markQueued(ref: string) {
  setState({ downloads: new Map(getListenState().downloads).set(ref, 'queued') });
}

/** The playing track has just been downloaded to the server (a ♥, a transfer, «Скачать»). */
function reloadInfoOnceDownloaded(ref: string) {
  const s = getListenState();
  const track = s.track;
  if (!track || track.ref !== ref || s.info?.kind !== 'full') return;
  api.listen(track.ref).then(
    (info) => {
      if (getListenState().track !== track || info.kind !== 'library') return;
      setState({ info });
      updateMediaTitle();
    },
    (e) => console.debug('listen info reload after download failed', e),
  );
}

hubEvents.on('download', (d) => {
  const s = getListenState();
  const ref = d.track_ref;
  if (ref && d.status === 'done') reloadInfoOnceDownloaded(ref);
  if (ref && d.quiet && d.status === 'done' && s.downloads.get(ref) !== 'done') {
    setState({ downloads: new Map(s.downloads).set(ref, 'done') });
    return;
  }
  if (!ref || s.downloads.get(ref) !== 'queued') return;
  const nextMap = new Map(s.downloads);
  if (d.status === 'done') nextMap.set(ref, 'done');
  else if (d.status === 'failed' || d.status === 'cancelled' || d.status === 'needs_review') nextMap.delete(ref);
  else return;
  setState({ downloads: nextMap });
});
