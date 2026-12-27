import { copyImage, copyText } from '../lib/share';
import { imageUrl } from '../lib/img';
import { useEffect, useRef, useState } from 'react';
import { useBackDismiss } from '../lib/backDismiss';
import { api } from '../api/client';
import { closePlaylistMenu, usePlaylistMenu, type MenuPlaylist } from '../lib/playlistMenu';
import { usePlaylistLayoutMode } from '../lib/playlistLayoutMode';
import { openPlaylistShare } from '../lib/sharePlaylist';
import { goBack, navigate } from '../lib/router';
import { useHubReachable } from '../lib/reach';
import { attempt, confirmDialog } from '../lib/ui';
import type { ComponentProps } from 'react';
import { useMarkActions } from './LibraryMarks';
import { ContextMenu } from './ContextMenu';
import { Icon } from './Icon';
import { Button, Cover, Field, Sheet } from './ui';

/** The picture of a playlist is the user's own, not the one made of its albums' covers. */
export const ownCover = (url: string | null | undefined): boolean =>
  !!url && url.startsWith('/api/playlists/') && !url.includes('/collage');

function PlaylistActions({ playlist, entries, ...props }: ComponentProps<typeof ContextMenu> & { playlist: MenuPlaylist }) {
  const { marks, toggle } = useMarkActions();
  const path = '/playlist/' + encodeURIComponent(playlist.id);
  const pinned = marks.some((m) => m.path === path && m.pinned);
  return <ContextMenu {...props} entries={[
    playlist.editable !== false && {
      icon: 'pin', active: pinned, label: pinned ? 'Открепить плейлист' : 'Закрепить плейлист',
      onSelect: () => toggle({ kind: 'playlist', path, title: playlist.name, cover: playlist.cover_url }, 'pin', !pinned),
    },
    ...entries,
  ]} />;
}

/** The menu of a playlist one keeps (`lib/playlistMenu.ts`): its name, its picture, and deleting it. What it changes
 * the Hub tells every page that lists playlists (the «library» event). */
export function PlaylistMenu() {
  const open = usePlaylistMenu();
  const online = useHubReachable();
  const [layoutMode, setLayoutMode] = usePlaylistLayoutMode();
  const [renaming, setRenaming] = useState<MenuPlaylist | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const mode = useRef<'cover' | 'banner'>('cover');
  const target = useRef<MenuPlaylist | null>(null);

  const p = open?.playlist;
  const page = p ? '/playlist/' + encodeURIComponent(p.id) : '';
  const drop = async (x: MenuPlaylist) => {
    if (!(await confirmDialog({ title: `Удалить плейлист «${x.name}»?`, body: 'Песни останутся в библиотеке.', okLabel: 'Удалить', danger: true }))) return;
    if (!(await attempt(() => api.deletePlaylist(x.id), 'Плейлист удалён'))) return;
    if (decodeURIComponent(window.location.hash).includes(`/playlist/${x.id}`)) goBack('/library');
  };
  return (
    <>
      <input
        ref={file}
        type="file"
        accept="image/*"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          const x = target.current;
          const which = mode.current;
          e.target.value = '';
          if (!f || !x) return;
          if (which === 'banner') {
            void attempt(() => api.setPlaylistBanner(x.id, f), 'Баннер шапки обновлён');
          } else {
            void attempt(() => api.setPlaylistCover(x.id, f), 'Обложка обновлена');
          }
        }}
      />
      {p && (
        <PlaylistActions playlist={p}
          at={open.at}
          head={{ title: p.name, sub: 'Плейлист', cover: <Cover src={p.cover_url ? `${p.cover_url}&size=160` : null} size={44} icon="playlist" /> }}
          onClose={closePlaylistMenu}
          entries={[
            location.hash !== '#' + page && { icon: 'external', label: 'Открыть плейлист', onSelect: () => navigate(page) },
            {
              icon: 'share',
              label: 'Поделиться',
              onSelect: () => openPlaylistShare({
                id: p.id,
                name: p.name,
                is_public: p.is_public,
                editable: p.editable,
                cover_url: p.cover_url,
              }),
            },
            { icon: 'copy', priority: 'title', label: 'Скопировать название', onSelect: () => void copyText(p.name) },
            p.editable !== false && { icon: 'edit', priority: 'title', label: 'Переименовать', shortcut: 'F2', disabled: !online, onSelect: () => setRenaming(p) },
            p.editable !== false && {
              icon: p.is_public === false ? 'user' : 'ban',
              label: p.is_public === false ? 'Сделать публичным' : 'Скрыть из профиля',
              disabled: !online,
              onSelect: () => void attempt(
                () => api.playlistSetVisibility(p.id, p.is_public === false),
                p.is_public === false ? 'Плейлист виден в вашем профиле' : 'Плейлист скрыт из профиля',
              ),
            },
            'sep',
            p.cover_url && { icon: 'image', priority: 'cover', label: 'Скопировать обложку', onSelect: () => void copyImage(imageUrl(p.cover_url)!) },
            p.editable !== false && { icon: 'image', priority: 'cover', label: 'Сменить обложку', disabled: !online, onSelect: () => {
              mode.current = 'cover';
              target.current = p;
              file.current?.click();
            } },
            p.editable !== false && ownCover(p.cover_url) && { icon: 'refresh', priority: 'cover', label: 'Вернуть коллаж', disabled: !online, onSelect: () => void attempt(() => api.dropPlaylistCover(p.id), 'Своя обложка убрана') },
            p.editable !== false && {
              icon: 'image',
              label: p.banner_url ? 'Сменить баннер шапки' : 'Загрузить баннер шапки',
              disabled: !online,
              onSelect: () => {
                mode.current = 'banner';
                target.current = p;
                file.current?.click();
              },
            },
            p.editable !== false && Boolean(p.banner_url) && {
              icon: 'refresh',
              label: 'Убрать баннер шапки',
              disabled: !online,
              onSelect: () => void attempt(() => api.dropPlaylistBanner(p.id), 'Баннер шапки убран'),
            },
            layoutMode === 'header' && p.editable !== false && p.onEditOrder && {
              icon: 'grip',
              label: 'Изменить порядок треков',
              onSelect: p.onEditOrder,
            },
            p.onHarmonicSort && {
              icon: 'sparkle',
              label: 'Выстроить по BPM и тональности',
              onSelect: p.onHarmonicSort,
            },
            p.onSaveSelection && {
              icon: 'filter',
              label: 'Сохранить фильтр в подборку',
              onSelect: p.onSaveSelection,
            },
            'sep',
            {
              icon: 'sliders',
              active: layoutMode === 'pills',
              done: layoutMode === 'pills',
              label: 'Вид: пилюли под обложкой',
              onSelect: () => setLayoutMode('pills'),
            },
            {
              icon: 'sliders',
              active: layoutMode === 'header',
              done: layoutMode === 'header',
              label: 'Вид: настройки в шапке',
              onSelect: () => setLayoutMode('header'),
            },
            p.editable !== false && 'sep',
            p.editable !== false && { icon: 'trash', label: 'Удалить плейлист', shortcut: 'Del', danger: true, disabled: !online, onSelect: () => void drop(p) },
          ]}
        />
      )}
      {renaming && <Rename key={renaming.id} playlist={renaming} onClose={() => setRenaming(null)} />}
    </>
  );
}

