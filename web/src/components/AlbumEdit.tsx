import { useState } from 'react';
import { api, invalidateCache } from '../api/client';
import type { AlbumEditOut, AlbumEditTarget } from '../api/types';
import { useAsync } from '../lib/hooks';
import { EDITED_EVENT } from '../lib/trackEdit';
import { attempt, toast } from '../lib/ui';
import { ContextMenu, useContextMenu } from './ContextMenu';
import { OtherTitles } from './OtherTitles';
import { Button, ErrorState, Field, IconButton, Sheet, Spinner } from './ui';

export function LibraryAlbumMenu({ id, title, onSaved, onCover, onMerge }: {
  id: number;
  title: string;
  onSaved: (album: AlbumEditOut) => void;
  onCover?: () => void;
  onMerge?: () => void;
}) {
  const menu = useContextMenu();
  const [renaming, setRenaming] = useState(false);
  return (
    <>
      <IconButton icon="more" label="Ещё" onClick={menu.fromButton} />
      {menu.shown && (
        <ContextMenu
          at={menu.at}
          head={{ title, sub: 'Альбом' }}
          onClose={menu.close}
          entries={[
            { icon: 'edit', label: 'Переименовать', shortcut: 'F2', onSelect: () => setRenaming(true) },
            onCover && { icon: 'image', label: 'Сменить обложку', onSelect: onCover },
            onMerge && { icon: 'merge', label: 'Объединить с другим альбомом', onSelect: onMerge },
          ]}
        />
      )}
      {renaming && <AlbumEdit target={{ album_id: id }} onClose={() => setRenaming(false)} onSaved={onSaved} />}
    </>
  );
}

export function AlbumEdit({ target, onClose, onSaved }: {
  target: AlbumEditTarget;
  onClose: () => void;
  onSaved: (album: AlbumEditOut) => void;
}) {
  const result = useAsync((signal) => api.albumEdit(target, signal), []);
  const [draftTitle, setTitle] = useState<string>();
  const [draftArtist, setArtist] = useState<string>();
  const [busy, setBusy] = useState<'save' | 'names'>();
  const info = result.data;
  const title = draftTitle ?? info?.title ?? '';
  const artist = draftArtist ?? info?.album_artist ?? '';

  const refresh = () => {
    invalidateCache('/api/catalog/');
    invalidateCache('/api/search');
  };
  const save = async (name = title) => {
    if (!info?.can_edit || !name.trim() || !artist.trim() || busy) return;
    setBusy('save');
    const saved = await attempt(() => api.renameAlbum(target, name.trim(), artist.trim()));
    setBusy(undefined);
    if (!saved) return;
    refresh();
    onSaved(saved);
    window.dispatchEvent(new Event(EDITED_EVENT));
    toast('Название изменено у всех', 'success');
    onClose();
  };
  const editNames = async (change: () => Promise<AlbumEditOut>) => {
    setBusy('names');
    const changed = await attempt(change);
    setBusy(undefined);
    if (!changed) return false;
    result.setData(changed);
    refresh();
    return true;
  };

  return (
    <Sheet open onClose={onClose} title="Переименовать альбом" footer={info?.can_edit ? (
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>Отмена</Button>
        <Button busy={busy === 'save'} disabled={!!busy || !title.trim() || !artist.trim()
          || (title.trim() === info.title && artist.trim() === info.album_artist)} onClick={() => void save()}>Сохранить</Button>
      </div>
    ) : undefined}>
      {result.error ? <ErrorState text={result.error} onRetry={() => result.reload()} /> : !info ? (
        <div className="flex justify-center py-10"><Spinner className="text-accent" /></div>
      ) : (
        <div className="space-y-3">
          <Field label="Название">
            <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={512} autoComplete="off" readOnly={!info.can_edit} />
          </Field>
          <Field label="Исполнитель альбома">
            <input className={info.artist_fixed ? 'input cursor-default opacity-60' : 'input'} value={artist} onChange={(e) => setArtist(e.target.value)} maxLength={512} autoComplete="off" readOnly={!info.can_edit || info.artist_fixed} />
          </Field>
          {info.can_edit && info.artist_fixed && <p className="-mt-1 text-[12px] text-dim">Исполнитель из каталога. Чтобы он назывался иначе, переименуйте его на странице исполнителя — изменится у всей его музыки.</p>}
          <OtherTitles subject="альбом" main={info.title} names={info.names} readOnly={!info.can_edit} busy={!!busy} maxLength={512}
            onChoose={(name) => void save(name)}
            onAdd={(name) => editNames(() => api.addAlbumName(target, name))}
            onRemove={(id) => void editNames(() => api.dropAlbumName(target, id))} />
          <p className="text-[13px] text-dim">
            {info.can_edit ? 'Изменится у всех на этом сервере.' : 'Изменить названия этого альбома может администратор.'}
          </p>
        </div>
      )}
    </Sheet>
  );
}
