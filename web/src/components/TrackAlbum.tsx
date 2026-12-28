import { useState } from 'react';
import { api } from '../api/client';
import type { TrackAlbumChoice } from '../api/types';
import { useDebounced } from '../lib/hooks';
import { imageUrl } from '../lib/img';
import { useHubQuery } from '../lib/query';
import { invalidateTrackEdited } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { attempt, confirmDialog } from '../lib/ui';
import { AlbumRow } from './Album';
import { SearchPill } from './SearchPill';
import { ErrorState, Sheet, Spinner } from './ui';

export async function detachTrackAlbum(trackId: number, album: string) {
  if (!await confirmDialog({ title: 'Убрать из альбома?', body: `Трек останется в библиотеке без связи с «${album}».`,
    okLabel: 'Убрать из альбома' })) return;
  if (await attempt(() => api.setTrackAlbum(trackId, { album_id: null }), 'Трек теперь без альбома')) {
    invalidateTrackEdited();
  }
}

export function TrackAlbum({ trackId, onClose }: { trackId: number; onClose: () => void }) {
  const [query, setQuery] = useState('');
  const [busy, setBusy] = useState(false);
  const q = useDebounced(query.trim(), 250);
  const results = useHubQuery({
    queryKey: qk.catalog.trackAlbum(trackId, q),
    queryFn: (signal) => api.trackAlbumSuggestions(trackId, q, signal),
  });
  const save = async (choice: TrackAlbumChoice) => {
    setBusy(true);
    const result = await attempt(() => api.setTrackAlbum(trackId, {
      album_id: choice.album_id, release_id: choice.release_id ?? undefined,
    }), 'Альбом привязан');
    setBusy(false);
    if (result) {
      invalidateTrackEdited();
      onClose();
    }
  };
  return (
    <Sheet open onClose={onClose} title="Привязать к альбому">
      <div className="space-y-3">
        <SearchPill
          size="md"
          value={query}
          onChange={setQuery}
          placeholder="Название или исполнитель"
          ariaLabel="Поиск альбома"
        />
        {results.error ? <ErrorState text={results.error} onRetry={results.reload} />
          : results.loading ? <div className="flex justify-center py-8"><Spinner /></div>
          : !results.data?.length ? <p className="py-6 text-center text-sm text-muted">Альбомы не найдены</p>
          : <div className="divide-y divide-line rounded-xl bg-surface">
            {results.data.map((album) => (
              <AlbumRow key={album.album_id == null ? `release:${album.release_id}` : `album:${album.album_id}`}
                album={{ title: album.title, artist: album.artist, year: album.year, cover: imageUrl(album.cover_url) }}
                disabled={busy} onClick={() => void save(album)}
                actions={(album.cover_match || album.in_tracklist) && (
                  <span className="max-w-[7rem] shrink-0 text-right text-xs text-accent">
                    {album.cover_match ? 'Та же обложка' : 'Совпадение в треклисте'}
                  </span>
                )} />
            ))}
          </div>}
      </div>
    </Sheet>
  );
}
