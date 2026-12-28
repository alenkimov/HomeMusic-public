import { listenMediaMenu, type MediaTarget } from '../lib/mediaMenu';
import { useEffect, useState } from 'react';
import type { PlaylistOut } from '../api/types';
import { isNativeWindows } from '../lib/nativeWindows';
import { openPlaylistMenu } from '../lib/playlistMenu';
import { queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { matchPath, navigate, parseHash } from '../lib/router';
import { copyImage, copyText } from '../lib/share';
import { ContextMenu, menuPoint, type MenuAt } from './ContextMenu';
import { AlbumMenu, ArtistMenu, NdAlbumMenu, NdArtistMenu } from './EntityMenus';
import { useMarkActions } from './LibraryMarks';

type Target = MediaTarget & { at: MenuAt };

const MIX_OR_AUTO_PATH = /^\/(mix(?:\/\d+)?|discoveries|auto\/(top-month|top-year|top-all|forgotten))$/;

export function isMediaEntityPath(path: string): boolean {
  if (path === '/liked' || MIX_OR_AUTO_PATH.test(path)) return true;
  if (matchPath('/album/:ref', path) || matchPath('/lib/album/:id', path)) return true;
  if (matchPath('/artist/:ref', path) || matchPath('/lib/artist/:id', path)) return true;
  if (matchPath('/playlist/:id', path) || matchPath('/spotify/playlist/:id', path)) return true;
  const sel = matchPath('/selection/:id', path);
  return Boolean(sel && sel.id !== 'library');
}

// Existing row handlers own their events. Only fill the gaps on cards, links and artwork.
export function LibraryContextMenu() {
  const [target, set] = useState<Target>();
  useEffect(() => {
    const show = (target: Target) => {
      const id = matchPath('/playlist/:id', target.path)?.id;
      const own = id && queryClient.getQueryData<PlaylistOut[]>(qk.library.playlists())?.find((p) => p.id === id);
      if (own) {
        set(undefined);
        openPlaylistMenu(own, target.at);
      } else set(target);
    };
    const unsubscribe = listenMediaMenu(show);
    const open = (e: MouseEvent) => {
      const el = e.target;
      if (e.defaultPrevented || !(el instanceof Element) || el.closest('input,textarea,select,[contenteditable=true]')) return;
      const suppressWebViewMenu = () => {
        if (isNativeWindows() && !window.getSelection()?.toString().trim()) e.preventDefault();
      };
      if (el.closest('[role=menu],.hm-topbar,[data-no-media-menu]')) {
        suppressWebViewMenu();
        return;
      }
      const rawLink = el.closest<HTMLAnchorElement>('a[href^="#/"]');
      const rawPath = rawLink ? parseHash(rawLink.hash).path : '';
      const link = rawLink && isMediaEntityPath(rawPath) ? rawLink : null;
      const artHost = el.closest('.hm-art, [data-menu-cover], [data-hero-art]');
      const art = !link && artHost ? (el.closest('img') ?? artHost.querySelector('img')) : null;
      if (!link && !art) {
        suppressWebViewMenu();
        return;
      }
      const path = link ? rawPath : '';
      const image = art ?? link?.querySelector('img');
      const cover = image?.currentSrc || image?.src;
      const title = link?.dataset.mediaTitle || link?.querySelector('[data-menu-title]')?.textContent ||
        link?.innerText.trim().split('\n')[0] || link?.ariaLabel || image?.alt || 'Обложка';
      const at = menuPoint(e);
      if (art) at.focus = 'cover';
      e.preventDefault();
      show({ at, path, title, artist: link?.dataset.mediaArtist, cover });
    };
    document.addEventListener('contextmenu', open);
    return () => {
      unsubscribe();
      document.removeEventListener('contextmenu', open);
    };
  }, []);
  return target ? <Destination target={target} onClose={() => set(undefined)} /> : null;
}

function Destination({ target, onClose }: { target: Target; onClose: () => void }) {
  const { at, path, title, cover } = target;
  const artist = target.artist ?? '';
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
  const playlist = /^\/(spotify\/playlist\/[\w-]+|mix(?:\/\d+)?|discoveries|auto\/(top-month|top-year|top-all|forgotten))$/.test(path);
  const mark = marks.find((m) => m.kind === 'playlist' && m.path === path);
  const saved = mark?.liked;
  const local = !!matchPath('/playlist/:id', path);
  const pinned = !!mark?.pinned;
  return <ContextMenu {...props} head={{ title }} entries={[
    path && path !== parseHash(location.hash).path && { icon: 'external', label: 'Открыть', onSelect: () => navigate(path) },
    (playlist || local) && { icon: 'pin', active: pinned, label: pinned ? 'Открепить плейлист' : 'Закрепить плейлист',
      onSelect: () => toggle({ path, title, artist, cover: cover || null, kind: 'playlist' }, 'pin', !pinned) },
    playlist && { icon: 'heart', active: !!saved, label: saved ? 'Убрать из любимых' : 'Добавить в любимые', shortcut: 'L',
      onSelect: () => toggle({ path, title, artist, cover: cover || null, kind: 'playlist' }, 'like', !saved) },
    'sep',
    path && { icon: 'copy', priority: 'title', label: 'Скопировать название', onSelect: () => void copyText(title) },
    cover && { icon: 'image', priority: 'cover', label: 'Скопировать обложку', onSelect: () => void copyImage(cover) },
    path && { icon: 'link', label: 'Скопировать ссылку', onSelect: () => void copyText(location.origin + '/#' + path) },
  ]} />;
}