function Rename({ playlist, onClose }: { playlist: MenuPlaylist; onClose: () => void }) {
  const [name, setName] = useState(playlist.name);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    const next = name.trim();
    if (!next || next === playlist.name) return onClose();
    setBusy(true);
    const r = await attempt(() => api.renamePlaylist(playlist.id, next), 'Плейлист переименован');
    setBusy(false);
    if (r) onClose();
  };
  return (
    <Sheet
      open
      onClose={onClose}
      title="Переименовать плейлист"
      footer={
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Отмена</Button>
          <Button variant="primary" busy={busy} disabled={!name.trim()} onClick={() => void save()}>
            Сохранить
          </Button>
        </div>
      }
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <Field label="Название">
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} autoFocus />
        </Field>
      </form>
    </Sheet>
  );
}

/** A list's picture, large, over the whole screen. Of a playlist one keeps (`playlistId`) it can be changed here:
 * «Выбрать другую обложку», and «Вернуть коллаж» when the picture is the user's own. */
export function CoverView({ src, title, playlistId, own, onClose, onChange }: { src: string | null | undefined; title: string; playlistId?: string; own?: boolean; onClose: () => void; onChange?: () => void }) {
  const [busy, setBusy] = useState(false);
  useBackDismiss(true, onClose);
  useEffect(() => {
    const key = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', key);
    return () => {
      window.removeEventListener('keydown', key);
    };
  }, [onClose]);
  const run = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true);
    await attempt(fn, done);
    setBusy(false);
  };
  return (
    <div className="pt-safe pb-safe fixed inset-0 z-50 flex flex-col items-center justify-center gap-5 bg-bg/95 px-6" role="dialog" aria-modal="true" aria-label={`Обложка: ${title}`}>
      <button type="button" aria-label="Закрыть" className="absolute inset-0 cursor-default" onClick={onClose} />
      <button type="button" aria-label="Закрыть" onClick={onClose} className="absolute left-3 top-[calc(var(--hm-safe-top)+8px)] flex h-11 w-11 items-center justify-center rounded-full text-fg hover:bg-fg/10">
        <Icon name="x" size={24} />
      </button>
      <Cover src={src} alt={title} icon={playlistId ? 'playlist' : 'disc'} className="relative aspect-square w-[min(86vw,58dvh)] shadow-2xl" />
      <div className="relative max-w-full truncate text-lg font-bold">{title}</div>
      {onChange && <Button icon="image" onClick={onChange} className="relative">Выбрать другую обложку</Button>}
      {playlistId && (
        <div className="relative flex flex-col items-center gap-3">
          <label className={`inline-flex min-h-12 cursor-pointer items-center gap-2 rounded-full bg-fg px-6 font-semibold text-bg transition hover:scale-105 ${busy ? 'pointer-events-none opacity-60' : ''}`}>
            <Icon name="image" size={18} />
            Выбрать другую обложку
            <input
              type="file"
              accept="image/*"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                e.target.value = '';
                if (f) void run(() => api.setPlaylistCover(playlistId, f), 'Обложка обновлена');
              }}
            />
          </label>
          {own && (
            <button type="button" disabled={busy} className="text-sm text-muted hover:text-fg" onClick={() => void run(() => api.dropPlaylistCover(playlistId), 'Своя обложка убрана')}>
              Вернуть коллаж
            </button>
          )}
        </div>
      )}
    </div>
  );
}
