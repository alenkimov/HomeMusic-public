import { useEffect, useState } from 'react';
import type { PlaylistOut } from '../api/types';
import { openPlaylistMenu } from '../lib/playlistMenu';
import { queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { matchPath, navigate, parseHash } from '../lib/router';
import { copyImage, copyText } from '../lib/share';
import { ContextMenu, menuPoint, type MenuAt } from './ContextMenu';
import { AlbumMenu, ArtistMenu, NdAlbumMenu, NdArtistMenu } from './EntityMenus';
import { useMarkActions } from './LibraryMarks';

type Target = { at: MenuAt; path: string; title: string; artist: string; cover?: string };

// Existing row handlers own their events. Only fill the gaps on cards, links and artwork.
export function LibraryContextMenu() {
  const [target, set] = useState<Target>();
  useEffect(() => {
    const open = (e: MouseEvent) => {
      const el = e.target;
      if (e.defaultPrevented || !(el instanceof Element) ||
        el.closest('input,textarea,select,[contenteditable=true],[role=menu]')) return;
      const link = el.closest<HTMLAnchorElement>('a[href^="#/"]');
      const art = el.closest('img') ?? el.closest('button,.hm-art')?.querySelector('img');
      if (!link && !art) return;
      const path = link ? parseHash(link.hash).path : '';
      const image = art ?? link?.querySelector('img');
      const cover = image?.currentSrc || image?.src;
      const title = link?.dataset.mediaTitle || link?.querySelector('[data-menu-title]')?.textContent ||
        link?.innerText.trim().split('\n')[0] || link?.ariaLabel || image?.alt || 'Обложка';
      const at = menuPoint(e);
      if (art) at.focus = 'cover';
      const id = matchPath('/playlist/:id', path)?.id;
      const own = id && queryClient.getQueryData<PlaylistOut[]>(qk.library.playlists())?.find((p) => p.id === id);
      e.preventDefault();
      if (own) {
        set(undefined);
        openPlaylistMenu(own, at);
      } else set({ at, path, title, artist: link?.dataset.mediaArtist || '', cover });
    };
    document.addEventListener('contextmenu', open);
    return () => document.removeEventListener('contextmenu', open);
  }, []);
  return target ? <Destination target={target} onClose={() => set(undefined)} /> : null;
}

function Destination({ target, onClose }: { target: Target; onClose: () => void }) {
  const { at, path, title, artist, cover } = target;
  const { marks, toggle } = useMarkActions();
  const props = { at, onClose };
  const id = matchPath('/lib/album/:id', path)?.id;
  if (id) return <NdAlbumMenu {...props} album={{ id, title, artist, cover_url: cover }} />;
  const ref = matchPath('/album/:ref', path)?.ref;
  if (ref) return <AlbumMenu {...props} album={{ ref, title, artist, cover_url: cover }} />;
  const nd = matchPath('/lib/artist/:id', path)?.id;
  if (nd) return <NdArtistMenu {...props} artist={{ id: nd, name: title, cover_url: cover }} />;
  const person = matchPath('/artist/:ref', path)?.ref;
  if (person) return <ArtistMenu {...props} artist={{ ref: person, name: title, picture_url: cover }} />;
  const saved = marks.find((m) => m.kind === 'playlist' && m.liked && m.path === path);
  return <ContextMenu {...props} head={{ title }} entries={[
    path && { icon: 'external', label: 'Открыть', onSelect: () => navigate(path) },
    saved && { icon: 'heart', label: 'Убрать из любимых', onSelect: () => toggle(saved, 'like', false) },
    path && { icon: 'copy', priority: 'title', label: 'Скопировать название', onSelect: () => void copyText(title) },
    cover && { icon: 'image', priority: 'cover', label: 'Скопировать обложку', onSelect: () => void copyImage(cover) },
    path && { icon: 'link', label: 'Скопировать ссылку', onSelect: () => void copyText(location.origin + '/#' + path) },
  ]} />;
}
